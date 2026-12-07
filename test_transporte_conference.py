"""Requisição HTTP real serializada em socket falso; nenhuma chamada externa."""
import json
import unittest
from http.client import HTTPSConnection
from unittest.mock import MagicMock, patch
from urllib.request import Request

from conference_api import ConferenceAPI, RespostaInvalida, ConsultaRecusada, _ConexaoConference, _HTTPSConference
from notas_conference import cadastro


class TransporteConferenceTest(unittest.TestCase):
    def test_diagnostico_mostra_mensagem_sem_tokens_documentos_ou_controles(self):
        with patch.dict('os.environ', {'CONFERENCE_DIAGNOSTICO_ERROS': '1',
                                     'CONFERENCE_NBS_TOKEN': 'segredo-ficticio'}):
            bruto = {'codigo': 2, 'mensagem': 'Erro fictício; token=segredo-ficticio\nCPF: 123.456.789-01',
                     'dados': 'documento-que-nao-pode-aparecer'}
            with self.assertRaises(RespostaInvalida) as ctx:
                ConferenceAPI._validar(json.dumps(bruto).encode())
        texto = str(ctx.exception)
        self.assertIn('Erro fictício', texto)
        for segredo in ('segredo-ficticio', '123.456.789-01', 'documento-que-nao-pode-aparecer', '\n'):
            self.assertNotIn(segredo, texto)

    def test_diagnostico_vazio_estruturado_e_codigo_zero(self):
        with patch.dict('os.environ', {'CONFERENCE_DIAGNOSTICO_ERROS': '1', 'CONFERENCE_API_TOKEN': 'token-exclusivo-do-teste'}):
            for mensagem, esperado in (('', 'campo vazio ou ausente'), ({'campo': 'segredo'}, 'não textual'),
                                      ('<xml>documento</xml>', 'conteúdo estruturado')):
                with self.subTest(mensagem=mensagem), self.assertRaises(RespostaInvalida) as ctx:
                    ConferenceAPI._validar(json.dumps({'codigo': 2, 'mensagem': mensagem, 'dados': 'sigiloso'}).encode())
                self.assertIn(esperado, str(ctx.exception))
            transporte = MagicMock(return_value=(200, b'{"codigo":0,"mensagem":"Erro ficticio"}'))
            with self.assertRaises(ConsultaRecusada) as ctx:
                ConferenceAPI(transporte=transporte).consultar_empresas()
            self.assertIn('Erro ficticio', str(ctx.exception))

    def requisicao(self, classe):
        conexao = classe('example.invalid')
        socket = MagicMock()
        conexao.sock = socket
        conexao.request('POST', '/integra/ws.php', body=b'',
                        headers={'Acao': 'consultar_empresas', 'Token': 'token-ficticio'})
        return b''.join(c.args[0] for c in socket.sendall.call_args_list)

    def test_serializacao_preserva_headers_do_exemplo_funcional(self):
        padrao = self.requisicao(HTTPSConnection)
        corrigida = self.requisicao(_ConexaoConference)
        self.assertIn(b'Acao: consultar_empresas\r\n', padrao)
        self.assertIn(b'Token: token-ficticio\r\n', padrao)
        self.assertIn(b'acao: consultar_empresas\r\n', corrigida)
        self.assertIn(b'token: token-ficticio\r\n', corrigida)
        self.assertNotIn(b'\r\nAcao:', corrigida)
        self.assertNotIn(b'\r\nToken:', corrigida)

    def test_handler_usa_conexao_corrigida_e_contexto_tls(self):
        handler = _HTTPSConference()
        requisicao = Request('https://example.invalid/integra/ws.php', data=b'')
        with patch.object(handler, 'do_open', return_value='resposta') as abrir:
            self.assertEqual(handler.https_open(requisicao), 'resposta')
        abrir.assert_called_once_with(_ConexaoConference, requisicao, context=handler._context)

    def test_dados_com_lista_ou_json_string_nao_confunde_codigo_da_empresa(self):
        empresas = [{'codigo': '103', 'descricao': 'Empresa fictícia', 'cnpj': '00000000000001'}]
        for dados in (empresas, json.dumps(empresas)):
            with self.subTest(tipo=type(dados).__name__):
                retorno = ConferenceAPI._validar(json.dumps({'codigo': 1, 'mensagem': '', 'dados': dados}).encode())
                resultado = cadastro(retorno, empresas=True)
                self.assertEqual(resultado['103']['descricao'], 'Empresa fictícia')


if __name__ == '__main__':
    unittest.main()
