"""Seleção autorizada por código PDF/Cilia. Nunca aciona entrega."""
import hashlib
import os
import re
from collections import Counter
from io import BytesIO

from playwright.sync_api import Error
from cilia_consulta import FalhaEtapa, SeletoresCilia, _popup_com_tabela, _visiveis, identificar_resultado, _tabelas_pecas
from conferencia_cilia import PENDENCIAS, RelatorioConferencia, _arquivo, _produtos_do_xml, validar_finalizacao_bloqueada

CODIGO = 'xpath=./td[4]/div/span'
DESCRICAO = 'xpath=./td[5]/div/div/div[2]/div[1]'
MARCADOR = 'xpath=./td[1]/div/label/span/span'


def codigos_pdf(nota, produtos):
    """Códigos exatos do XML presentes na seção de produtos do PDF íntegro."""
    from pypdf import PdfReader
    conteudo = _arquivo(nota.caminho_pdf)
    if hashlib.sha256(conteudo).hexdigest() != nota.origens.get('sha256_pdf'):
        raise FalhaEtapa('PDF sem integridade confirmada; nenhuma seleção permitida.')
    leitor = PdfReader(BytesIO(conteudo))
    if len(leitor.pages) > 200:
        raise FalhaEtapa('PDF excede o limite de páginas de leitura.')
    secoes = []
    for pagina in leitor.pages:
        texto = pagina.extract_text(extraction_mode='layout') or ''
        inicio = re.search(r'DADOS\s+DOS?\s+PRODUTOS?(?:\s*/\s*SERVI[ÇC]OS?)?', texto, re.I)
        if inicio:
            trecho = texto[inicio.end():]
            fim = re.search(r'C[ÁA]LCULO\s+DO\s+ISSQN|DADOS\s+ADICIONAIS|INFORMA[ÇC][ÕO]ES\s+COMPLEMENTARES|RESERVADO\s+AO\s+FISCO', trecho, re.I)
            secoes.append(trecho[:fim.start()] if fim else trecho)
    if not secoes:
        raise FalhaEtapa('Seção de produtos não identificada no texto do PDF; leitura/OCR precisa ser validada antes de marcar.')
    texto = '\n'.join(secoes)
    quantidades = Counter(p.codigo for p in produtos if p.codigo)
    encontrados, ambiguos = set(), set()
    for codigo, quantidade in quantidades.items():
        ocorrencias = len(re.findall(r'(?<![A-Za-z0-9])' + re.escape(codigo) + r'(?![A-Za-z0-9])', texto))
        if ocorrencias and (quantidade != 1 or ocorrencias != 1):
            ambiguos.add(codigo)
        elif ocorrencias == 1:
            encontrados.add(codigo)
    return encontrados, ambiguos


