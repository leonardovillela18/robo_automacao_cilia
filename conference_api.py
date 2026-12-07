"""Cliente da API Conference.

Não lê o Word nem as credenciais de login. Nunca inclui respostas ou tokens
nas mensagens de erro. Transporte injetável para testes sem rede.
"""
import json
import os
import re
import socket
import time
from contextlib import nullcontext
from http.client import HTTPSConnection
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from uuid import uuid4
from progresso import acompanhar_etapa

ENDPOINT = 'https://conference.atri.com.br/integra/ws.php'
MAX_RESPOSTA = 32 * 1024 * 1024
ACOES = {
    'consultar_empresas': set(),
    'consultar_seguradoras': set(),
    'consultar_fretes': {'empresa', 'segmento', 'data_inicial', 'data_final',
                        'data_inicial_minuta', 'data_final_minuta', 'seguradora',
                        'situacao', 'checadas', 'baixadas', 'com_transportadora'},
    'consultar_comprovante_entrega': {'empresa', 'nota', 'serie'},
    'consultar_xml_nota': {'cpf_cnpj', 'nota', 'serie', 'tipo_nf', 'empresa'},
    'consultar_pdf_nota': {'cpf_cnpj', 'nota', 'serie', 'tipo_nf', 'empresa'},
}


class ErroConference(RuntimeError):
    codigo = 'erro_api'


class ErroConfiguracao(ErroConference):
    codigo = 'configuracao_api'


class ErroAutenticacao(ErroConference):
    codigo = 'autenticacao_api'


class ErroHTTP(ErroConference):
    codigo = 'http_api'

    def __init__(self, status):
        self.status = status
        super().__init__(f'Conference retornou HTTP {status}.')


class ErroTimeout(ErroConference):
    codigo = 'timeout'


class ErroRede(ErroConference):
    codigo = 'erro_rede'


class RespostaInvalida(ErroConference):
    codigo = 'resposta_api_invalida'


class ConsultaRecusada(ErroConference):
    codigo = 'consulta_api_recusada'


class SemResultados(ErroConference):
    codigo = 'nf_nao_encontrada'


def _mensagem_diagnostico(resposta):
    """Expõe somente mensagem em diagnóstico explícito, nunca dados/documentos."""
    if os.getenv('CONFERENCE_DIAGNOSTICO_ERROS', '').strip() != '1':
        return ''
    valor = resposta.get('mensagem')
    if valor is None or valor == '':
        return ' Mensagem da API: campo vazio ou ausente.'
    if not isinstance(valor, str):
        return ' Mensagem da API: formato não textual; conteúdo omitido.'
    for nome in ('CONFERENCE_API_TOKEN', 'CONFERENCE_NBS_TOKEN', 'CILIA_SENHA', 'CILIA_LOGIN'):
        segredo = os.getenv(nome)
        if segredo:
            valor = valor.replace(segredo, '[OMITIDO]')
    if len(valor) > 1024 or '<' in valor or valor.lstrip().startswith(('{', '[', '%PDF', 'data:')):
        return ' Mensagem da API: conteúdo estruturado ou excessivo omitido.'
    valor = re.sub(r'(?i)(token|senha|password|authorization)\s*[:=]\s*[^\s;,]+', r'\1=[OMITIDO]', valor)
    valor = re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+', '[OMITIDO]', valor)
    valor = re.sub(r'\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b|\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b', '[DOCUMENTO OMITIDO]', valor)
    valor = re.sub(r'[A-Za-z0-9_+/=.-]{40,}', '[CONTEÚDO OMITIDO]', valor)
    valor = ''.join(c if c.isprintable() else ' ' for c in valor)
    return ' Mensagem da API (dados sensíveis ocultados): ' + valor[:512]


class _SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Evita transmitir o header token a outro destino.


class _ConexaoConference(HTTPSConnection):
    """Preserva no envio os nomes dos headers do contrato/cURL funcional."""

    def putheader(self, header, *values):
        if header.lower() in {'acao', 'token'}:
            header = header.lower()
        return super().putheader(header, *values)


class _HTTPSConference(HTTPSHandler):
    def https_open(self, req):
        # Mantém validação TLS, proxy e tratamento HTTP do urllib.
        return self.do_open(_ConexaoConference, req, context=self._context)


