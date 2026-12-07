"""Adaptador somente de leitura. Não clica em peças, checkboxes ou formulários."""
import json
import os
import re
import time
from dataclasses import dataclass, field, replace

from playwright.sync_api import Error
from cilia_consulta import SeletoresCilia, _popup_com_tabela, _visiveis, _tabelas_pecas
from conferencia_pecas import PecaCilia, decimal_brasileiro
from notas_conference import normalizar_nome


@dataclass
class ConfiguracaoLeitura:
    linhas: str = 'xpath=./tbody/tr'
    codigo: str = 'xpath=./td[4]/div/span'
    descricao: str | None = None
    quantidade: str | None = None
    valor_unitario: str | None = None
    valor_total: str | None = None
    valor_exibido: str | None = None
    id_linha: str | None = None
    atributo_id_linha: str = 'id'
    checkbox: str = 'input[type=checkbox], [role=checkbox]'
    pronto: str | None = None
    total_linhas: str | None = None
    fim_lista: str | None = None
    campos_totais: dict = field(default_factory=dict)
    timeout_ms: int = 10000
    max_paginas: int = 100

    def __post_init__(self):
        obrigatorios = ('linhas', 'codigo', 'atributo_id_linha', 'checkbox')
        opcionais = ('descricao', 'quantidade', 'valor_unitario', 'valor_total', 'valor_exibido',
                     'id_linha', 'pronto', 'total_linhas', 'fim_lista')
        if any(not isinstance(getattr(self, k), str) or not getattr(self, k).strip() for k in obrigatorios):
            raise ValueError('Seletores obrigatórios da conferência inválidos.')
        if any(getattr(self, k) is not None and (not isinstance(getattr(self, k), str)
               or not getattr(self, k).strip()) for k in opcionais):
            raise ValueError('Seletores opcionais da conferência inválidos.')
        if (type(self.timeout_ms) is not int or not 1 <= self.timeout_ms <= 300000
                or type(self.max_paginas) is not int or not 1 <= self.max_paginas <= 100):
            raise ValueError('Limites de leitura inválidos.')
        if (not isinstance(self.campos_totais, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or not v.strip()
                for k, v in self.campos_totais.items())):
            raise ValueError('Mapeamento de totais inválido.')

    @classmethod
    def do_ambiente(cls):
        try:
            dados = json.loads(os.getenv('CILIA_CONFERENCIA', '{}'))
            if not isinstance(dados, dict):
                raise ValueError()
            return cls(**dados)
        except (TypeError, ValueError):
            raise ValueError('CILIA_CONFERENCIA contém configuração inválida.') from None


@dataclass
class LeituraPecas:
    pecas: list[PecaCilia] = field(default_factory=list)
    completa: bool = False
    pendencias: list[str] = field(default_factory=list)
    campos_encontrados: set[str] = field(default_factory=set)
    totais: dict = field(default_factory=dict)


def _texto(raiz, seletor):
    if seletor is None:
        return None
    elementos = raiz.locator(seletor)
    if elementos.count() != 1:
        raise ValueError('Campo não corresponde a um único elemento.')
    elemento = elementos.first
    tag = elemento.evaluate('e=>e.tagName.toLowerCase()')
    valor = elemento.input_value() if tag in {'input', 'textarea', 'select'} else elemento.text_content()
    return valor.strip() if valor and valor.strip() else None


def _ler_linha(linha, config, encontrados):
    dados, erros = {}, []
    for campo in ('codigo', 'descricao', 'quantidade', 'valor_unitario', 'valor_total', 'valor_exibido'):
        try:
            texto = _texto(linha, getattr(config, campo))
            if texto is None:
                if campo not in {'descricao', 'valor_exibido'}:
                    erros.append(campo + ' ausente ou não mapeado.')
                continue
            dados[campo] = (decimal_brasileiro(texto, monetario=campo.startswith('valor_'))
                            if campo == 'quantidade' or campo.startswith('valor_') else texto)
            encontrados.add(campo)
        except (Error, ValueError):
            erros.append(campo + ' não pôde ser lido de forma inequívoca.')
    try:
        identificador = (_texto(linha, config.id_linha) if config.id_linha
                         else linha.get_attribute(config.atributo_id_linha))
        identificador = identificador.strip() if identificador else None
    except (Error, ValueError):
        identificador = None
    if not identificador:
        erros.append('Identificador estável da linha ausente.')
    else:
        encontrados.add('identificador')
    marcado, checkbox_id = None, None
    try:
        caixas = linha.locator(config.checkbox)
        if caixas.count() != 1:
            raise ValueError()
        caixa = caixas.first
        tag = caixa.evaluate('e=>e.tagName.toLowerCase()')
        if tag == 'input' and caixa.get_attribute('type') == 'checkbox':
            marcado = caixa.is_checked()
        elif caixa.get_attribute('role') == 'checkbox' and caixa.get_attribute('aria-checked') in {'true', 'false'}:
            marcado = caixa.get_attribute('aria-checked') == 'true'
        else:
            raise ValueError()
        checkbox_id = caixa.get_attribute('id') or (f'{identificador}::{config.checkbox}' if identificador else None)
        encontrados.add('checkbox_marcado')
    except (Error, ValueError):
        erros.append('Estado do checkbox não verificável; nenhum clique permitido.')
    return PecaCilia(identificador, **dados, checkbox_marcado=marcado,
                     checkbox_identificador=checkbox_id, erros_leitura=erros)