def comparar_e_selecionar(page, nota, *, seletores=None, extrair_pdf=codigos_pdf):
    validar_finalizacao_bloqueada()
    relatorio = RelatorioConferencia(status=PENDENCIAS)
    relatorio.avisos.append('Seleção somente por código PDF/Cilia; não confirma valores, quantidades ou entrega.')
    page._relatorio_conferencia = relatorio
    print('\nPEÇAS DO CILIA — comparação por código com o PDF')
    try:
        if not nota.origens.get('empresa_cilia') or not nota.origens.get('nbs_documento_validado'):
            raise FalhaEtapa('Empresa ou documento NBS não confirmado.')
        registro = getattr(page, '_processo_cilia_confirmado', None)
        if not isinstance(registro, dict):
            raise FalhaEtapa('Processo Cilia não confirmado.')
        identificar_resultado([registro], nota.placa, nota)
        seletores = seletores or SeletoresCilia.do_ambiente()

        def tabela_atual():
            popups = _popup_com_tabela(page, seletores)
            if len(popups) != 1 or not popups[0].evaluate('(p,e)=>p===e', getattr(page, '_popup_pecas_elemento', None)):
                raise FalhaEtapa('Pop-up não é o mesmo do processo aberto.')
            tabelas = _tabelas_pecas(popups[0], seletores)
            if len(tabelas) != 1 or not tabelas[0].evaluate('(t,e)=>t===e', getattr(page, '_tabela_pecas_elemento', None)):
                raise FalhaEtapa('Tabela mudou durante a leitura.')
            return popups[0], tabelas[0]

        def texto(linha, seletor):
            campo = linha.locator(seletor)
            if campo.count() != 1:
                raise FalhaEtapa('Código ou descrição da linha não identificado de forma única.')
            valor = campo.inner_text().strip()
            if not valor:
                raise FalhaEtapa('Código ou descrição vazio na linha.')
            return valor

        popup, tabela = tabela_atual()
        linhas = tabela.locator('xpath=./tbody/tr')
        snapshot = [(texto(linhas.nth(i), CODIGO), texto(linhas.nth(i), DESCRICAO),
                     linhas.nth(i).element_handle()) for i in range(linhas.count())]
        relatorio.total_cilia = len(snapshot)
        for codigo, descricao, _ in snapshot:
            print(f'{codigo} | {descricao}')
        totais = popup.evaluate(r'''p => [...new Set([...p.querySelectorAll('button,a,span,[role=button]')]
            .map(e=>(e.textContent||'').replace(/\s+/g,' ').trim()
            .match(/^(?:Nota Fiscal Anexada|Enviando sem atraso|Peças enviando sem atraso)\s+(\d+)$/i))
            .filter(Boolean).map(m=>Number(m[1])))];''')
        if len(totais) != 1 or totais[0] != len(snapshot) or not snapshot:
            raise FalhaEtapa('Não foi comprovada leitura de todas as peças pelo total do portal; nenhuma seleção.')
        relatorio.leitura_completa = True
        produtos = _produtos_do_xml(nota, relatorio)
        if produtos is None:
            raise FalhaEtapa('XML não validado; seleção não permitida.')
        try:
            codigos, ambiguos_pdf = extrair_pdf(nota, produtos)
        except FalhaEtapa:
            raise
        except Exception:
            raise FalhaEtapa('Não foi possível ler os produtos do PDF com segurança; nenhuma seleção.') from None
        relatorio.documentos['PDF'] = True
        relatorio.total_nf = len(produtos)
        duplicados = {c for c, n in Counter(c for c, _, _ in snapshot).items() if n > 1}
        habilitada = os.getenv('CILIA_MARCAR_CONFERIDAS', 'true').strip().lower() != 'false'
        for indice, (codigo, descricao, fixa) in enumerate(snapshot):
            if codigo in duplicados or codigo in ambiguos_pdf:
                print(f'[COMPARAÇÃO] {codigo}: AMBÍGUO — não marcado.')
                continue
            if codigo not in codigos:
                print(f'[COMPARAÇÃO] {codigo}: não localizado de forma única nos produtos do PDF — não marcado.')
                continue
            print(f'[COMPARAÇÃO] {codigo}: código igual no PDF e no Cilia.')
            if not habilitada:
                print('  Seleção desativada por CILIA_MARCAR_CONFERIDAS=false.')
                continue
            _, tabela = tabela_atual()
            atuais = tabela.locator('xpath=./tbody/tr')
            if atuais.count() != len(snapshot):
                raise FalhaEtapa('Quantidade de linhas mudou; seleção interrompida sem repetir.')
            for pos, (esperado, desc, elemento) in enumerate(snapshot):
                atual = atuais.nth(pos)
                if not atual.evaluate('(r,e)=>r===e', elemento) or texto(atual, CODIGO) != esperado or texto(atual, DESCRICAO) != desc:
                    raise FalhaEtapa('Tabela reordenada ou alterada; seleção interrompida sem repetir.')
            linha = atuais.nth(indice)
            caixa = linha.locator('xpath=./td[1]').locator('input[type=checkbox]')
            marca = linha.locator(MARCADOR)
            if caixa.count() != 1 or marca.count() != 1:
                raise FalhaEtapa('Checkbox e marcador não identificados de forma única nesta linha.')
            controle, alvo = caixa.element_handle(), marca.element_handle()
            if not alvo.evaluate('''(s,c)=>{const l=s.closest('label');return !!l &&
                (l.contains(c)||(l.htmlFor && l.htmlFor===c.id));}''', controle):
                raise FalhaEtapa('Marcador não está associado ao checkbox da peça.')
            if controle.is_checked():
                print(f'  {codigo}: já marcado; preservado.')
                continue
            alvo.click()  # Exatamente o span fornecido; nunca o botão de entrega.
            tabela_atual()
            if not controle.evaluate('e=>e.isConnected') or not controle.is_checked():
                raise FalhaEtapa('Marcação não confirmada; nenhum segundo clique será feito.')
            relatorio.selecionadas.append(codigo)
            print(f'  {codigo}: checkbox marcado; entrega não acionada.')
        for codigo in sorted(codigos - {c for c, _, _ in snapshot}):
            print(f'[COMPARAÇÃO] {codigo}: encontrado no PDF, ausente nesta tabela do Cilia.')
    except (FalhaEtapa, Error, ValueError, OSError) as erro:
        motivo = str(erro) if isinstance(erro, FalhaEtapa) else 'Falha de leitura/seleção; nenhuma repetição automática.'
        relatorio.pendencias.append(motivo)
        print('[PENDÊNCIA] ' + motivo)
    print(f'Peças lidas no Cilia: {relatorio.total_cilia}; marcadas nesta execução: {len(relatorio.selecionadas)}.')
    print('PROCESSO PARADO APÓS A COMPARAÇÃO/SELEÇÃO. Nenhuma entrega ou finalização executada.')
    return relatorio
