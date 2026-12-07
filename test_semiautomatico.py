"""Contratos de entrada e interrupção segura; nenhuma conexão real."""
import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import robo_cilia
from cilia_consulta import FalhaEtapa, identificar_resultado
from conference_api import ErroConfiguracao, ErroRede, SemResultados
from conferencia_cilia import (
    APTA, FALHA, PENDENCIAS, RelatorioConferencia,
    imprimir_relatorio, imprimir_relatorio_parcial,
)
from entrada_semiautomatica import solicitar_nota
from notas_conference import DadosNotaFiscal


class EntradaTest(unittest.TestCase):
    def setUp(self):
        modo = patch('sys.argv', ['robo_cilia.py', '--via-fretes'])
        modo.start()
        self.addCleanup(modo.stop)

    def test_nf_com_zeros_e_placa_mercosul(self):
        with patch('builtins.input', side_effect=['000401401', 'qbq-7b92']) as entrada:
            nota = solicitar_nota(entrada)
        self.assertEqual(nota.numero, '000401401')
        self.assertEqual(nota.origens['placa_informada'], 'QBQ7B92')
        self.assertIsNone(nota.placa)
        self.assertFalse(nota.origens['vinculo_veiculo_confirmado'])
        self.assertEqual([c.args[0] for c in entrada.call_args_list], [
            'Informe o número da NF: ', 'Informe a placa do veículo: '])

    def test_entradas_obrigatorias_e_invalidas_nao_consultam(self):
        for respostas in ([''], ['abc'], ['123', ''], ['123', 'ABC123'], ['123', 'ABC!123']):
            with self.subTest(respostas=respostas), patch('builtins.input', side_effect=respostas), \
                 patch('robo_cilia.ConferenceAPI') as api, \
                 patch('robo_cilia.validar_precondicoes_somente_api') as contrato, \
                 patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual'}):
                with self.assertRaises((FalhaEtapa, robo_cilia.ErroConference)):
                    robo_cilia.consultar_nota_terminal()
                api.assert_not_called()
                contrato.assert_not_called()

    def test_placa_antiga_tambem_aceita(self):
        respostas = iter(['001', 'abc-1234'])
        nota = solicitar_nota(lambda _: next(respostas))
        self.assertEqual(nota.origens['placa_informada'], 'ABC1234')


