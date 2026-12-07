"""Credenciais locais protegidas por DPAPI, vinculadas ao usuário Windows."""
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent / '.secrets' / 'conference.bin'


class Blob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]


def transformar(dados, proteger):
    if os.name != 'nt':
        raise RuntimeError('Credenciais locais do Conference requerem Windows.')
    buffer = ctypes.create_string_buffer(dados)
    entrada = Blob(len(dados), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    saida = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    funcao = crypt.CryptProtectData if proteger else crypt.CryptUnprotectData
    funcao.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    funcao.restype = wintypes.BOOL
    if not funcao(ctypes.byref(entrada), None, None, None, None, 1, ctypes.byref(saida)):
        raise RuntimeError('Não foi possível acessar a proteção local de credenciais do Conference.')
    try:
        return ctypes.string_at(saida.pbData, saida.cbData)
    finally:
        kernel.LocalFree(ctypes.cast(saida.pbData, ctypes.c_void_p))


def salvar(login, senha, arquivo=ARQUIVO):
    protegido = transformar(json.dumps({'login':login, 'senha':senha}).encode('utf-8'), True)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_bytes(protegido)


def obter():
    login, senha = os.getenv('CONFERENCE_LOGIN'), os.getenv('CONFERENCE_SENHA')
    if login and senha:
        return login, senha
    try:
        dados = json.loads(transformar(ARQUIVO.read_bytes(), False).decode('utf-8'))
        login, senha = login or dados['login'], senha or dados['senha']
        if not isinstance(login, str) or not isinstance(senha, str) or not login or not senha:
            raise ValueError()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        raise RuntimeError('Credenciais do Conference indisponíveis. Verifique a configuração local ou CONFERENCE_LOGIN/CONFERENCE_SENHA.') from None
    return login, senha
