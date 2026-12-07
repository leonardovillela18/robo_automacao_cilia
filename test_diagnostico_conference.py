"""Diagnóstico com dados fictícios e sem rede."""
import unittest
from unittest.mock import MagicMock, patch

import robo_cilia
from conference_api import ConsultaRecusada
from diagnostico_conference import diagnosticar
from notas_conference import MapeamentoFretes
from test_contrato_conference import FILTROS


class DiagnosticoTest(unittest.TestCase):
    def executar(self, linhas, *, erro=None, empresas=None):
        api = MagicMock()
        api.consultar_empresas.return_value = empresas if empresas is not None else [
            {'codigo': '8', 'descricao': 'Empresa fictícia', 'cnpj': '00000000000000'},
            {'codigo': '9', 'descricao': 'Outra empresa', 'cnpj': '00000000000001'}]
        api.consultar_fretes.return_value = linhas
        api.consultar_fretes.side_effect = erro
        mensagens = []
        codigo = diagnosticar(api, 'Empresa fictícia', '000123', 'ABC-1234', FILTROS,
                              MapeamentoFretes({'numero': '/nota', 'placa': '/placa'}),
                              saida=mensagens.append)
        return codigo, '\n'.join(mensagens), api

    def test_nf_ausente_antes_do_filtro_de_placa(self):
        codigo, texto, api = self.executar([{'nota': '999', 'observacao': 'SEGREDO'}])
        self.assertEqual(codigo, 1)
        self.assertIn('NF ausente no retorno filtrado', texto)
        self.assertNotIn('SEGREDO', texto)
        api.consultar_fretes.assert_called_once_with('8', **FILTROS)
        self.assertEqual([c[0] for c in api.method_calls], ['consultar_empresas', 'consultar_fretes'])

    def test_nf_presente_placa_divergente(self):
        codigo, texto, _ = self.executar([{'nota': '123', 'placa': 'DEF5678', 'empresa': '8'}])
        self.assertEqual(codigo, 1)
        self.assertIn('placa retornada diverge', texto)
        self.assertNotIn('DEF5678', texto)

    def test_sucesso_sem_enriquecimento(self):
        codigo, texto, _ = self.executar([{'nota': '123', 'placa': 'ABC1234', 'empresa': '8'}])
        self.assertEqual(codigo, 0)
        self.assertIn('NF e placa localizadas', texto)

    def test_placa_ausente(self):
        codigo, texto, _ = self.executar([{'nota': '123', 'empresa': '8'}])
        self.assertEqual(codigo, 1)
        self.assertIn('identificação incompleta', texto)

    def test_duplicidade(self):
        linha = {'nota': '123', 'placa': 'ABC1234', 'empresa': '8'}
        codigo, texto, _ = self.executar([linha, linha])
        self.assertEqual(codigo, 1)
        self.assertIn('associação ambígua', texto)

    def test_recusa_sem_expor_mensagem_bruta(self):
        codigo, texto, _ = self.executar([], erro=ConsultaRecusada('TOKEN-NAO-EXIBIR'))
        self.assertEqual(codigo, 1)
        self.assertIn('consultar_fretes: ConsultaRecusada', texto)
        self.assertNotIn('TOKEN-NAO-EXIBIR', texto)

    def test_empresa_inexistente_nao_lista_fretes(self):
        codigo, _, api = self.executar([], empresas=[])
        self.assertEqual(codigo, 1)
        api.consultar_fretes.assert_not_called()

    def test_flag_desvia_antes_de_browser_e_fluxo_normal(self):
        with patch('sys.argv', ['robo_cilia.py', '--diagnostico-api', '--empresa', 'Empresa fictícia']), \
             patch('diagnostico_conference.executar_terminal', return_value=0) as diagnostico, \
             patch('robo_cilia.selecionar_modo') as navegador:
            self.assertEqual(robo_cilia.main(), 0)
        diagnostico.assert_called_once()
        navegador.assert_not_called()