class ConsultaTest(unittest.TestCase):
    def setUp(self):
        modo = patch('sys.argv', ['robo_cilia.py', '--via-fretes'])
        modo.start()
        self.addCleanup(modo.stop)

    def consultar(self, nota=None, erro=None):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual', 'CONFERENCE_FILTROS_MANUAIS': '{}'}))
            stack.enter_context(patch('builtins.input', side_effect=['000123', 'ABC-1D23']))
            stack.enter_context(patch('robo_cilia.validar_precondicoes_somente_api'))
            stack.enter_context(patch('robo_cilia.MapeamentoFretes.do_ambiente', return_value=MagicMock()))
            stack.enter_context(patch('robo_cilia.ConferenceAPI'))
            localizar = stack.enter_context(patch('robo_cilia.localizar_nota', return_value=nota, side_effect=erro))
            documentos = stack.enter_context(patch('robo_cilia.obter_documentos', side_effect=lambda a, n, **kw: n))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            try:
                resultado = robo_cilia.consultar_nota_terminal()
            except (robo_cilia.ErroConference, FalhaEtapa) as falha:
                return falha, localizar, documentos
            return resultado, localizar, documentos

    def test_correspondencia_exata_preserva_zeros_e_placa_api(self):
        nota, localizar, docs = self.consultar(DadosNotaFiscal('123', placa='abc1d23'))
        self.assertEqual(nota.numero, '000123')
        self.assertEqual(nota.placa, 'ABC1D23')
        self.assertEqual(nota.origens['placa_api'], 'abc1d23')
        self.assertTrue(nota.origens['vinculo_veiculo_confirmado'])
        self.assertEqual(localizar.call_count, 1)
        self.assertEqual(localizar.call_args.args[1], '000123')
        docs.assert_called_once()

    def test_placas_divergentes_preservam_dados_e_bloqueiam(self):
        nota = DadosNotaFiscal('123', placa='XYZ9Z99', empresa_conference='Empresa teste')
        erro, _, docs = self.consultar(nota)
        self.assertIsInstance(erro, FalhaEtapa)
        self.assertIs(erro.nota_parcial, nota)
        self.assertEqual(erro.etapa, 'validação NF/veículo')
        self.assertEqual(nota.placa, 'XYZ9Z99')
        self.assertFalse(nota.origens['vinculo_veiculo_confirmado'])
        docs.assert_not_called()

    def test_placa_ausente_nao_e_preenchida_com_entrada(self):
        nota = DadosNotaFiscal('123')
        erro, _, docs = self.consultar(nota)
        self.assertIsInstance(erro, FalhaEtapa)
        self.assertIsNone(nota.placa)
        self.assertIn('não confirmado', str(erro))
        docs.assert_not_called()

    def test_nf_diferente_nunca_e_substituida(self):
        nota = DadosNotaFiscal('999', placa='ABC1D23')
        erro, _, docs = self.consultar(nota)
        self.assertIsInstance(erro, FalhaEtapa)
        self.assertEqual(nota.numero, '999')
        docs.assert_not_called()

    def test_nf_nao_encontrada_e_api_indisponivel_preservam_entrada(self):
        for falha in (SemResultados('NF não encontrada.'), ErroRede('API indisponível.')):
            with self.subTest(falha=type(falha).__name__):
                erro, localizar, docs = self.consultar(erro=falha)
                self.assertIs(erro, falha)
                self.assertEqual(erro.nota_parcial.numero, '000123')
                self.assertEqual(erro.nota_parcial.origens['placa_informada'], 'ABC1D23')
                localizar.assert_called_once()
                docs.assert_not_called()

    def test_escopo_incompleto_nao_envia_requisicoes(self):
        with patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual', 'CONFERENCE_FILTROS_MANUAIS': '{}'}), \
             patch('builtins.input', side_effect=['000123', 'ABC1D23']), \
             patch('conference_api._transporte') as rede:
            with self.assertRaises(ErroConfiguracao) as ctx:
                robo_cilia.consultar_nota_terminal()
        self.assertEqual(ctx.exception.nota_parcial.numero, '000123')
        rede.assert_not_called()

    def test_erro_documento_preserva_registro_localizado(self):
        # O download pode falhar depois da consulta; a identidade já obtida permanece.
        nota = DadosNotaFiscal('123', placa='ABC1D23', serie='7')
        with patch('robo_cilia.obter_documentos', side_effect=ErroRede('Download indisponível.')):
            with patch('robo_cilia.localizar_nota', return_value=nota), \
                 patch('robo_cilia.validar_precondicoes_somente_api'), \
                 patch('robo_cilia.MapeamentoFretes.do_ambiente'), \
                 patch('robo_cilia.ConferenceAPI'), \
                 patch('builtins.input', side_effect=['000123', 'ABC1D23']), \
                 patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual', 'CONFERENCE_FILTROS_MANUAIS': '{}'}):
                with self.assertRaises(ErroRede) as ctx:
                    robo_cilia.consultar_nota_terminal()
        self.assertIs(ctx.exception.nota_parcial, nota)
        self.assertEqual(nota.serie, '7')
        self.assertEqual(ctx.exception.etapa, 'obtenção dos documentos no Conference')