def config_por_cabecalhos(tabela, config):
    """Preço sozinho não prova valor unitário/total; mantém essa distinção."""
    titulos = tabela.locator('thead tr').first.locator('th, td')
    nomes = [normalizar_nome(titulos.nth(i).inner_text()) for i in range(titulos.count())]
    aliases = {'codigo': {'codigo da peca', 'codigo'}, 'descricao': {'item', 'descricao'},
               'quantidade': {'qtd', 'quantidade'}, 'valor_exibido': {'preco'},
               'valor_unitario': {'valor unitario', 'preco unitario'},
               'valor_total': {'valor total', 'total'}}
    novos = {}
    for campo, rotulos in aliases.items():
        indices = [i for i, nome in enumerate(nomes) if nome in rotulos]
        if len(indices) > 1:
            raise ValueError('Cabeçalho duplicado; associação de colunas bloqueada.')
        if indices and (getattr(config, campo) is None or (
                campo == 'codigo' and config.codigo == ConfiguracaoLeitura().codigo)):
            novos[campo] = f'xpath=./td[{indices[0] + 1}]'
    return replace(config, **novos), bool(nomes and any(n in aliases['codigo'] for n in nomes))


def _total_nf_anexada(popup):
    numeros = popup.evaluate("""p => [...new Set([...p.querySelectorAll('button,a,span,[role=button]')]
        .map(e => (e.textContent || '').replace(/\\s+/g,' ').trim().match(/^Nota Fiscal Anexada\\s+(\\d+)$/i))
        .filter(Boolean).map(m=>Number(m[1])))];""")
    if len(numeros) > 1:
        raise ValueError('Contagem de peças com NF anexada é ambígua.')
    return numeros[0] if numeros else None


