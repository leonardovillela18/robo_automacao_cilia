"""Contrato corrigido: estrutura confirmada, valores exclusivamente fictícios."""
import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import robo_cilia
from conference_api import ConferenceAPI, ErroConfiguracao, RespostaInvalida
from documentos_conference import obter_documentos
from notas_conference import MapeamentoFretes, filtros_manuais_do_ambiente, localizar_nota
from test_conference_api import TOKENS, resposta, xml_nfe

FILTROS = {'data_inicial': '01/10/2026', 'data_final': '11/11/2026',
           'data_inicial_minuta': '', 'data_final_minuta': '', 'situacao': '1',
           'checadas': '0', 'baixadas': '1', 'segmento': 'S', 'seguradora': '0'}
EMPRESAS = [{'codigo': '99', 'descricao': 'ATRI MATRIZ', 'cnpj': '00000000000001'},
            {'codigo': '52', 'descricao': 'Audi RP', 'cnpj': '00000000000003'}]
FRETE = {'empresa': '99', 'empresa_erp': '35', 'nota': '123', 'serie': '1',
         'cliente': '00000000000002', 'codigo_seguradora': '19', 'placa': 'ABC1D23',
         'sinistro': 'SINISTRO-FICTICIO', 'codigo_sinistros': 'ID-INTERNO', 'codigo': 'ID-FRETE'}


