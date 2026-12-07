"""Anexa o XML da nota às peças em Aguardando NF."""

import hashlib
import os
import re
from collections import Counter
from pathlib import Path

from playwright.sync_api import TimeoutError

from cilia_consulta import FalhaEtapa, _unico, identificar_resultado
from selecao_codigos_pdf import CODIGO, MARCADOR
from selecao_valores_pdf import normalizar_codigo


AGUARDANDO = re.compile(r'^(?:Aguardando|Ag\.?)\s+(?:NF|Nota Fiscal)$', re.I)
TITULO = re.compile(r'^Peças aguardando nota fiscal$', re.I)
ROTULO_UPLOAD = 'Clique para localizar'
ROTULO_CONFIRMACAO = re.compile(r'^\s*Alterar status da t[ae]refa\s*$', re.I)


def _painel_nota(page):
    titulo = _unico(page.get_by_text(TITULO), 'Título Peças aguardando nota fiscal')
    # O cabeçalho pode ficar fora do contêiner apontado pelo XPath do conteúdo.
    return _unico(titulo.locator(
        "xpath=ancestor::*[not(self::html or self::body) and .//table[.//input[@type='checkbox']]"
        f" and .//*[normalize-space(.)='{ROTULO_UPLOAD}']][1]"),
        'Painel com tabela e anexo de nota fiscal', timeout=15000)


def _linhas(tabela):
    for linha in tabela.locator('xpath=./tbody/tr').all():
        if not linha.is_visible():
            continue
        codigo = linha.locator(CODIGO)
        caixa = linha.locator('xpath=./td[1]//input[@type="checkbox"]')
        if codigo.count() != 1 or caixa.count() != 1:
            raise FalhaEtapa('Linha sem código ou caixa de seleção única na etapa de nota fiscal.')
        yield linha, normalizar_codigo(codigo.inner_text()), caixa


def anexar_nota_fiscal(page, clicar, controle, nota, registro, chaves):
    if os.getenv('PERMITIR_FINALIZACAO', '').strip().lower() != 'true':
        raise FalhaEtapa('Ative PERMITIR_FINALIZACAO para enviar o XML e alterar o status da nota fiscal.')
    identificar_resultado([registro], nota.placa, nota)
    if not nota.caminho_xml:
        raise FalhaEtapa('XML da nota fiscal indisponível para anexo.')
    caminho = Path(nota.caminho_xml)
    xml = caminho.read_bytes()
    if caminho.suffix.lower() != '.xml' or hashlib.sha256(xml).hexdigest() != nota.origens.get('sha256_xml'):
        raise FalhaEtapa('XML da nota fiscal sem integridade confirmada.')
    codigos = Counter(codigo for codigo, _ in chaves)
    if not codigos or max(codigos.values()) != 1:
        raise FalhaEtapa('A seleção no formulário da nota exige um código único por peça.')

    clicar(page, controle)
    painel = _painel_nota(page)
    tabela = _unico(painel.locator('table').filter(
        has=page.locator('tbody input[type="checkbox"]')).filter(has=page.get_by_text(AGUARDANDO)),
        'Tabela de peças aguardando nota fiscal')

    def conferir_linhas():
        linhas = list(_linhas(tabela))
        alvos = [(linha, codigo, caixa) for linha, codigo, caixa in linhas if codigo in codigos]
        if Counter(codigo for _, codigo, _ in alvos) != codigos:
            raise FalhaEtapa('Os códigos esperados estão ausentes ou duplicados na tabela da nota fiscal.')
        for linha, codigo, caixa in linhas:
            if codigo in codigos:
                _unico(linha.get_by_text(AGUARDANDO), f'Status Aguardando NF da peça {codigo}')
            elif caixa.is_checked():
                raise FalhaEtapa(f'A peça {codigo} está marcada sem pertencer ao grupo da nota fiscal.')
        return alvos

    conferir_linhas()
    upload = _unico(painel.get_by_text(ROTULO_UPLOAD, exact=True), 'Área de anexo da nota fiscal')
    anexos = painel.locator('.el-upload-list__item').filter(visible=True)
    if anexos.count():
        raise FalhaEtapa('A área de upload já contém um arquivo.')
    try:
        with page.expect_file_chooser(timeout=10000) as escolha:
            clicar(page, upload)
        seletor = escolha.value
        seletor.set_files({'name': caminho.name, 'mimeType': 'application/xml', 'buffer': xml})
    except TimeoutError:
        raise FalhaEtapa('O Cilia não abriu o seletor de arquivos para a nota fiscal.') from None
    nome = painel.get_by_text(caminho.name, exact=True).or_(painel.get_by_title(caminho.name, exact=True))
    _unico(nome, 'Nome do XML anexado', timeout=30000)

    for codigo in codigos:
        linha, _, caixa = next(alvo for alvo in conferir_linhas() if alvo[1] == codigo)
        if not caixa.is_checked():
            clicar(page, _unico(linha.locator(MARCADOR), f'Seleção da peça {codigo}'))
    if any(not caixa.is_checked() for _, _, caixa in conferir_linhas()):
        raise FalhaEtapa('O Cilia não confirmou todas as seleções da nota fiscal.')
    _unico(nome, 'Nome do XML anexado')
    botao = _unico(painel.get_by_role('button', name=ROTULO_CONFIRMACAO), 'Botão Alterar status da tarefa')
    clicar(page, botao)
    try:
        painel.wait_for(state='hidden', timeout=30000)
    except TimeoutError:
        raise FalhaEtapa('O painel da nota permaneceu aberto após Alterar status da tarefa.') from None
    print(f'[CILIA] XML da NF {nota.numero} submetido em Aguardando NF: {caminho.name}.', flush=True)
