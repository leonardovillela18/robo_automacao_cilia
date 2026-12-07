"""Busca entre empresas: dados fictícios, sem rede ou navegação."""
import unittest
from unittest.mock import MagicMock

from conference_api import RespostaInvalida, SemResultados
from notas_conference import MapeamentoFretes, NotasAmbiguas, localizar_nota


class DescobertaEmpresaTest(unittest.TestCase):
    def api(self, resultados):
        api = MagicMock()
        api.consultar_empresas.return_value = [
            {'codigo': c, 'descricao': 'Empresa ' + c, 'cnpj': '0000000000000' + c}
            for c in ('1', '2')]
        api.consultar_seguradoras.return_value = [{'codigo': '9', 'descricao': 'Seguradora fictícia'}]
        api.consultar_fretes.side_effect = lambda codigo, **kw: resultados.get(codigo, [])
        return api

    def frete(self, empresa, placa='ABC1234'):
        return {'nota': '123', 'empresa': empresa, 'placa': placa, 'codigo_seguradora': '9'}

    def buscar(self, api):
        mapa = MapeamentoFretes({'numero': '/nota', 'placa': '/placa',
                                 'codigo_seguradora': '/codigo_seguradora'})
        return localizar_nota(api, '000123', mapa, placa='ABC-1234')

    def test_descobre_segunda_empresa_e_ignora_outra_placa_e_nf(self):
        api = self.api({'1': [self.frete('1', 'DEF5678'), {'nota': '999'}],
                        '2': [self.frete('2')]})
        nota = self.buscar(api)
        self.assertEqual(nota.codigo_empresa_conference, '2')
        self.assertEqual(nota.empresa_conference, 'Empresa 2')
        self.assertEqual(nota.seguradora, 'Seguradora fictícia')
        self.assertEqual(api.consultar_fretes.call_count, 2)

    def test_nao_para_na_primeira_correspondencia(self):
        with self.assertRaises(NotasAmbiguas):
            self.buscar(self.api({'1': [self.frete('1')], '2': [self.frete('2')]}))

    def test_empresa_divergente_bloqueia(self):
        with self.assertRaises(RespostaInvalida):
            self.buscar(self.api({'2': [self.frete('1')]}))

    def test_ausencia_nao_inventa_empresa(self):
        with self.assertRaises(SemResultados):
            self.buscar(self.api({}))

    def test_resposta_incompleta_nao_libera_resultado_parcial(self):
        api = self.api({'1': [self.frete('1')]})
        api.consultar_fretes.side_effect = [[self.frete('1')], RespostaInvalida('erro')]
        with self.assertRaises(RespostaInvalida):
            self.buscar(api)
