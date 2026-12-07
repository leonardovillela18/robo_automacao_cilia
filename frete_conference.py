"""Consulta de notas fiscais no Conference, na sequência indicada."""
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

from playwright.sync_api import TimeoutError
from fluxo_pecas import FalhaEtapa, listar_empresas
from interacoes import preencher, pausar

FRETE = 'xpath=/html/body/div[2]/div[2]/div/div/div[6]/i'
MENU = 'xpath=/html/body/nav/div/div[2]/ul[1]/li[1]/a'
SUBMENU = 'xpath=/html/body/nav/div/div[2]/ul[1]/li[1]/ul/li[5]/a'
EMPRESA = 'xpath=//*[@id="not_empresa"]'
CONSULTA = 'xpath=//*[@id="not_nota"]'
BUSCAR = 'xpath=/html/body/div[2]/div[2]/div[4]/button'
BAIXAR = 'xpath=/html/body/div[2]/div[3]/div/div/table/tbody/tr/td[15]/i'
PASTA_XML = Path(__file__).resolve().parent / 'notas_fiscais'


def baixar_abrir_xml(page, clicar, *, pasta=PASTA_XML, timeout=60000, metricas=None):
    botao = page.locator(BAIXAR)
    botao.first.wait_for(state='visible')
    if botao.count() != 1:
        raise FalhaEtapa('Mais de uma nota encontrada. Nenhum XML foi escolhido automaticamente.')
    try:
        with page.expect_download(timeout=timeout) as evento:
            clicar(page, botao)
        download = evento.value
        if download.failure():
            raise FalhaEtapa('O navegador informou falha no download do XML.')
        pasta = Path(pasta).resolve()
        pasta.mkdir(parents=True, exist_ok=True)
        destino = pasta / f'nota_{uuid4().hex}.xml'
        download.save_as(destino)
    except TimeoutError:
        raise FalhaEtapa('O download do XML não chegou no prazo. O clique não será repetido.') from None
    try:
        ElementTree.parse(destino)
    except (ElementTree.ParseError, OSError):
        raise FalhaEtapa('O arquivo recebido não é um XML válido. Confira a consulta no Conference.') from None
    print(f'[DOWNLOAD] XML salvo em: {destino}', flush=True)
    if metricas is not None:
        metricas.evento('INVOICE_DOWNLOADED')
    # A barra do navegador não faz parte do DOM acessível por XPath.
    pausar(page)
    page.keyboard.press('Control+j')
    xml = page.context.new_page()
    page._pagina_xml = xml
    xml.goto(destino.as_uri(), wait_until='domcontentloaded')
    xml.bring_to_front()
    return destino


def processar_frete(page, clicar, escolher_empresa, numero_nota, *, metricas=None, pasta=PASTA_XML, timeout_download=60000):
    if not numero_nota.strip():
        raise FalhaEtapa('O número da nota fiscal não pode ficar vazio.')
    if getattr(page, '_frete_iniciado', False):
        raise FalhaEtapa('A etapa de Frete já foi iniciada. Nenhuma repetição automática.')
    page._frete_iniciado = True
    if metricas is not None:
        metricas.evento('FREIGHT_OPEN', etapa='FRETE')
    print('[CONFERENCE] Abrindo Frete e os menus indicados', flush=True)
    clicar(page, page.locator(FRETE))
    clicar(page, page.locator(MENU))
    clicar(page, page.locator(SUBMENU))

    select = page.locator(EMPRESA)
    clicar(page, select)
    select.press('Escape')
    # Aguarda o carregamento do seletor sem preencher ou clicar outra vez.
    page.wait_for_function("""xpath => {
        const e=document.evaluate(xpath,document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;
        return e && !e.disabled && [...e.options].some(o => !o.disabled && o.value!=='' && !/^(selecione|escolha)(\\s|$)/i.test(o.textContent.trim()));
    }""", arg=EMPRESA.removeprefix('xpath='), timeout=30000)
    print('[CONFERENCE] Escolha a empresa para consultar as notas fiscais', flush=True)
    alvo = escolher_empresa(listar_empresas(select))
    if alvo is None:
        return 'cancelado'
    if alvo.identificador not in {e.identificador for e in listar_empresas(select)}:
        raise FalhaEtapa('A empresa escolhida deixou de estar disponível no campo de notas fiscais.')
    if getattr(page, '_interacoes_visiveis', False):
        pausar(page)
    select.select_option(value=alvo.identificador)
    if select.input_value() != alvo.identificador:
        raise FalhaEtapa('A seleção da empresa no Frete não foi confirmada.')
    print('[CONFERENCE] Empresa da consulta selecionada', flush=True)

    campo = page.locator(CONSULTA)
    clicar(page, campo)
    preencher(page, campo, numero_nota, lambda *_: None)
    if campo.input_value() != numero_nota:
        raise FalhaEtapa('O portal alterou o número da nota fiscal. Confira o campo antes de pesquisar.')
    clicar(page, page.locator(BUSCAR))

    print('[CONFERENCE] Pesquisa da nota fiscal enviada.', flush=True)
    baixar_abrir_xml(page, clicar, pasta=pasta, timeout=timeout_download, metricas=metricas)
    return 'sucesso'