class InterrupcaoTest(unittest.TestCase):
    def test_placa_incompativel_bloqueia_ate_chamada_direta_do_fluxo(self):
        nota = DadosNotaFiscal('123', placa='XYZ9Z99', origens={
            'numero_informado': '123', 'placa_informada': 'ABC1D23', 'placa_api': 'XYZ9Z99'})
        with patch('robo_cilia.pesquisar_placa') as pesquisar, \
             patch('robo_cilia.conferir_pedido') as conferir:
            with self.assertRaises(FalhaEtapa):
                robo_cilia.executar_fluxo_completo(MagicMock(), MagicMock(), dados_nota=nota)
        pesquisar.assert_not_called()
        conferir.assert_not_called()

    def test_empresa_ambigua_nao_seleciona(self):
        nota = DadosNotaFiscal('123', cnpj_empresa='00000000000001')
        empresas = [robo_cilia.Empresa(i, 'Empresa teste', nota.cnpj_empresa) for i in ('a', 'b')]
        with patch('robo_cilia.selecionar_empresa') as selecionar, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(robo_cilia.FalhaFluxo):
                robo_cilia.preparar_empresa_nota(MagicMock(), empresas, nota)
        selecionar.assert_not_called()

    def test_processo_ambiguo_nao_escolhe_primeiro(self):
        nota = DadosNotaFiscal('123', placa='ABC1D23')
        registros = [{'placa': nota.placa, 'identificador_processo': i} for i in ('A', 'B')]
        with self.assertRaises(FalhaEtapa):
            identificar_resultado(registros, nota.placa, nota)

    def test_main_falha_api_imprime_parcial_sem_browser(self):
        erro = ErroRede('Conference indisponível.')
        erro.nota_parcial = DadosNotaFiscal('000123', origens={'placa_informada': 'ABC1D23'})
        with patch('sys.argv', ['robo_cilia.py', '--camoufox', '--via-fretes']), \
             patch('robo_cilia.consultar_nota_terminal', side_effect=erro), \
             patch('robo_cilia.iniciar_camoufox') as browser, \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 1)
        browser.assert_not_called()
        for texto in ('000123', 'ABC1D23', 'Etapa interrompida', 'CONFERÊNCIA INCOMPLETA', 'PROCESSO NÃO FINALIZADO'):
            self.assertIn(texto, saida.getvalue())

    def test_finalizacao_ativa_bloqueia_antes_de_entrada_ou_browser(self):
        with patch.dict(os.environ, {'PERMITIR_FINALIZACAO': 'true'}), \
             patch('sys.argv', ['robo_cilia.py', '--camoufox', '--via-fretes']), \
             patch('robo_cilia.consultar_nota_terminal') as consultar, \
             patch('robo_cilia.iniciar_camoufox') as browser, \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 1)
        consultar.assert_not_called()
        browser.assert_not_called()
        self.assertIn('CONFERÊNCIA INCOMPLETA', saida.getvalue())


class RelatorioTest(unittest.TestCase):
    def test_status_e_mensagem_cautelosa(self):
        for status, esperado in ((APTA, APTA), (PENDENCIAS, PENDENCIAS), (FALHA, 'CONFERÊNCIA INCOMPLETA')):
            with self.subTest(status=status), contextlib.redirect_stdout(io.StringIO()) as saida:
                imprimir_relatorio(DadosNotaFiscal('000123'), RelatorioConferencia(status=status))
                texto = saida.getvalue()
            self.assertIn('SITUAÇÃO DA CONFERÊNCIA: ' + esperado, texto)
            self.assertIn('CONFERÊNCIA DAS PEÇAS', texto)
            self.assertIn('RESUMO', texto)
            self.assertIn('PROCESSO NÃO FINALIZADO', texto)
            self.assertEqual('aparenta estar apto' in texto, status == APTA)

    def test_parcial_sem_documentos_preserva_dados_e_mostra_duas_placas(self):
        nota = DadosNotaFiscal('123', placa='XYZ9Z99', empresa_conference='Empresa teste', origens={
            'numero_informado': '000123', 'placa_informada': 'ABC1D23', 'placa_api': 'XYZ9Z99'})
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            relatorio = imprimir_relatorio_parcial(nota, 'validação NF/veículo', 'Placas divergentes.')
        self.assertEqual(relatorio.status, FALHA)
        for texto in ('000123', 'ABC1D23', 'XYZ9Z99', 'Empresa teste', 'Placas divergentes.', 'não é possível concluir'):
            self.assertIn(texto, saida.getvalue())
        self.assertFalse(any(relatorio.documentos.values()))


if __name__ == '__main__':
    unittest.main()