class ContratoTest(unittest.TestCase):
    def setUp(self):
        modo = patch('sys.argv', ['robo_cilia.py', '--via-fretes'])
        modo.start()
        self.addCleanup(modo.stop)
        ambiente = TOKENS | {'MODO_SELECAO_NF': 'manual', 'CONFERENCE_EMPRESA_NOME': 'Atri Matriz',
                            'CONFERENCE_MAPEAMENTO_FRETES': '',
                            'CONFERENCE_FILTROS_MANUAIS': json.dumps(FILTROS)}
        patcher = patch.dict(os.environ, ambiente)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mapa = MapeamentoFretes.do_ambiente()

    def api(self, *, empresas=None, frete=None):
        def enviar(acao, token, campos, timeout):
            if acao == 'consultar_empresas':
                return resposta(EMPRESAS if empresas is None else empresas)
            if acao == 'consultar_seguradoras':
                return resposta([{'codigo': '19', 'descricao': 'Seguradora fictícia'}])
            if acao == 'consultar_fretes':
                if campos['empresa'] == '52':
                    return resposta([])
                self.assertEqual(campos['empresa'], '99')
                return resposta([FRETE if frete is None else frete,
                                 {'nota': '999', 'observacao': 'outra NF não deve ser convertida'}])
            if acao in {'consultar_xml_nota', 'consultar_pdf_nota'}:
                self.assertEqual(campos, {'empresa': '35', 'cpf_cnpj': '00000000000002',
                                         'nota': '000123', 'serie': '1', 'tipo_nf': '1'})
            if acao == 'consultar_xml_nota':
                return resposta(base64.b64encode(xml_nfe()).decode())
            if acao in {'consultar_pdf_nota', 'consultar_comprovante_entrega'}:
                return resposta(base64.b64encode(b'%PDF-1.4\nficticio\n%%EOF').decode())
            raise AssertionError('Operação não autorizada')
        transporte = MagicMock(side_effect=enviar)
        return ConferenceAPI(transporte=transporte), transporte

    def test_precondicoes_corrigidas_nao_executam_rede(self):
        with patch('conference_api._transporte') as rede:
            robo_cilia.validar_precondicoes_somente_api()
        rede.assert_not_called()

    def test_tipo_data_removido_nunca_e_enviado(self):
        api, enviar = self.api()
        with self.assertRaises(ErroConfiguracao):
            api.consultar_fretes('99', tipo_data='1')
        enviar.assert_not_called()

    def test_minuta_vazia_e_segmento_s_confirmados(self):
        api, enviar = self.api()
        api.consultar_fretes('99', **FILTROS)
        self.assertEqual(enviar.call_args.args[2], {'empresa': '99'} | FILTROS)
        for extra in ({'data_inicial': ''}, {'segmento': 'X'}, {'data_inicial_minuta': ' '}):
            with self.subTest(extra=extra), self.assertRaises(ErroConfiguracao):
                api.consultar_fretes('99', **(FILTROS | extra))
        self.assertEqual(enviar.call_count, 1)

    def test_periodo_invalido_ou_filtros_diferentes_bloqueiam(self):
        for extra in ({'data_inicial': '12/11/2026'}, {'baixadas': '0'}, {'tipo_data': '1'},
                      {'data_final_minuta': '11/11/2026'}, {'data_final': '11/11/26'}):
            with self.subTest(extra=extra), patch.dict(os.environ, {
                    'CONFERENCE_FILTROS_MANUAIS': json.dumps(FILTROS | extra)}), \
                 patch('conference_api._transporte') as rede:
                with self.assertRaises(ErroConfiguracao):
                    robo_cilia.validar_precondicoes_somente_api()
                rede.assert_not_called()

    def test_default_datas_mes_anterior_sem_filtro_de_minuta(self):
        ambiente = dict(os.environ)
        ambiente.pop('CONFERENCE_FILTROS_MANUAIS', None)
        with patch.dict(os.environ, ambiente, clear=True), patch('notas_conference.datetime') as relogio:
            relogio.now.return_value.date.return_value = date(2026, 11, 11)
            self.assertEqual(filtros_manuais_do_ambiente(), FILTROS)

    def test_somente_empresa_autorizada_e_nf_exata_sao_processadas(self):
        api, enviar = self.api()
        nota = localizar_nota(api, '000123', self.mapa, filtros=FILTROS, empresa_nome='Atri Matriz')
        fretes = [c for c in enviar.call_args_list if c.args[0] == 'consultar_fretes']
        self.assertEqual(len(fretes), 1)
        self.assertEqual(fretes[0].args[2]['empresa'], '99')
        self.assertEqual(nota.empresa_erp, '35')
        self.assertEqual(nota.identificador_sinistro, 'SINISTRO-FICTICIO')
        self.assertIsNone(nota.identificador_processo)
        self.assertEqual(nota.tipo_nota, '1')

    def test_empresa_ausente_ou_ambigua_nao_lista_fretes(self):
        for empresas in ([EMPRESAS[1]], [EMPRESAS[0], EMPRESAS[0] | {'codigo': '98'}]):
            with self.subTest(empresas=empresas):
                api, enviar = self.api(empresas=empresas)
                with self.assertRaises(ErroConfiguracao):
                    localizar_nota(api, '123', self.mapa, filtros=FILTROS, empresa_nome='Atri Matriz')
                self.assertEqual([c.args[0] for c in enviar.call_args_list], ['consultar_empresas'])

    def test_empresa_divergente_ou_cliente_invalido_no_retorno_bloqueiam(self):
        for extra in ({'empresa': '52'}, {'cliente': 'sem-cpf-cnpj'}):
            with self.subTest(extra=extra):
                api, _ = self.api(frete=FRETE | extra)
                with self.assertRaises(RespostaInvalida):
                    localizar_nota(api, '123', self.mapa, filtros=FILTROS, empresa_nome='Atri Matriz')
        # Um mapeamento explícito não pode esconder tipo conflitante com o escopo.
        mapa = MapeamentoFretes(self.mapa.campos | {'tipo_nota': '/tipo'})
        api, _ = self.api(frete=FRETE | {'tipo': '2'})
        with self.assertRaises(RespostaInvalida):
            localizar_nota(api, '123', mapa, filtros=FILTROS, empresa_nome='Atri Matriz')

    def test_xml_pdf_comprovante_sem_consultar_sinistros(self):
        api, enviar = self.api()
        with tempfile.TemporaryDirectory() as pasta, \
             patch('builtins.input', side_effect=['000123', 'ABC-1D23']), \
             patch('robo_cilia.ConferenceAPI', return_value=api), \
             patch('robo_cilia.obter_documentos', side_effect=lambda a, n, **kw: obter_documentos(a, n, pasta=pasta)), \
             contextlib.redirect_stdout(io.StringIO()):
            nota = robo_cilia.consultar_nota_terminal()
            self.assertEqual(len(nota.produtos), 2)
            self.assertTrue(all(p.exists() for p in (nota.caminho_xml, nota.caminho_pdf, nota.caminho_comprovante)))
            with patch('sys.argv', ['robo_cilia.py', '--somente-api', '--via-fretes']), \
                 patch('robo_cilia.consultar_nota_terminal', return_value=nota), \
                 patch('robo_cilia.iniciar_camoufox') as browser, \
                 patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
                 contextlib.redirect_stdout(io.StringIO()) as saida:
                self.assertEqual(robo_cilia.main(), 0)
            browser.assert_not_called()
            self.assertIn('XML disponível: SIM', saida.getvalue())
            self.assertIn('CONFERÊNCIA INCOMPLETA', saida.getvalue())
        self.assertEqual(nota.numero, '000123')
        self.assertTrue(nota.origens['vinculo_veiculo_confirmado'])
        self.assertNotIn('consultar_sinistros_registros', [c.args[0] for c in enviar.call_args_list])


if __name__ == '__main__':
    unittest.main()