def _transporte(acao, token, campos, timeout):
    headers = {'acao': acao, 'token': token, 'Accept': 'application/json'}
    body = b''
    if acao == 'checar_nota_fiscal':
        body = urlencode(campos).encode('ascii')
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    elif campos:
        boundary = 'conference_' + uuid4().hex
        partes = []
        for nome, valor in campos.items():
            partes.append((f'--{boundary}\r\nContent-Disposition: form-data; '
                           f'name="{nome}"\r\n\r\n{valor}\r\n').encode('utf-8'))
        body = b''.join(partes) + f'--{boundary}--\r\n'.encode('ascii')
        headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
    req = Request(ENDPOINT, data=body, headers=headers, method='POST')
    try:
        with build_opener(_SemRedirecionamento(), _HTTPSConference()).open(req, timeout=timeout) as resposta:
            conteudo = resposta.read(MAX_RESPOSTA + 1)
            if len(conteudo) > MAX_RESPOSTA:
                raise RespostaInvalida('Resposta da API excede o limite de tamanho.')
            return resposta.status, conteudo
    except HTTPError as erro:
        status = erro.code
        erro.close()
        return status, b''


class ConferenceAPI:
    def __init__(self, *, transporte=None, timeout=30, tentativas=2, esperar=time.sleep):
        if timeout <= 0 or not 1 <= tentativas <= 3:
            raise ErroConfiguracao('Timeout e limite de tentativas inválidos.')
        self._transporte = transporte or _transporte
        self.timeout = timeout
        self.tentativas = tentativas
        self._esperar = esperar

    def verificar_nota(self, codigo):
        """Envia uma única checagem para o código interno do Conference."""
        if not re.fullmatch(r'[0-9]+', codigo) or not int(codigo):
            raise ErroConfiguracao('Código interno da nota no Conference inválido.')
        token = os.getenv('CONFERENCE_API_TOKEN', '')
        if not token or any(c.isspace() or ord(c) < 32 for c in token):
            raise ErroConfiguracao('Configure CONFERENCE_API_TOKEN para checar a nota.')
        try:
            status, conteudo = self._transporte('checar_nota_fiscal', token, {'codigo': codigo}, self.timeout)
        except (OSError, URLError):
            raise ErroRede('Sem confirmação da checagem. Confira a nota no Conference antes de reenviar.') from None
        if status != 200:
            raise ErroHTTP(status)
        self._validar(conteudo, exigir_dados=False)

    def consultar(self, acao, **campos):
        if acao not in ACOES or set(campos) - ACOES[acao]:
            raise ErroConfiguracao('Operação ou parâmetro não documentado.')
        obrigatorios = ACOES[acao] if acao not in {'consultar_fretes'} else {'empresa'}
        if any(k not in campos or campos[k] is None or str(campos[k]).strip() == ''
               for k in obrigatorios):
            raise ErroConfiguracao('Faltam identificadores obrigatórios para a consulta.')
        datas_minuta = {'data_inicial_minuta', 'data_final_minuta'} if acao == 'consultar_fretes' else set()
        if any(type(v) not in (str, int) or (not str(v).strip() and not (k in datas_minuta and v == ''))
               for k, v in campos.items()):
            raise ErroConfiguracao('Valor de parâmetro inválido.')
        if 'tipo_nf' in campos and str(campos['tipo_nf']) not in {'1', '2'}:
            raise ErroConfiguracao('Tipo da nota deve ser 1 (peças) ou 2 (serviço).')
        if 'segmento' in campos and campos['segmento'] != 'S':
            raise ErroConfiguracao('Somente segmento=S foi confirmado para esta integração.')
        for k, permitidos in [('situacao', {'0', '1', '2'}), ('checadas', {'0', '1'}),
                              ('baixadas', {'0', '1'}), ('com_transportadora', {'0', '1'})]:
            if k in campos and str(campos[k]) not in permitidos:
                raise ErroConfiguracao('Valor fora da tabela documentada.')
        for chave in ('data_inicial', 'data_final', 'data_inicial_minuta', 'data_final_minuta'):
            if chave in campos:
                if chave in datas_minuta and campos[chave] == '':
                    continue
                try:
                    valor = str(campos[chave])
                    if datetime.strptime(valor, '%d/%m/%Y').strftime('%d/%m/%Y') != valor:
                        raise ValueError()
                except ValueError:
                    raise ErroConfiguracao('Data de consulta deve estar no formato DD/MM/AAAA.') from None
        variavel = ('CONFERENCE_NBS_TOKEN' if acao in {'consultar_xml_nota', 'consultar_pdf_nota'}
                    else 'CONFERENCE_API_TOKEN')
        token = os.environ.get(variavel, '')
        if not token or any(c.isspace() or ord(c) < 32 for c in token):
            raise ErroConfiguracao(f'Configure {variavel} com o token correspondente do documento.')
        campos = {k: str(v) for k, v in campos.items()}
        for tentativa in range(self.tentativas):
            try:
                progresso = (acompanhar_etapa(
                    f'API {acao}; tentativa {tentativa + 1}/{self.tentativas}; timeout de rede {self.timeout}s')
                    if os.getenv('CONFERENCE_PROGRESSO_DETALHADO') == '1' else nullcontext())
                with progresso:
                    status, conteudo = self._transporte(acao, token, campos, self.timeout)
            except (TimeoutError, socket.timeout):
                falha = ErroTimeout('Tempo esgotado na consulta ao Conference.')
            except URLError as erro:
                falha = (ErroTimeout('Tempo esgotado na consulta ao Conference.')
                         if isinstance(erro.reason, (TimeoutError, socket.timeout))
                         else ErroRede('Falha de rede na consulta ao Conference.'))
            except OSError:
                falha = ErroRede('Falha de rede na consulta ao Conference.')
            else:
                if status in {401, 403}:
                    raise ErroAutenticacao('A API recusou a autenticação ou o acesso.')
                if status in {502, 503, 504}:
                    falha = ErroHTTP(status)
                elif status != 200:
                    if status == 204 and acao == 'consultar_comprovante_entrega':
                        return None
                    raise ErroHTTP(status)
                else:
                    try:
                        return self._validar(conteudo)
                    except ConsultaRecusada as erro:
                        if acao == 'consultar_comprovante_entrega' and erro.comprovante_ausente:
                            return None
                        # A ação é local e validada; não expõe mensagem, corpo ou token.
                        raise ConsultaRecusada(
                            f'Operação {acao}: a API retornou codigo=0. '
                            'A causa não pode ser determinada pelo código isoladamente; '
                            'não significa NF inexistente.' + getattr(erro, 'diagnostico', '')) from None
            if tentativa + 1 == self.tentativas:
                raise falha from None
            self._esperar(0.5 * (tentativa + 1))

    @staticmethod
    def _validar(conteudo, *, exigir_dados=True):
        try:
            resposta = json.loads(conteudo)
        except (ValueError, TypeError, UnicodeError):
            raise RespostaInvalida('A API não retornou JSON válido.') from None
        if not isinstance(resposta, dict) or type(resposta.get('codigo')) not in (str, int):
            raise RespostaInvalida('Resposta sem codigo válido.')
        codigo = resposta['codigo']
        diagnostico = _mensagem_diagnostico(resposta)
        if codigo in (0, '0'):
            # O documento não define códigos de autenticação/ausência no JSON.
            # Não transforma toda recusa em "NF inexistente".
            erro = ConsultaRecusada('A API retornou codigo=0; motivo não padronizado no documento.' + diagnostico)
            erro.diagnostico = diagnostico
            mensagem = resposta.get('mensagem')
            erro.comprovante_ausente = isinstance(mensagem, str) and bool(re.fullmatch(
                r'\s*(?:comprovante(?: de entrega)? n[ãa]o (?:encontrado|localizado|cadastrado)'
                r'|nenhum comprovante(?: de entrega)? (?:encontrado|localizado|cadastrado))'
                r'(?: para (?:esta|a) nota(?: fiscal)?)?[.!]?\s*', mensagem, re.I))
            raise erro
        if codigo not in (1, '1'):
            # Somente um código numérico curto pode aparecer nos logs.
            texto = str(codigo)
            seguro = texto if texto.isascii() and texto.isdigit() and len(texto) <= 6 else 'não reconhecido'
            raise RespostaInvalida(
                f'Código de retorno não documentado: {seguro}; '
                f'campo dados presente: {"SIM" if "dados" in resposta else "NÃO"}. '
                'O conteúdo da resposta foi omitido.' + diagnostico)
        if exigir_dados and 'dados' not in resposta:
            raise RespostaInvalida('A API retornou codigo=1, mas sem o campo dados documentado. Conteúdo omitido.' + diagnostico)
        return resposta.get('dados')

    def consultar_empresas(self):
        return self.consultar('consultar_empresas')

    def consultar_seguradoras(self):
        return self.consultar('consultar_seguradoras')

    def consultar_fretes(self, empresa, **filtros):
        return self.consultar('consultar_fretes', empresa=empresa, **filtros)

    def consultar_comprovante_entrega(self, empresa, nota, serie):
        return self.consultar('consultar_comprovante_entrega', empresa=empresa, nota=nota, serie=serie)

    def consultar_xml_nota(self, *, cpf_cnpj, nota, serie, tipo_nf, empresa):
        return self.consultar('consultar_xml_nota', cpf_cnpj=cpf_cnpj, nota=nota,
                              serie=serie, tipo_nf=tipo_nf, empresa=empresa)

    def consultar_pdf_nota(self, *, cpf_cnpj, nota, serie, tipo_nf, empresa):
        return self.consultar('consultar_pdf_nota', cpf_cnpj=cpf_cnpj, nota=nota,
                              serie=serie, tipo_nf=tipo_nf, empresa=empresa)
