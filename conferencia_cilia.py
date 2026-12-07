"""Orquestra leitura e relatório. Não implementa nenhuma ação de entrega."""
import hashlib
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from cilia_consulta import FalhaEtapa, identificar_resultado
from conferencia_pecas import (
    AMBIGUA, CONFERIDA, INSUFICIENTE, ItemConferencia, PoliticaComparacao,
    comparar_pecas, resumo_itens,
)
from documentos_conference import (
    MAX_DOCUMENTO, extensao_documento, ler_xml, validar_identidade_xml,
)
from conference_api import ErroConference
from leitura_pecas_cilia import ler_todas_pecas
from notas_conference import DadosNotaFiscal, numero_canonico

PERMITIR_FINALIZACAO = False
APTA = 'APTA PARA REVISÃO E FINALIZAÇÃO'
PENDENCIAS = 'COM PENDÊNCIAS'
FALHA = 'FALHA NA CONFERÊNCIA'
INCOMPLETA = 'CONFERÊNCIA INCOMPLETA'


def validar_finalizacao_bloqueada(*, permitir_entrega=False):
    if permitir_entrega and PERMITIR_FINALIZACAO is False and os.getenv('PERMITIR_FINALIZACAO', '').strip().lower() == 'true':
        return
    if PERMITIR_FINALIZACAO is not False or os.getenv('PERMITIR_FINALIZACAO', 'false').strip().lower() not in {'false', '0'}:
        raise FalhaEtapa('PERMITIR_FINALIZACAO deve permanecer false. Não existe finalização neste fluxo.')


def _arquivo(caminho):
    if not caminho:
        raise ValueError('Documento não disponível.')
    with Path(caminho).open('rb') as stream:
        conteudo = stream.read(MAX_DOCUMENTO + 1)
    if not conteudo or len(conteudo) > MAX_DOCUMENTO:
        raise ValueError('Documento vazio ou excessivo.')
    return conteudo


@dataclass
class RelatorioConferencia:
    itens: list = field(default_factory=list)
    status: str = FALHA
    pendencias: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    documentos: dict = field(default_factory=lambda: {'XML': False, 'PDF': False, 'Comprovante': False})
    comprovante_vinculado: bool = False
    leitura_completa: bool = False
    total_cilia: int = 0
    total_nf: int = 0
    campos_cilia: set = field(default_factory=set)
    totais: dict = field(default_factory=dict)
    politica: PoliticaComparacao = field(default_factory=PoliticaComparacao)
    selecionadas: list[str] = field(default_factory=list)
    nf_completa: bool | None = None

    @property
    def resumo(self):
        return resumo_itens(self.itens)


