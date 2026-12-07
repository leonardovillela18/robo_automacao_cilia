import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from chrome_pessoal import descobrir_conexao, conectar_chrome_pessoal
from robo_cilia import main, garantir_sessao, manter_tela_aberta
from abrir_chrome_pessoal import abrir_no_perfil
from notas_conference import DadosNotaFiscal
from conferencia_cilia import APTA


class ChromePessoalTest(unittest.TestCase):
    def setUp(self):
        consulta = patch('robo_cilia.consultar_nota_terminal', return_value=DadosNotaFiscal('123', placa='ABC1D23'))
        empresa = patch('robo_cilia.preparar_empresa_nota')
        consulta.start()
        empresa.start()
        self.addCleanup(consulta.stop)
        self.addCleanup(empresa.stop)
        conferencia = patch('robo_cilia.conferir_pedido', return_value=MagicMock(status=APTA))
        conferencia.start()
        self.addCleanup(conferencia.stop)

    def test_ultima_tela_so_aguarda_usuario_fechar(self):
        page = MagicMock()
        page.is_closed.side_effect = [False, False, True]
        manter_tela_aberta(page)
        page.wait_for_event.assert_called_once_with('close', timeout=1000)
        page.close.assert_not_called()
        page.goto.assert_not_called()

    def test_tela_ja_fechada_nao_aguarda(self):
        page = MagicMock()
        page.is_closed.return_value = True
        manter_tela_aberta(page)
        page.wait_for_event.assert_not_called()

    def test_sem_conexao_nao_inicia_playwright(self):
        with tempfile.TemporaryDirectory() as pasta, patch('sys.argv', ['robo_cilia.py', '--pessoal']), patch('robo_cilia.preparar_conexao', side_effect=RuntimeError('Habilite a conexão no Chrome')), patch('robo_cilia.processar_frete'), patch('robo_cilia.sync_playwright') as iniciar, patch('metricas.ARQUIVO_METRICAS', Path(pasta)/'execucoes.jsonl'):
            self.assertEqual(main(), 1)
            iniciar.assert_not_called()
            self.assertTrue((Path(pasta)/'execucoes.jsonl').exists())

    def test_abertura_seleciona_perfil_leonardo(self):
        with patch('abrir_chrome_pessoal.localizar_chrome', return_value=Path('chrome.exe')), patch('abrir_chrome_pessoal.subprocess.Popen') as iniciar:
            abrir_no_perfil()
        self.assertEqual(iniciar.call_args.args[0], ['chrome.exe', '--profile-directory=Default', 'https://sistema.cilia.com.br/'])

    def test_descoberta_local(self):
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {'CILIA_CHROME_DATA_DIR':pasta}):
            Path(pasta, 'DevToolsActivePort').write_text('9222\n/devtools/browser/abc-123\n', encoding='utf-8')
            self.assertEqual(descobrir_conexao(), 'ws://127.0.0.1:9222/devtools/browser/abc-123')

    def test_conexao_ausente_tem_instrucao_controlada(self):
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {'CILIA_CHROME_DATA_DIR':pasta}):
            with self.assertRaisesRegex(RuntimeError, 'chrome://inspect'):
                descobrir_conexao()

    def test_conexao_invalida_nao_aceita_endpoint_externo(self):
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {'CILIA_CHROME_DATA_DIR':pasta}):
            Path(pasta, 'DevToolsActivePort').write_text('9222\n//example.com/token\n', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                descobrir_conexao()

    def test_reutiliza_somente_aba_cilia(self):
        p = MagicMock()
        context, page, outra = MagicMock(), MagicMock(), MagicMock()
        page.url = 'https://sistema.cilia.com.br/base#/orders'
        outra.url = 'https://example.com/'
        page.context = context
        context.pages = [outra, page]
        p.chromium.connect_over_cdp.return_value.contexts = [context]
        with patch('chrome_pessoal.descobrir_conexao', return_value='ws://127.0.0.1:9222/devtools/browser/abc'):
            self.assertEqual(conectar_chrome_pessoal(p), (context,page))
        context.new_page.assert_not_called()
        outra.goto.assert_not_called()
        page.bring_to_front.assert_called_once()

    def test_sessao_existente_nao_navega_nem_reloga(self):
        page = MagicMock()
        page.url = 'https://sistema.cilia.com.br/base#/orders'
        page._chrome_pessoal = True
        with patch('robo_cilia.esperar_estado', return_value='autenticada'), patch('robo_cilia.obter_credenciais') as credenciais:
            self.assertEqual(garantir_sessao(page), 'autenticada')
        page.goto.assert_not_called()
        credenciais.assert_not_called()

    def test_finalizacao_nao_fecha_chrome_pessoal(self):
        context, page = MagicMock(), MagicMock()
        with tempfile.TemporaryDirectory() as pasta, patch('sys.argv', ['robo_cilia.py', '--pessoal']), patch('robo_cilia.preparar_conexao', return_value='ws://127.0.0.1:9222/devtools/browser/abc'), patch('robo_cilia.pesquisar_placa'), patch('robo_cilia.acessar_conference', return_value='sucesso'), patch('robo_cilia.manter_tela_aberta'), patch('robo_cilia.processar_frete'), patch('robo_cilia.sync_playwright'), patch('robo_cilia.conectar_chrome_pessoal', return_value=(context,page)), patch('robo_cilia.garantir_sessao', return_value='autenticada'), patch('robo_cilia.aguardar_empresas', return_value=[]), patch('metricas.ARQUIVO_METRICAS', Path(pasta)/'execucoes.jsonl'):
            self.assertEqual(main(), 0)
        context.close.assert_not_called()
        context.browser.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