def ler_todas_pecas(page, *, config=None, seletores=None, paginar=None):
    """paginar é uma extensão injetável auditada; o fluxo normal não fornece cliques.

    Sem prova de completude (total/fim) nunca conclui que leu todos os itens.
    Linhas fora da área visível são lidas do DOM; virtualização não é presumida.
    """
    leitura = LeituraPecas()
    try:
        config = config or ConfiguracaoLeitura.do_ambiente()
        seletores = seletores or SeletoresCilia.do_ambiente()
        vistos, caixas, assinatura_anterior, total_esperado = {}, {}, None, None
        for pagina in range(config.max_paginas):
            limite = time.monotonic() + config.timeout_ms / 1000
            assinatura_estavel, desde = None, time.monotonic()
            while True:
                popups = _popup_com_tabela(page, seletores)
                if len(popups) != 1:
                    raise ValueError('Pop-up de peças não está identificado de forma única.')
                popup = popups[0]
                esperado_popup = getattr(page, '_popup_pecas_elemento', None)
                if esperado_popup is not None and not popup.evaluate('(p,e)=>p===e', esperado_popup):
                    raise ValueError('O pop-up não é o mesmo aberto para o processo confirmado.')
                tabelas = _tabelas_pecas(popup, seletores)
                if len(tabelas) != 1:
                    raise ValueError('Tabela de peças não está identificada de forma única.')
                tabela = tabelas[0]
                config, cabecalhos = config_por_cabecalhos(tabela, config)
                esperada_tabela = getattr(page, '_tabela_pecas_elemento', None)
                if esperada_tabela is not None and not tabela.evaluate('(t,e)=>t===e', esperada_tabela):
                    raise ValueError('A tabela foi substituída após a identificação do processo; releitura bloqueada.')
                handle = tabela.element_handle()
                if not handle or not popup.evaluate('(p,t)=>p.contains(t)', handle):
                    raise ValueError('Tabela não pertence ao pop-up confirmado.')
                sinal = _visiveis(popup.locator(config.pronto)) if config.pronto else []
                if len(sinal) > 1:
                    raise ValueError('Sinal de tabela pronta é ambíguo.')
                pronto = bool(sinal) if config.pronto else tabela.get_attribute('aria-busy') == 'false'
                linhas = tabela.locator(config.linhas)
                assinatura = tuple((linhas.nth(i).get_attribute(config.atributo_id_linha),
                                    linhas.nth(i).text_content()) for i in range(linhas.count()))
                if assinatura != assinatura_estavel:
                    assinatura_estavel, desde = assinatura, time.monotonic()
                if (not config.pronto and tabela.get_attribute('aria-busy') is None and cabecalhos
                        and assinatura and time.monotonic() - desde >= 5):
                    pronto = True
                if pronto and tabela.get_attribute('aria-busy') != 'true' and assinatura != assinatura_anterior:
                    break
                if time.monotonic() >= limite:
                    raise ValueError('Tabela não confirmou conclusão ou mudança de página no prazo.')
                page.wait_for_timeout(min(250, max(1, int((limite - time.monotonic()) * 1000))))
            if linhas.count() > 10000:
                raise ValueError('Tabela excede o limite de leitura segura.')
            ids_pagina = set()
            for i in range(linhas.count()):
                peca = _ler_linha(linhas.nth(i), config, leitura.campos_encontrados)
                if peca.identificador and peca.identificador in ids_pagina:
                    raise ValueError('Duas linhas na mesma página possuem o mesmo identificador.')
                ids_pagina.add(peca.identificador)
                if peca.identificador and peca.identificador in vistos:
                    if vistos[peca.identificador] != peca:
                        raise ValueError('Uma linha mudou durante a leitura; conferência incompleta.')
                    continue
                if peca.checkbox_identificador and peca.checkbox_identificador in caixas:
                    raise ValueError('Checkbox compartilhado por linhas distintas; associação bloqueada.')
                if peca.identificador:
                    vistos[peca.identificador] = peca
                if peca.checkbox_identificador:
                    caixas[peca.checkbox_identificador] = peca.identificador
                leitura.pecas.append(peca)
            for nome, seletor in config.campos_totais.items():
                valor = _texto(popup, seletor)
                if valor is None:
                    raise ValueError('Total do Cilia configurado está vazio.')
                atual = decimal_brasileiro(valor, monetario=True)
                if nome in leitura.totais and leitura.totais[nome] != atual:
                    raise ValueError('Totais do pedido mudaram durante a leitura.')
                leitura.totais[nome] = atual
            badge_total = _total_nf_anexada(popup) if not config.total_linhas else None
            if config.total_linhas or badge_total is not None:
                texto_total = _texto(popup, config.total_linhas) if config.total_linhas else str(badge_total)
                if not texto_total or not re.fullmatch(r'[0-9]+', texto_total, re.ASCII):
                    raise ValueError('Contagem total de linhas inválida ou não mapeada.')
                total = int(texto_total)
                if total_esperado is not None and total != total_esperado:
                    raise ValueError('Contagem total mudou durante a leitura.')
                total_esperado = total
                if len(leitura.pecas) > total:
                    raise ValueError('Mais linhas lidas que o total declarado pelo portal.')
                if len(leitura.pecas) == total:
                    leitura.completa = True
                    break
            fim = _visiveis(popup.locator(config.fim_lista)) if config.fim_lista else []
            if len(fim) > 1:
                raise ValueError('Sinal de fim da lista é ambíguo.')
            if fim:
                if total_esperado is not None and len(leitura.pecas) != total_esperado:
                    raise ValueError('Fim da lista contradiz a contagem total.')
                leitura.completa = True
                break
            if paginar is None:
                raise ValueError('Completude não comprovada: confirme total_linhas/fim_lista e, se houver '
                                 'paginação ou virtualização, forneça um adaptador de consulta auditado. Nenhum botão foi acionado.')
            assinatura_anterior = assinatura
            paginar(page)  # Somente integração auditada; não há seletor genérico de clique.
        if not leitura.completa:
            leitura.pendencias.append('Limite de páginas atingido sem prova de completude.')
        if any(p.erros_leitura for p in leitura.pecas):
            leitura.completa = False
            leitura.pendencias.append('Uma ou mais linhas possuem campos obrigatórios, ID ou checkbox não verificáveis.')
    except (Error, ValueError, RuntimeError) as erro:
        leitura.completa = False
        # Exceções Playwright podem conter DOM; somente mensagens controladas são exibidas.
        leitura.pendencias.append(str(erro) if type(erro) is ValueError else 'Falha de leitura do DOM; confira os seletores confirmados.')
    return leitura
