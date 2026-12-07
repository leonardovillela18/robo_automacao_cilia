"""Credenciais do Cilia protegidas localmente pelo DPAPI do Windows."""
import json
import os
from pathlib import Path

from credenciais_conference import transformar

ARQUIVO = Path(__file__).resolve().parent / '.secrets' / 'cilia.bin'


def salvar(login, senha, arquivo=ARQUIVO):
    dados = json.dumps({'login': login, 'senha': senha}).encode('utf-8')
    protegido = transformar(dados, True)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_bytes(protegido)


def obter(arquivo=ARQUIVO):
    login, senha = os.getenv('CILIA_LOGIN'), os.getenv('CILIA_SENHA')
    if login and senha:
        return login, senha
    try:
        dados = json.loads(transformar(arquivo.read_bytes(), False).decode('utf-8'))
        login, senha = login or dados['login'], senha or dados['senha']
        if not isinstance(login, str) or not isinstance(senha, str) or not login or not senha:
            raise ValueError()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    return login, senha
