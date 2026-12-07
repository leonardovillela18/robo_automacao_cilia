"""Modelo e resolução conservadora de notas a partir de consultas Conference.

O Word não descreve o esquema de dados de fretes. O mapeamento de campos é
configuração local explícita; nunca é enviado como parâmetro para a API.
"""
import csv
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from conference_api import ACOES, ErroConfiguracao, RespostaInvalida, SemResultados


@dataclass
class ProdutoNota:
    codigo: str | None = None
    descricao: str | None = None
    quantidade: Decimal | None = None
    valor_unitario: Decimal | None = None
    valor_total: Decimal | None = None
    numero_item: str | None = None
    compoe_total: bool | None = None
    desconto: Decimal | None = None


@dataclass
class DadosNotaFiscal:
    numero: str
    serie: str | None = None
    placa: str | None = None
    seguradora: str | None = None
    codigo_seguradora: str | None = None
    empresa_conference: str | None = None
    codigo_empresa_conference: str | None = None
    cnpj_empresa: str | None = None
    empresa_erp: str | None = None
    cpf_cnpj_cliente: str | None = None
    tipo_nota: str | None = None
    identificador_processo: str | None = None
    identificador_pedido: str | None = None
    identificador_sinistro: str | None = None
    identificador_orcamento: str | None = None
    cliente: str | None = None
    produtos: list[ProdutoNota] = field(default_factory=list)
    valor_total_nf: Decimal | None = None
    totais_nf: dict = field(default_factory=dict)
    emitente: dict = field(default_factory=dict)
    destinatario: dict = field(default_factory=dict)
    caminho_xml: Path | None = None
    caminho_pdf: Path | None = None
    caminho_comprovante: Path | None = None
    status_consulta: str = 'localizada'
    pendencias: list[str] = field(default_factory=list)
    origens: dict = field(default_factory=dict)
    dados_frete: dict = field(default_factory=dict, repr=False)


def numero_canonico(valor):
    if not isinstance(valor, (str, int)) or isinstance(valor, bool):
        raise RespostaInvalida('Número da NF ausente ou inválido.')
    texto = str(valor).strip()
    if not re.fullmatch(r'[0-9]+', texto):
        raise RespostaInvalida('Número da NF deve conter apenas dígitos.')
    return texto.lstrip('0') or '0'


def documento_canonico(valor):
    return re.sub(r'\D', '', valor or '')


def _json_interno(dados):
    if isinstance(dados, str):
        try:
            return json.loads(dados)
        except ValueError:
            raise RespostaInvalida('dados não contém JSON estruturado válido.') from None
    return dados


def ponteiro(dados, caminho):
    """JSON Pointer local, sem heurísticas de nomes de campos."""
    if caminho == '':
        return dados
    if not isinstance(caminho, str) or not caminho.startswith('/'):
        raise ErroConfiguracao('Use JSON Pointer nos caminhos do mapeamento de fretes.')
    atual = dados
    try:
        for parte in caminho[1:].split('/'):
            chave = parte.replace('~1', '/').replace('~0', '~')
            atual = atual[int(chave)] if isinstance(atual, list) else atual[chave]
        return atual
    except (KeyError, IndexError, TypeError, ValueError):
        raise RespostaInvalida('Campo configurado não encontrado no retorno da API.') from None


def registros(dados, caminho=''):
    dados = ponteiro(_json_interno(dados), caminho)
    if dados is None or dados == [] or dados == {}:
        return []
    if isinstance(dados, dict):
        dados = [dados]
    if not isinstance(dados, list) or any(not isinstance(item, dict) for item in dados):
        raise RespostaInvalida('Estrutura de registros não reconhecida; configure o caminho de dados.')
    return dados


