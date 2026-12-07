import unittest
from unittest.mock import MagicMock

from interacoes import preencher
from robo_cilia import clicar


class InteracoesTest(unittest.TestCase):
    def test_preenche_tudo_de_uma_vez(self):
        for visivel in (True, False):
            page, campo = MagicMock(), MagicMock()
            page._interacoes_visiveis = visivel
            preencher(page, campo, ' 001234 ', clicar)
            campo.fill.assert_called_once_with(' 001234 ')
            campo.press_sequentially.assert_not_called()

    def test_pausa_antes_de_cada_clique(self):
        page, campo = MagicMock(), MagicMock()
        eventos = []
        page.wait_for_timeout.side_effect = lambda ms: eventos.append(ms)
        campo.click.side_effect = lambda: eventos.append('clique')
        clicar(page, campo)
        clicar(page, campo)
        self.assertEqual(eventos, [1000, 'clique', 1000, 'clique'])
