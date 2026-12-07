"""Conexão CDP autorizada ao Chrome pessoal, sem copiar ou abrir seus dados de sessão."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error
from abrir_chrome_pessoal import abrir_no_perfil


def descobrir_conexao():
    pasta = os.getenv('CILIA_CHROME_DATA_DIR')
    if pasta:
        raiz = Path(pasta)
    elif os.getenv('LOCALAPPDATA'):
        raiz = Path(os.environ['LOCALAPPDATA']) / 'Google' / 'Chrome' / 'User Data'
    else:
        raise RuntimeError('Diretório do Chrome não localizado.')
    try:
        linhas = (raiz / 'DevToolsActivePort').read_text(encoding='utf-8').splitlines()
        porta = int(linhas[0])
        caminho = linhas[1].strip()
        if not 0 < porta < 65536 or not re.fullmatch(r'/devtools/browser/[A-Za-z0-9-]+', caminho):
            raise ValueError('Formato inesperado')
    except (OSError, ValueError, IndexError):
        raise RuntimeError('No Chrome pessoal, abra chrome://inspect/#remote-debugging e habilite a depuração remota. Depois execute o robô novamente.') from None
    return f'ws://127.0.0.1:{porta}{caminho}'


def preparar_conexao():
    try:
        endereco = descobrir_conexao()
    except RuntimeError:
        # Somente abre a configuração; a autorização continua sendo feita pelo usuário.
        abrir_no_perfil('chrome://inspect/#remote-debugging')
        raise
    return endereco


def conectar_chrome_pessoal(p, *, endereco=None):
    endereco = endereco or preparar_conexao()
    print('[BROWSER] Conectando ao Chrome pessoal. Autorize na janela do Chrome se solicitado.', flush=True)
    try:
        browser = p.chromium.connect_over_cdp(endereco, timeout=60000)
    except Error:
        raise RuntimeError('Chrome não autorizou ou não disponibilizou a conexão. Confira chrome://inspect/#remote-debugging e a solicitação de acesso do navegador.') from None
    if not browser.contexts:
        raise RuntimeError('Chrome conectado sem contexto disponível.')
    paginas = [pagina for contexto in browser.contexts for pagina in contexto.pages
               if urlsplit(pagina.url).scheme == 'https' and urlsplit(pagina.url).netloc == 'sistema.cilia.com.br']
    if len(paginas) > 1:
        raise RuntimeError('Há várias abas do Cilia abertas. Deixe somente a aba desejada e execute novamente.')
    if paginas:
        page = paginas[0]
        context = page.context
    else:
        context = browser.contexts[0]
        page = context.new_page()
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(30000)
    page.bring_to_front()
    page._chrome_pessoal = True
    return context, page