@dataclass
class MapeamentoFretes:
    campos: dict
    caminho_registros: str = ''

    def __post_init__(self):
        permitidos = {'numero', 'serie', 'placa', 'codigo_seguradora', 'empresa_erp',
                      'cpf_cnpj_cliente', 'tipo_nota', 'identificador_processo', 'identificador_pedido',
                      'identificador_sinistro', 'identificador_orcamento', 'cliente'}
        if not isinstance(self.campos, dict) or 'numero' not in self.campos or set(self.campos) - permitidos:
            raise ErroConfiguracao('Mapeamento deve definir numero e apenas campos suportados pelo modelo.')
        if not isinstance(self.caminho_registros, str) or (self.caminho_registros and not self.caminho_registros.startswith('/')):
            raise ErroConfiguracao('Caminho de registros inválido.')
        for caminho in self.campos.values():
            if not isinstance(caminho, str) or not caminho.startswith('/'):
                raise ErroConfiguracao('Mapeamento de campo deve ser um JSON Pointer.')

    @classmethod
    def do_ambiente(cls):
        texto = os.getenv('CONFERENCE_MAPEAMENTO_FRETES')
        if not texto:
            # Retorno e semântica fornecidos e confirmados pelo usuário.
            return cls({'numero': '/nota', 'serie': '/serie', 'placa': '/placa',
                        'codigo_seguradora': '/codigo_seguradora', 'empresa_erp': '/empresa_erp',
                        'cpf_cnpj_cliente': '/cliente', 'identificador_sinistro': '/sinistro'})
        try:
            dados = json.loads(texto)
            if not isinstance(dados, dict) or set(dados) - {'campos', 'caminho_registros'}:
                raise ValueError()
            return cls(**dados)
        except (ValueError, TypeError):
            raise ErroConfiguracao('CONFERENCE_MAPEAMENTO_FRETES contém configuração inválida.') from None

    def converter(self, bruto, empresa, seguradoras):
        valores = {}
        origens = {}
        for campo, caminho in self.campos.items():
            try:
                valor = ponteiro(bruto, caminho)
            except RespostaInvalida:
                if campo == 'numero':
                    raise
                continue  # Campos opcionais podem faltar em um registro.
            if valor is not None:
                if not isinstance(valor, (str, int)) or isinstance(valor, bool):
                    raise RespostaInvalida('Identificador de frete com tipo inválido.')
                if str(valor).strip():
                    valores[campo] = str(valor).strip()
                    origens[campo] = f'consultar_fretes:{caminho}'
        if 'numero' not in valores:
            raise RespostaInvalida('Registro de frete sem número da nota; consulta incompleta.')
        numero_canonico(valores['numero'])
        nota = DadosNotaFiscal(**valores)
        nota.codigo_empresa_conference = str(empresa['codigo'])
        nota.empresa_conference = empresa['descricao']
        nota.cnpj_empresa = empresa['cnpj']
        nota.origens = origens | {
            'codigo_empresa_conference': 'consultar_empresas:codigo; escopo da consulta de fretes',
            'empresa_conference': 'consultar_empresas:descricao',
            'cnpj_empresa': 'consultar_empresas:cnpj',
        }
        if nota.codigo_seguradora in seguradoras:
            nota.seguradora = seguradoras[nota.codigo_seguradora]['descricao']
            nota.origens['seguradora'] = 'consultar_seguradoras:descricao'
        elif nota.codigo_seguradora:
            nota.pendencias.append('Código da seguradora não encontrado no cadastro retornado.')
        nota.dados_frete = dict(bruto)
        if self.campos.get('numero') == '/nota':
            if str(bruto.get('empresa', '')).strip() != nota.codigo_empresa_conference:
                raise RespostaInvalida('Empresa do frete diverge do escopo consultado.')
            if nota.cpf_cnpj_cliente and not re.fullmatch(r'[0-9]{11}|[0-9]{14}', nota.cpf_cnpj_cliente):
                raise RespostaInvalida('CPF/CNPJ do cliente inválido no frete.')
            if nota.tipo_nota and nota.tipo_nota != '1':
                raise RespostaInvalida('Tipo da NF diverge do escopo confirmado de notas de peças.')
            nota.tipo_nota = '1'
            nota.origens['tipo_nota'] = 'escopo de notas de peças confirmado pelo usuário'
        if not nota.placa:
            nota.pendencias.append('Placa não disponibilizada; pesquisa no Cilia bloqueada.')
        return nota


def cadastro(dados, *, empresas=False):
    resultado = {}
    for item in registros(dados):
        obrigatorios = {'codigo', 'descricao', 'cnpj'} if empresas else {'codigo', 'descricao'}
        if not obrigatorios <= item.keys():
            raise RespostaInvalida('Cadastro sem os campos documentados.')
        if any(not isinstance(item[k], (str, int)) or isinstance(item[k], bool)
               or not str(item[k]).strip() for k in obrigatorios):
            raise RespostaInvalida('Campo inválido no cadastro.')
        codigo = str(item['codigo'])
        if codigo in resultado:
            raise RespostaInvalida('Cadastro com códigos duplicados.')
        resultado[codigo] = {k: str(item[k]) for k in obrigatorios}
    return resultado


class NotasAmbiguas(ErroConfiguracao):
    codigo = 'nf_ambigua'

    def __init__(self, candidatas):
        super().__init__('Há várias notas compatíveis; nenhuma foi escolhida automaticamente.')
        self.candidatas = candidatas


