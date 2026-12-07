"""Espera observável, sem repetir operações e sem imprimir exceções sensíveis."""
import contextlib
import io
import unittest
from threading import Event
from unittest.mock import patch

from conference_api import ConferenceAPI
from progresso import acompanhar_etapa


class ProgressoTest(unittest.TestCase):
    def test_mostra_espera_e_encerra_monitor(self):
        tick = Event()
        saida = []

        def imprimir(texto, **kwargs):
            saida.append(texto)
            if 'Aguardando:' in texto:
                tick.set()

        with patch('builtins.print', side_effect=imprimir):
            with acompanhar_etapa('operação local', intervalo=0.01):
                self.assertTrue(tick.wait(2))
        self.assertIn('Etapa encerrada:', saida[-1])

    def test_erro_preservado_sem_expor_conteudo(self):
        erro = RuntimeError('senha-que-nao-deve-aparecer')
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            with self.assertRaises(RuntimeError) as ctx:
                with acompanhar_etapa('operação local'):
                    raise erro
        self.assertIs(ctx.exception, erro)
        self.assertIn('Etapa encerrada:', saida.getvalue())
        self.assertNotIn('senha-que-nao-deve-aparecer', saida.getvalue())

    def test_consulta_lenta_mostra_operacao_sem_repetir_ou_expor_token(self):
        chamadas = []

        def enviar(acao, token, campos, timeout):
            chamadas.append(acao)
            return 200, b'{"codigo":1,"dados":[]}'

        with patch.dict('os.environ', {'CONFERENCE_API_TOKEN': 'token-sigiloso-teste',
                                      'CONFERENCE_PROGRESSO_DETALHADO': '1'}), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(ConferenceAPI(transporte=enviar).consultar_empresas(), [])
        self.assertEqual(chamadas, ['consultar_empresas'])
        self.assertIn('API consultar_empresas', saida.getvalue())
        self.assertIn('tentativa 1/2', saida.getvalue())
        self.assertNotIn('token-sigiloso-teste', saida.getvalue())

    def test_api_silenciosa_por_padrao(self):
        with patch.dict('os.environ', {'CONFERENCE_API_TOKEN': 'token-ficticio',
                                      'CONFERENCE_PROGRESSO_DETALHADO': ''}), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            api = ConferenceAPI(transporte=lambda *args: (200, b'{"codigo":1,"dados":[]}'))
            self.assertEqual(api.consultar_empresas(), [])
        self.assertEqual(saida.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
