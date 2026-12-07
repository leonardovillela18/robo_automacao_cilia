"""Seleciona somente checkboxes de itens conferidos; não inicia entrega."""
import os

from playwright.sync_api import Error
from cilia_consulta import FalhaEtapa, SeletoresCilia, _popup_com_tabela, _visiveis, identificar_resultado, _tabelas_pecas
from conferencia_cilia import (
    FALHA, PENDENCIAS, RelatorioConferencia, _produtos_do_xml, validar_finalizacao_bloqueada,
)
from leitura_pecas_cilia import (
    ConfiguracaoLeitura, _ler_linha, _texto, config_por_cabecalhos, ler_todas_pecas,
)


def selecionar_conferidas(page, nota, relatorio, *, config=None, seletores=None):
    validar_finalizacao_bloqueada()
    if not isinstance(relatorio, RelatorioConferencia):
        return
    if nota.origens.get('nbs_direto'):
        relatorio.avisos.append('Fluxo direto NBS: somente relatório; nenhuma peça selecionada ou entrega iniciada.')
        return
    if os.getenv('CILIA_MARCAR_CONFERIDAS', 'true').strip().lower() == 'false':
        relatorio.avisos.append('Seleção de peças desativada; somente relatório.')
        return
    alvos = [i for i in relatorio.itens if i.apta_checkbox and i.peca.checkbox_marcado is False]
    if not alvos or relatorio.status == FALHA:
        return
    try:
        if not relatorio.leitura_completa or not relatorio.documentos['XML'] or not nota.origens.get('empresa_cilia'):
            raise FalhaEtapa('XML, empresa ou leitura completa não confirmados para seleção.')
        registro = getattr(page, '_processo_cilia_confirmado', None)
        if not isinstance(registro, dict):
            raise FalhaEtapa('Processo não confirmado para seleção.')
        identificar_resultado([registro], nota.placa, nota)
        xml = RelatorioConferencia()
        produtos = _produtos_do_xml(nota, xml)
        if produtos is None or any(i.produto not in produtos for i in alvos):
            raise FalhaEtapa('XML mudou ou não comprova os itens da seleção.')
        config = config or ConfiguracaoLeitura.do_ambiente()
        seletores = seletores or SeletoresCilia.do_ambiente()
        atual = ler_todas_pecas(page, config=config, seletores=seletores)
        esperadas = {i.peca.identificador: i.peca for i in relatorio.itens if i.peca is not None}
        if not atual.completa or {p.identificador: p for p in atual.pecas} != esperadas:
            raise FalhaEtapa('Tabela mudou desde a conferência; seleção interrompida.')

        def tabela_confirmada():
            popups = _popup_com_tabela(page, seletores)
            if len(popups) != 1 or not popups[0].evaluate('(p,e)=>p===e', getattr(page, '_popup_pecas_elemento', None)):
                raise FalhaEtapa('Pop-up mudou; seleção interrompida.')
            tabelas = _tabelas_pecas(popups[0], seletores)
            if len(tabelas) != 1 or not tabelas[0].evaluate('(t,e)=>t===e', getattr(page, '_tabela_pecas_elemento', None)):
                raise FalhaEtapa('Tabela mudou; seleção interrompida.')
            return tabelas[0]

        config, _ = config_por_cabecalhos(tabela_confirmada(), config)
        for item in alvos:
            page.wait_for_timeout(1000)
            tabela = tabela_confirmada()
            linhas = tabela.locator(config.linhas)
            candidatas = []
            for indice in range(linhas.count()):
                linha = linhas.nth(indice)
                identificador = (_texto(linha, config.id_linha) if config.id_linha
                                 else linha.get_attribute(config.atributo_id_linha))
                if identificador == item.peca.identificador:
                    candidatas.append(linha)
            if len(candidatas) != 1:
                raise FalhaEtapa('Linha da peça não é única; seleção interrompida.')
            linha = candidatas[0]
            if _ler_linha(linha, config, set()) != item.peca:
                raise FalhaEtapa('Dados ou estado da peça mudaram; seleção interrompida.')
            caixas = linha.locator(config.checkbox)
            if caixas.count() != 1 or caixas.first.get_attribute('type') != 'checkbox':
                raise FalhaEtapa('Checkbox nativo não identificado de forma única; seleção interrompida.')
            caixa = caixas.first.element_handle()
            linha_fixa = linha.element_handle()
            if (caixa is None or linha_fixa is None or not linha_fixa.evaluate('(r,c)=>r.contains(c)', caixa)
                    or (not config.id_linha and linha_fixa.get_attribute(config.atributo_id_linha) != item.peca.identificador)):
                raise FalhaEtapa('Vínculo da linha com o checkbox mudou; seleção interrompida.')
            caixa.set_checked(True)
            tabela_confirmada()
            if not caixa.evaluate('e=>e.isConnected') or not caixa.is_checked():
                raise FalhaEtapa('Seleção do checkbox não confirmada; nenhuma repetição.')
            relatorio.selecionadas.append(item.peca.identificador)
            item.peca.checkbox_marcado = True
            print(f'[CILIA] Peça {item.peca.codigo}: checkbox selecionado após conferência. Entrega não iniciada.', flush=True)
        if relatorio.selecionadas:
            relatorio.avisos = [a for a in relatorio.avisos if 'caixa(s) apta(s) não marcada(s)' not in a]
            relatorio.avisos.append('Checkboxes de peças conferidas selecionados por autorização do usuário. Entrega não iniciada nem finalizada.')
    except (FalhaEtapa, Error, ValueError) as erro:
        # Só publica nossos motivos controlados, nunca respostas/documentos.
        motivo = str(erro) if isinstance(erro, FalhaEtapa) else 'Falha ao validar ou selecionar checkbox; nenhuma repetição.'
        relatorio.pendencias.append(motivo)
        relatorio.status = PENDENCIAS
