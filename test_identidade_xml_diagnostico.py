"""Erro de identidade: mostra apenas NF/série e preserva o bloqueio."""
import unittest

from conference_api import RespostaInvalida
from documentos_conference import ler_xml, validar_identidade_xml
from notas_conference import DadosNotaFiscal
from test_conference_api import xml_nfe


class DiagnosticoIdentidadeTest(unittest.TestCase):
    def test_numero_e_serie_divergentes_sao_explicitos(self):
        dados=ler_xml(xml_nfe(numero='999',serie='2'))
        dados['emitente']['nome']='NAO-EXIBIR-NOME'
        with self.assertRaises(RespostaInvalida) as ctx:
            validar_identidade_xml(dados,DadosNotaFiscal('27159',serie='1'))
        texto=str(ctx.exception)
        self.assertIn('Solicitado: NF 27159 / série 1',texto)
        self.assertIn('Recebido no XML: NF 999 / série 2',texto)
        self.assertNotIn('NAO-EXIBIR-NOME',texto)
        self.assertNotIn('00000000000001',texto)

    def test_so_serie_divergente_continua_rejeitada(self):
        with self.assertRaisesRegex(RespostaInvalida,'Recebido no XML: NF 27159 / série 3'):
            validar_identidade_xml(ler_xml(xml_nfe(numero='27159',serie='3')),
                                   DadosNotaFiscal('27159',serie='1'))

    def test_zeros_a_esquerda_equivalentes_continuam_aceitos(self):
        validar_identidade_xml(ler_xml(xml_nfe()),DadosNotaFiscal('000123',serie='01'))

    def test_identificador_excessivo_nao_vaza(self):
        numero='9'*32
        with self.assertRaises(RespostaInvalida) as ctx:
            validar_identidade_xml(ler_xml(xml_nfe(numero=numero)),DadosNotaFiscal('123',serie='1'))
        self.assertNotIn(numero,str(ctx.exception))
        self.assertIn('[identificador omitido]',str(ctx.exception))