def _produtos_do_xml(nota, relatorio):
    try:
        conteudo = _arquivo(nota.caminho_xml)
        if not nota.cnpj_empresa:
            raise ValueError('CNPJ emitente esperado não disponibilizado para validar a NF.')
        dados = ler_xml(conteudo)
        validar_identidade_xml(dados, nota)
        hash_anterior = nota.origens.get('sha256_xml')
        if hash_anterior and hashlib.sha256(conteudo).hexdigest() != hash_anterior:
            raise ValueError('XML local diverge do arquivo consultado na API.')
        ids = [p.numero_item for p in dados['produtos']]
        if not ids or any(not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError('XML sem itens identificáveis de forma única.')
        for campo in ('produtos', 'valor_total_nf', 'totais_nf', 'emitente', 'destinatario'):
            setattr(nota, campo, dados[campo])
        relatorio.documentos['XML'] = True
        return dados['produtos']
    except (ErroConference, OSError, ValueError, TypeError):
        relatorio.pendencias.append('XML indisponível, inválido ou sem identidade/integridade confirmada para a NF. Nenhum item será marcado.')
        return None


def _documentos_complementares(nota, relatorio):
    try:
        extensao_documento(_arquivo(nota.caminho_pdf), 'pdf')
        relatorio.documentos['PDF'] = True
        relatorio.avisos.append('PDF disponível como apoio; não houve OCR nem conferência visual automática.')
    except (ErroConference, OSError, ValueError, TypeError):
        relatorio.avisos.append('PDF complementar não disponível ou inválido.')
    try:
        conteudo = _arquivo(nota.caminho_comprovante)
        extensao_documento(conteudo, 'comprovante')
        relatorio.documentos['Comprovante'] = True
        origem = nota.origens.get('comprovante_consulta', {})
        vinculo = (
            isinstance(origem, dict)
            and str(origem.get('empresa')) == str(nota.codigo_empresa_conference)
            and bool(nota.codigo_empresa_conference)
            and numero_canonico(origem.get('nota')) == numero_canonico(nota.numero)
            and numero_canonico(origem.get('serie')) == numero_canonico(nota.serie)
            and origem.get('sha256') == hashlib.sha256(conteudo).hexdigest()
        )
        if not vinculo:
            raise ValueError()
        relatorio.comprovante_vinculado = True
        relatorio.avisos.append('Comprovante vinculado à consulta exata de empresa/NF/série, com assinatura de tipo e hash verificados. Conteúdo visual não verificado.')
    except (ErroConference, OSError, ValueError, TypeError):
        relatorio.pendencias.append('Comprovante ausente, inválido ou sem vínculo comprovado à consulta exata da NF.')


def _totais(nota, produtos, leitura, relatorio):
    if all(isinstance(p.valor_total, Decimal) for p in produtos):
        relatorio.totais['Soma dos itens XML (todos)'] = sum((p.valor_total for p in produtos), Decimal(0))
    if all(isinstance(p.valor_total, Decimal) for p in leitura.pecas):
        relatorio.totais['Soma dos itens Cilia lidos'] = sum((p.valor_total for p in leitura.pecas), Decimal(0))
    for nome, valor in nota.totais_nf.items():
        if valor is not None:
            relatorio.totais['NF-e/' + nome] = valor
    if nota.valor_total_nf is None:
        relatorio.pendencias.append('Valor total da NF ausente no XML.')
    elif nota.valor_total_nf < 0:
        relatorio.pendencias.append('Valor total da NF negativo; revisão obrigatória.')
    if all(p.compoe_total is not None and isinstance(p.valor_total, Decimal) for p in produtos):
        subtotal = sum((p.valor_total for p in produtos if p.compoe_total), Decimal(0))
        declarado = nota.totais_nf.get('vProd')
        if declarado is not None and subtotal != declarado:
            relatorio.pendencias.append('Soma de produtos com indTot=1 diverge do vProd declarado no XML.')
        if declarado is None:
            relatorio.avisos.append('vProd não disponibilizado no total da NF; subtotal não validado.')
    else:
        relatorio.avisos.append('Composição de vProd não conferida: indTot/valor não disponível em todos os itens.')
    for nome, valor in leitura.totais.items():
        relatorio.totais['Cilia/' + nome] = valor
        if nota.totais_nf.get(nome) is None:
            relatorio.avisos.append('Total Cilia/' + nome + ' não possui campo correspondente disponível no XML.')
        elif valor != nota.totais_nf[nome]:
            relatorio.pendencias.append('Total ' + nome + ' do Cilia diverge do XML.')
    if not leitura.totais:
        relatorio.avisos.append('Totais, descontos, frete, seguro e despesas do Cilia não mapeados; comparação global não realizada.')
    relatorio.avisos.append('A soma das peças não foi equiparada ao total da NF: a composição pode incluir frete, descontos, seguro, impostos e outras parcelas.')


def conferir_pedido(page, nota, *, leitura=None, config=None, seletores=None, politica=None, imprimir=True):
    validar_finalizacao_bloqueada()
    try:
        politica = politica or PoliticaComparacao(
            Decimal(os.getenv('CONFERENCIA_TOLERANCIA_MONETARIA', '0.00')),
            os.getenv('CONFERENCIA_JUSTIFICATIVA_TOLERANCIA', ''))
    except (ValueError, ArithmeticError):
        raise FalhaEtapa('Tolerância monetária inválida: use centavos não negativos e justificativa explícita; padrão 0.00.') from None
    relatorio = RelatorioConferencia(politica=politica)
    contexto_valido = True
    try:
        if getattr(page, '_tabela_pecas_aberta', False) is not True or not nota.origens.get('empresa_cilia'):
            raise FalhaEtapa('Contexto da empresa/tabela não confirmado.')
        if leitura is None and (getattr(page, '_popup_pecas_elemento', None) is None
                                or getattr(page, '_tabela_pecas_elemento', None) is None):
            raise FalhaEtapa('Vínculo DOM do processo e da tabela não confirmado.')
        registro = getattr(page, '_processo_cilia_confirmado', None)
        if not isinstance(registro, dict):
            raise FalhaEtapa('Processo não confirmado.')
        identificar_resultado([registro], nota.placa, nota)
        nota.origens['processo_cilia_confirmado'] = dict(registro)
    except FalhaEtapa:
        contexto_valido = False
        relatorio.pendencias.append('Empresa, veículo ou processo da tabela não confirmado; conferência sem comprovação de contexto.')
    leitura = leitura if leitura is not None else ler_todas_pecas(page, config=config, seletores=seletores)
    relatorio.total_cilia = len(leitura.pecas)
    relatorio.campos_cilia = set(leitura.campos_encontrados)
    relatorio.leitura_completa = leitura.completa
    relatorio.pendencias.extend(leitura.pendencias)
    if not leitura.completa:
        relatorio.pendencias.append('Não foi comprovada a leitura completa de todas as peças.')
    produtos = _produtos_do_xml(nota, relatorio)
    relatorio.total_nf = len(produtos) if produtos is not None else 0
    if produtos is not None:
        for nome, valor in nota.totais_nf.items():
            if valor is not None:
                relatorio.totais['NF-e/' + nome] = valor
    _documentos_complementares(nota, relatorio)
    for pendencia in nota.pendencias:
        if pendencia.startswith('PDF preservado'):
            relatorio.avisos.append(pendencia)
        else:
            relatorio.pendencias.append(pendencia)
    falha_calculo = False
    if produtos is None or not contexto_valido or not leitura.completa:
        relatorio.itens = [ItemConferencia(INSUFICIENTE, p, motivos=['XML, contexto ou completude da leitura não comprovados.']) for p in leitura.pecas]
        if produtos is not None:
            relatorio.itens.extend(ItemConferencia(INSUFICIENTE, produto=p, indice_nf=i,
                motivos=['Item do XML disponível; associação à tabela ainda não comprovada.']) for i, p in enumerate(produtos))
    else:
        try:
            relatorio.itens = comparar_pecas(leitura.pecas, produtos, relatorio.politica)
            _totais(nota, produtos, leitura, relatorio)
        except (ValueError, ArithmeticError):
            falha_calculo = True
            relatorio.pendencias.append('Não foi possível comparar valores numéricos de forma segura.')
            relatorio.itens = [ItemConferencia(INSUFICIENTE, p) for p in leitura.pecas]
    nao_marcadas = sum(i.apta_checkbox and i.peca.checkbox_marcado is False for i in relatorio.itens)
    if nao_marcadas:
        relatorio.avisos.append(f'{nao_marcadas} caixa(s) apta(s) não marcada(s): estado preservado. Eventos de gravação não auditados; modo somente leitura.')
    if any(i.situacao == CONFERIDA and not i.apta_checkbox for i in relatorio.itens):
        relatorio.pendencias.append('Existe peça conferida sem associação ou estado verificável do checkbox.')
    if not nota.seguradora:
        relatorio.pendencias.append('Seguradora da NF não identificada.')
    for item in relatorio.itens:
        if item.peca and item.peca.checkbox_marcado and item.situacao != CONFERIDA:
            relatorio.pendencias.append('Existe checkbox preexistente selecionado em item não conferido; estado preservado para revisão.')
    relatorio.pendencias = list(dict.fromkeys(relatorio.pendencias))
    relatorio.avisos = list(dict.fromkeys(relatorio.avisos))
    if not leitura.completa or produtos is None or not contexto_valido or falha_calculo:
        relatorio.status = FALHA
    elif relatorio.pendencias or not relatorio.itens or any(i.situacao != CONFERIDA for i in relatorio.itens):
        relatorio.status = PENDENCIAS
    else:
        relatorio.status = APTA
    if nota.origens.get('nbs_direto'):
        relatorio.pendencias.append('Placa informada manualmente, sem vínculo NF/veículo comprovado pela API; '
                                   'relatório de comparação apenas, sem autorização para confirmar.')
        relatorio.pendencias.append('PDF: localização de códigos em texto não comprova leitura completa nem igualdade de valores.')
        if relatorio.status != FALHA:
            relatorio.status = PENDENCIAS
    if imprimir:
        imprimir_relatorio(nota, relatorio)
    return relatorio


def _valor(valor):
    return 'não disponível' if valor is None else str(valor).replace('.', ',')


def imprimir_relatorio(nota, relatorio):
    print('\n' + '-' * 60 + '\nRELATÓRIO DA NOTA FISCAL\n' + '-' * 60)
    for rotulo, valor in (
        ('Número da NF', nota.origens.get('numero_informado', nota.numero)),
        ('Placa informada', nota.origens.get('placa_informada')),
        ('Placa retornada pela API', nota.origens.get('placa_api', nota.placa)),
        ('Série', nota.serie),
        ('Empresa', nota.empresa_conference), ('Seguradora', nota.seguradora),
        ('Código empresa_erp (NBS)', nota.empresa_erp),
        ('Sinistro', nota.identificador_sinistro),
        ('Processo', nota.identificador_processo), ('Pedido', nota.identificador_pedido),
        ('Valor total da NF', nota.valor_total_nf),
    ):
        print(f'{rotulo}: {_valor(valor)}')
    print('Vínculo NF/veículo confirmado: ' + ('SIM' if nota.origens.get('vinculo_veiculo_confirmado') is True else 'NÃO COMPROVADO PELA ENTRADA MANUAL'))
    processo = nota.origens.get('processo_cilia_confirmado')
    print('Processo encontrado: ' + ('SIM' if isinstance(processo, dict) else 'não confirmado'))
    if isinstance(processo, dict):
        for campo in ('identificador_processo', 'identificador_pedido', 'identificador_sinistro', 'identificador_orcamento'):
            if processo.get(campo):
                print(f'Cilia/{campo}: {processo[campo]}')
    for documento, disponivel in relatorio.documentos.items():
        print(f'{documento} disponível: {"SIM" if disponivel else "NÃO"}')
    print('Comprovante vinculado à consulta desta NF: ' + ('SIM' if relatorio.comprovante_vinculado else 'NÃO'))
    print('Leitura completa: ' + ('SIM' if relatorio.leitura_completa else 'NÃO'))
    print('Campos encontrados no Cilia: ' + (', '.join(sorted(relatorio.campos_cilia)) or 'nenhum confirmado'))
    print(f'Total de peças no Cilia lidas: {relatorio.total_cilia}; itens da NF disponíveis: {relatorio.total_nf}')
    print('Tolerância monetária: ' + str(relatorio.politica.tolerancia) + ' — ' + (relatorio.politica.justificativa or 'igualdade em centavos'))
    for nome, quantidade in relatorio.resumo.items():
        print(f'{nome}: {quantidade}')
    print('\n' + '-' * 60 + '\nCONFERÊNCIA DAS PEÇAS\n' + '-' * 60)
    if not relatorio.itens:
        print('Comparação indisponível: leitura e associação dos itens ainda não concluídas.')
        for produto in nota.produtos:
            print(f'Item obtido da NF (não conferido): {produto.codigo or "sem código"}; '
                  f'{produto.descricao or "sem descrição"}; quantidade={_valor(produto.quantidade)}; '
                  f'unitário={_valor(produto.valor_unitario)}; total={_valor(produto.valor_total)}; '
                  'Cilia=não disponível; resultado=DADOS INSUFICIENTES')
    for item in relatorio.itens:
        peca, produto = item.peca, item.produto
        origem = peca or produto
        print('\n[' + ('OK' if item.situacao == CONFERIDA else 'REVISAR') + '] ' + str(origem.codigo or 'sem código'))
        print('Linha Cilia: ' + (peca.identificador or 'sem ID' if peca else 'não encontrada')
              + '; item NF: ' + (str(produto.numero_item or item.indice_nf) if produto else 'sem associação comprovada'))
        print('Descrição: ' + str(origem.descricao or 'não disponível'))
        if peca and peca.valor_exibido is not None:
            print('Preço exibido no Cilia (base unitária/total não presumida): ' + _valor(peca.valor_exibido))
        for campo, rotulo in (('quantidade', 'Quantidade'), ('valor_unitario', 'Valor unitário (R$)'), ('valor_total', 'Valor total (R$)')):
            print(f'{rotulo}: NF={_valor(getattr(produto, campo, None))}; Cilia={_valor(getattr(peca, campo, None))}')
        print('Situação: ' + item.situacao)
        if peca:
            estado = 'já selecionado' if peca.checkbox_marcado else 'não selecionado' if peca.checkbox_marcado is False else 'desconhecido'
            print('Checkbox: ' + estado + '; associação para seleção verificada: ' + ('SIM' if item.apta_checkbox else 'NÃO'))
            for erro in peca.erros_leitura:
                print('Leitura: ' + erro)
        for motivo in item.motivos:
            print('Motivo: ' + motivo)
    for nome, valor in relatorio.totais.items():
        print(f'{nome}: {_valor(valor)}')
    for aviso in relatorio.avisos:
        print('Observação: ' + aviso)
    for pendencia in relatorio.pendencias:
        print('Pendência: ' + pendencia)
    print('\n' + '-' * 60 + '\nRESUMO\n' + '-' * 60)
    print(f'Total de peças: NF={relatorio.total_nf}; Cilia={relatorio.total_cilia}')
    print('Peças conferidas: ' + str(relatorio.resumo['conferidas']))
    print('Peças selecionadas nesta execução: ' + str(len(relatorio.selecionadas)))
    print('Peças divergentes: ' + str(sum(bool(i.divergencias) for i in relatorio.itens)))
    print('Peças ausentes: ' + str(sum(i.situacao.startswith('NÃO ENCONTRADA') for i in relatorio.itens)))
    print('Dados indisponíveis (itens): ' + (str(sum(i.situacao == INSUFICIENTE for i in relatorio.itens))
          if relatorio.itens else 'quantidade não determinável; comparação não concluída'))
    status = INCOMPLETA if relatorio.status == FALHA else relatorio.status
    print('\nSITUAÇÃO DA CONFERÊNCIA: ' + status)
    if status == APTA:
        print('A conferência não encontrou impedimentos conhecidos. O processo aparenta estar apto para revisão humana e eventual finalização.')
    elif status == INCOMPLETA:
        print('Faltam dados essenciais; não é possível concluir se o processo está apto.')
    if nota.origens.get('entrega_confirmacao_enviada'):
        print('Confirmação de entrega tentada; resultado deve ser verificado no portal. Não repetir automaticamente.')
    elif os.getenv('PERMITIR_FINALIZACAO','false').strip().lower()=='true':
        print('PERMITIR_FINALIZACAO=true — confirmação de entrega ainda não enviada.')
    else:
        print('PERMITIR_FINALIZACAO=false — PROCESSO NÃO FINALIZADO.')
    print('-' * 60)


def imprimir_relatorio_parcial(nota, etapa, motivo):
    """Relatório local sem despejar respostas da API ou conteúdo dos documentos."""
    nota = nota if nota is not None else DadosNotaFiscal(numero='não disponível')
    relatorio = RelatorioConferencia(pendencias=[f'Etapa interrompida: {etapa}. {motivo}'])
    relatorio.pendencias.extend(nota.pendencias)
    relatorio.total_nf = len(nota.produtos)
    # Valida apenas arquivos efetivamente recebidos, sem novas consultas.
    if nota.caminho_xml:
        _produtos_do_xml(nota, relatorio)
    _documentos_complementares(nota, relatorio)
    imprimir_relatorio(nota, relatorio)
    return relatorio
