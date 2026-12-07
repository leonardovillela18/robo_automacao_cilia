import contextlib
import io
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import robo_cilia
from metricas import MetricasExecucao
from credenciais_cilia import obter
from notas_conference import DadosNotaFiscal


class ModosNavegadorTest(unittest.TestCase):
    def setUp(self):
        consulta = patch('robo_cilia.consultar_nota_terminal', return_value=DadosNotaFiscal('123', placa='ABC1D23'))
        empresa = patch('robo_cilia.preparar_empresa_nota')
        consulta.start()
        empresa.start()
        self.addCleanup(consulta.stop)
        self.addCleanup(empresa.stop)

    def test_selecao(self):
        self.assertEqual(robo_cilia.selecionar_modo([]), 'camoufox')
        self.assertEqual(robo_cilia.selecionar_modo(['--chrome']), 'padrao')
        self.assertEqual(robo_cilia.selecionar_modo(['--pessoal']), 'chrome_pessoal')
        self.assertEqual(robo_cilia.selecionar_modo(['--camoufox']), 'camoufox')
        with self.assertRaisesRegex(ValueError, 'não podem'):
            robo_cilia.selecionar_modo(['--pessoal', '--camoufox'])

    def test_camoufox_persistente_fecha_apos_fluxo(self):
        contexto, pagina = MagicMock(), MagicMock()
        contexto.pages = []
        contexto.new_page.return_value = pagina
        gerenciador = MagicMock()
        gerenciador.__enter__.return_value = contexto
        perfil = Path(__file__).resolve().parent / 'camoufox_profile'
        with patch('pathlib.Path.mkdir'), patch('camoufox.sync_api.Camoufox', return_value=gerenciador) as iniciar:
                with contextlib.ExitStack() as pilha:
                    obtido, page = robo_cilia.iniciar_camoufox(pilha, profile_dir=perfil)
                    self.assertIs(obtido, contexto)
                    self.assertIs(page, pagina)
                    gerenciador.__exit__.assert_not_called()
                gerenciador.__exit__.assert_called_once()
        self.assertEqual(iniciar.call_args.kwargs, {
                'headless': False, 'persistent_context': True,
                'user_data_dir': str(perfil.resolve()),
                'locale': 'pt-BR', 'exclude_addons': iniciar.call_args.kwargs['exclude_addons'],
            })
        self.assertNotIn('chrome_profile', iniciar.call_args.kwargs['user_data_dir'])

    def test_credenciais_protegidas_e_login_automatico(self):
        with patch('credenciais_cilia.obter', return_value=('12345678901', 'segredo')), \
             patch('builtins.input', side_effect=AssertionError('não deve perguntar')), \
             patch('getpass.getpass', side_effect=AssertionError('não deve perguntar')):
            self.assertEqual(robo_cilia.obter_credenciais(), ('12345678901', 'segredo'))

    def test_modos_e_metricas_sem_navegador_real(self):
        for argumentos, modo in [([], 'camoufox'), (['--chrome'], 'padrao'), (['--pessoal'], 'chrome_pessoal'),
                                 (['--camoufox'], 'camoufox'), (['--anonimo'], 'padrao')]:
            with self.subTest(modo=modo):
                contexto, pagina = MagicMock(), MagicMock()
                contexto.browser = None
                with patch('sys.argv', ['robo_cilia.py', *argumentos]), \
                     patch('robo_cilia.sync_playwright'), \
                     patch('robo_cilia.preparar_conexao', return_value='ws://127.0.0.1:9222/devtools/browser/test'), \
                     patch('robo_cilia.iniciar_navegador', return_value=(contexto, pagina)) as padrao, \
                     patch('robo_cilia.iniciar_camoufox', return_value=(contexto, pagina)) as camoufox, \
                     patch('robo_cilia.conectar_chrome_pessoal', return_value=(contexto, pagina)) as pessoal, \
                     patch('robo_cilia.garantir_sessao', return_value='autenticada'), \
                     patch('robo_cilia.aguardar_empresas', return_value=[]), \
                     patch('robo_cilia.executar_fluxo_completo', return_value=('sucesso', pagina)), \
                     patch('robo_cilia.manter_tela_aberta'), \
                     patch('builtins.input', return_value=''), \
                     patch('metricas.MetricasExecucao.salvar', return_value=Path('registro.jsonl')), \
                     patch('robo_cilia.MetricasExecucao', wraps=MetricasExecucao) as criar_metricas, \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(robo_cilia.main(), 0)
                self.assertEqual(padrao.call_count, int(modo in ('padrao', 'anonimo')))
                self.assertEqual(camoufox.call_count, int(modo == 'camoufox'))
                self.assertEqual(pessoal.call_count, int(modo == 'chrome_pessoal'))
                criar_metricas.assert_called_once_with(modo_navegador=modo, anonimo='--anonimo' in argumentos)

    def test_modos_incompativeis_rejeitados_antes_de_abrir(self):
        with patch('sys.argv', ['robo_cilia.py', '--pessoal', '--camoufox']), \
             patch('robo_cilia.sync_playwright') as playwright, \
             patch('robo_cilia.iniciar_camoufox') as camoufox, \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 2)
        self.assertIn('não podem', saida.getvalue())
        playwright.assert_not_called()
        camoufox.assert_not_called()

    def test_captcha_manual_continua_no_fluxo(self):
        pagina = MagicMock()
        with patch('robo_cilia.esperar_estado', return_value='autenticada') as esperar:
            self.assertEqual(robo_cilia.tratar_captcha(pagina), 'autenticada')
        esperar.assert_called_once()
        pagina.click.assert_not_called()


if __name__ == '__main__':
    unittest.main()