def _consultar_notas(api, mapeamento, filtros, *, numero_alvo=None, empresa_nome=None, placa_alvo=None):
    if not isinstance(filtros, dict) or set(filtros) - (ACOES['consultar_fretes'] - {'empresa'}):
        raise ErroConfiguracao('Filtros de fretes contêm parâmetros não documentados ou empresa fora do cadastro.')
    empresas = cadastro(api.consultar_empresas(), empresas=True)
    if empresa_nome:
        empresas = {k: e for k, e in empresas.items()
                    if normalizar_nome(e['descricao']) == normalizar_nome(empresa_nome)}
        if len(empresas) != 1:
            raise ErroConfiguracao('Empresa autorizada não identificada por nome completo único no cadastro. Nenhum frete consultado.')
    seguradoras = cadastro(api.consultar_seguradoras())
    notas, vistos = [], set()
    for codigo, empresa in empresas.items():
        dados = api.consultar_fretes(codigo, **filtros)
        for bruto in registros(dados, mapeamento.caminho_registros):
            if numero_alvo is not None:
                numero_registro = ponteiro(bruto, mapeamento.campos['numero'])
                if numero_canonico(numero_registro) != numero_alvo:
                    continue  # Outras notas não são convertidas, acumuladas ou enriquecidas.
            if placa_alvo is not None:
                caminho = mapeamento.campos.get('placa')
                if not caminho:
                    raise ErroConfiguracao('Busca por NF e placa exige mapeamento de placa confirmado.')
                try:
                    placa_registro = ponteiro(bruto, caminho)
                except RespostaInvalida:
                    raise RespostaInvalida('NF correspondente sem placa; identificação incompleta.') from None
                if not isinstance(placa_registro, str) or not placa_registro.strip():
                    raise RespostaInvalida('NF correspondente sem placa; identificação incompleta.')
                if re.sub(r'[^A-Z0-9]', '', placa_registro.upper()) != placa_alvo:
                    continue
            # Só deduplica retransmissões idênticas dentro da mesma empresa.
            chave = (codigo, json.dumps(bruto, sort_keys=True, ensure_ascii=False))
            if chave not in vistos:
                vistos.add(chave)
                notas.append(mapeamento.converter(bruto, empresa, seguradoras))
    return notas


def localizar_nota(api, numero, mapeamento, *, filtros=None, empresa_nome=None, placa=None):
    alvo = numero_canonico(numero)
    # A API não documenta nota como filtro de fretes: filtra localmente.
    placa_alvo = None
    if placa is not None:
        placa_alvo = re.sub(r'[^A-Z0-9]', '', placa.upper())
        if not re.fullmatch(r'[A-Z]{3}[0-9][A-Z0-9][0-9]{2}', placa_alvo):
            raise ErroConfiguracao('Placa inválida para localização da NF.')
    candidatas = _consultar_notas(api, mapeamento, filtros or {}, numero_alvo=alvo,
                                empresa_nome=empresa_nome, placa_alvo=placa_alvo)
    if not candidatas:
        raise SemResultados('NF/placa não localizada nos fretes retornados pelo escopo consultado. '
                            'Nenhum outro período será pesquisado automaticamente.')
    if len(candidatas) > 1:
        raise NotasAmbiguas(candidatas)
    nota = candidatas[0]
    nota.origens['numero_informado'] = str(numero).strip()
    nota.origens['escopo_consulta'] = {'filtros': dict(filtros or {}),
                                      'empresa_nome': empresa_nome,
                                      'limite': 'retorno completo, sem paginação ou limite, conforme confirmação do usuário'}
    return nota


def filtros_manuais_do_ambiente():
    try:
        texto = os.getenv('CONFERENCE_FILTROS_MANUAIS')
        filtros = json.loads(texto) if texto is not None else (
            intervalo_datas() | {'data_inicial_minuta': '', 'data_final_minuta': '',
                                'situacao': '1', 'checadas': '0', 'baixadas': '1',
                                'segmento': 'S', 'seguradora': '0'})
    except ValueError:
        raise ErroConfiguracao('CONFERENCE_FILTROS_MANUAIS deve conter um objeto JSON.') from None
    if not isinstance(filtros, dict) or set(filtros) - (ACOES['consultar_fretes'] - {'empresa'}):
        raise ErroConfiguracao('Filtro manual não documentado. Empresa é obtida pelo cadastro da API.')
    return filtros


def empresa_manual_do_ambiente():
    nome = os.getenv('CONFERENCE_EMPRESA_NOME', 'Atri Ribeirão Preto').strip()
    if not nome:
        raise ErroConfiguracao('Defina uma empresa pelo nome completo; consultas de todas as empresas estão bloqueadas no modo manual.')
    return nome


