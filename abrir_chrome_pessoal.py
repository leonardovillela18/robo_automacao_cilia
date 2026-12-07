"""Abre o Cilia no Chrome pessoal; não conecta Playwright nem executa o RPA."""
import os
import subprocess
from pathlib import Path

URL = 'https://sistema.cilia.com.br/'
# Identificado em Local State: "O seu Chrome" / "Leonardo Villela".
PERFIL_PESSOAL = 'Default'


def localizar_chrome():
    for variavel in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        raiz = os.getenv(variavel)
        if raiz:
            caminho = Path(raiz) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
            if caminho.is_file():
                return caminho
    raise RuntimeError('Google Chrome não encontrado nos diretórios de instalação padrão.')


def abrir_no_perfil(url=URL):
    return subprocess.Popen([str(localizar_chrome()), f'--profile-directory={PERFIL_PESSOAL}', url])


def main():
    try:
        # Abre diretamente o perfil escolhido, sem copiar seus cookies ou dados.
        abrir_no_perfil()
    except (OSError, RuntimeError):
        print('[BROWSER] Não foi possível abrir o Chrome pessoal.')
        return 1
    print('[BROWSER] Abertura do Cilia solicitada ao Chrome pessoal.')
    print('[FLOW] Esta janela não está conectada ao RPA. A continuação nela é manual.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