def selecionar_candidata(candidatas, *, entrada=input):
    campos = ('empresa_conference', 'codigo_empresa_conference', 'cnpj_empresa', 'serie',
              'seguradora', 'codigo_seguradora', 'placa', 'empresa_erp', 'cpf_cnpj_cliente',
              'identificador_processo', 'identificador_pedido')
    rotulos = [tuple(getattr(n, campo) or '' for campo in campos) for n in candidatas]
    if len(set(rotulos)) != len(rotulos):
        raise ErroConfiguracao('A API não forneceu identificadores suficientes para distinguir as notas.')
    for i, (nota, rotulo) in enumerate(zip(candidatas, rotulos), 1):
        print(f'{i}: NF {nota.numero} | ' + ' | '.join(
            f'{campo}={valor}' for campo, valor in zip(campos, rotulo) if valor))
    escolha = entrada('Informe o registro exato da NF (0 cancela): ').strip()
    if escolha == '0':
        return None
    if not re.fullmatch(r'[0-9]+', escolha) or not 1 <= int(escolha) <= len(candidatas):
        raise ErroConfiguracao('Seleção de NF inválida; consulta interrompida.')
    return candidatas[int(escolha) - 1]


def modo_selecao():
    modo = os.getenv('MODO_SELECAO_NF', 'manual').strip().lower()
    if modo != 'manual':
        raise ErroConfiguracao('Somente MODO_SELECAO_NF=manual está habilitado. Baixas automáticas não implementadas.')
    return modo


def intervalo_datas(hoje=None):
    if hoje is None:
        hoje = datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    if type(hoje) is not date:
        raise ErroConfiguracao('Informe uma data local, sem horário.')
    inicio = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
    return {chave: valor.strftime('%d/%m/%Y') for chave, valor in (
        ('data_inicial', inicio), ('data_final', hoje),
        ('data_inicial_minuta', inicio), ('data_final_minuta', hoje))}


def normalizar_nome(nome):
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', ''.join(
        c for c in unicodedata.normalize('NFKD', nome.lower()) if not unicodedata.combining(c))).split())


ALIASES_SEGURADORAS = {
    'tokio marine', 'tokio marine seguradora', 'tokio marine seguradora s a',
    'bradesco seguros', 'bradesco auto re', 'bradesco auto re companhia de seguros',
    'allianz', 'allianz seguros', 'allianz seguros s a',
    'mapfre', 'mapfre seguros', 'mapfre seguros gerais s a',
}


def seguradora_permitida(nome):
    # Igualdade em lista fechada; "Mapfre outra empresa" não passa por substring.
    return normalizar_nome(nome or '') in ALIASES_SEGURADORAS


def consultar_fretes_elegiveis(api, mapeamento, *, habilitada=False, hoje=None,
                              tipo_data_confirmado=None, escopo_confirmado=False):
    if not habilitada:
        raise ErroConfiguracao('Consulta geral desativada por padrão.')
    if tipo_data_confirmado is not None:
        raise ErroConfiguracao('tipo_data foi removido da documentação e não deve ser enviado.')
    if not escopo_confirmado:
        raise ErroConfiguracao(
            'Consulta geral requer confirmação externa do escopo. Não é habilitada pelo fluxo manual.')
    if 'codigo_seguradora' not in mapeamento.campos:
        raise ErroConfiguracao('Consulta geral exige mapeamento do código da seguradora.')
    filtros = intervalo_datas(hoje) | {'segmento': 'S', 'seguradora': '0',
                                     'situacao': '1', 'checadas': '0', 'baixadas': '0'}
    return [n for n in _consultar_notas(api, mapeamento, filtros) if seguradora_permitida(n.seguradora)]


def gerar_relatorio(notas, pasta=None):
    """CSV explícito, compatível com Excel, sem executar consultas ou baixas."""
    pasta = Path(pasta) if pasta is not None else Path(__file__).resolve().parent / 'relatorios_conference'
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f'fretes_{uuid4().hex}.csv'
    colunas = [f.name for f in fields(DadosNotaFiscal)
               if f.name not in {'produtos', 'dados_frete', 'origens', 'emitente', 'destinatario', 'totais_nf'}]
    def seguro(valor):
        texto = str(valor) if valor is not None else ''
        return "'" + texto if texto.lstrip().startswith(('=', '+', '-', '@')) else texto
    with destino.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=colunas, delimiter=';')
        writer.writeheader()
        for nota in notas:
            dados = asdict(nota)
            writer.writerow({c: seguro(dados[c]) for c in colunas})
    return destino
