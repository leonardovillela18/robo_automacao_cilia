"""Seleção autorizada em HTML local: nenhuma entrega ou finalização."""
import contextlib
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from conferencia_cilia import conferir_pedido
from leitura_pecas_cilia import ConfiguracaoLeitura, ler_todas_pecas
from notas_conference import DadosNotaFiscal
from selecao_pecas_cilia import selecionar_conferidas
from test_conference_api import xml_nfe
from test_conferencia import HTML


class SelecaoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = sync_playwright().start()
        cls.browser = cls.p.chromium.launch(channel='chrome', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.p.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8', body=HTML))
        self.page = self.context.new_page()
        self.page.goto('https://sistema.cilia.com.br/base')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        xml = Path(self.tmp.name)/'nota.xml'
        xml.write_bytes(xml_nfe())
        self.nota = DadosNotaFiscal('123', serie='1', placa='ABC1D23', cnpj_empresa='00000000000001',
                                    cpf_cnpj_cliente='00000000000002', seguradora='Seguradora teste', caminho_xml=xml)
        self.nota.origens = {'empresa_cilia': {'id_cilia': 'teste'}, 'sha256_xml': hashlib.sha256(xml.read_bytes()).hexdigest()}
        self.page._tabela_pecas_aberta = True
        self.page._processo_cilia_confirmado = {'placa': 'ABC1D23'}
        self.page._popup_pecas_elemento = self.page.locator('[role=dialog]').element_handle()
        self.page._tabela_pecas_elemento = self.page.locator('table').element_handle()
        self.config = ConfiguracaoLeitura(descricao='.desc', quantidade='.qtd', valor_unitario='.unit',
                                          valor_total='.valor', total_linhas='#total', timeout_ms=500)

    def relatorio(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return conferir_pedido(self.page, self.nota, config=self.config)

    def selecionar(self, relatorio):
        with patch.dict('os.environ', {'CILIA_MARCAR_CONFERIDAS': 'true', 'PERMITIR_FINALIZACAO': 'false'}), \
             patch.object(self.page, 'wait_for_timeout'), contextlib.redirect_stdout(io.StringIO()):
            selecionar_conferidas(self.page, self.nota, relatorio, config=self.config)
        self.assertEqual(self.page.evaluate('window.finalizacoes'), 0)

    def test_marca_somente_conferida_e_preserva_preselecionada_sem_finalizar(self):
        r = self.relatorio()
        self.selecionar(r)
        self.assertTrue(self.page.locator('#CB1').is_checked())
        self.assertTrue(self.page.locator('#CB2').is_checked())
        self.assertEqual(r.selecionadas, ['L1'])
        self.assertEqual(self.page.evaluate('window.gravacoes'), 1)

    def test_valor_divergente_nao_marca_checkbox(self):
        self.page.locator('#L1 .valor').evaluate("e=>e.textContent='R$ 26,00'")
        r = self.relatorio()
        self.selecionar(r)
        self.assertFalse(self.page.locator('#CB1').is_checked())
        self.assertEqual(self.page.evaluate('window.gravacoes'), 0)

    def test_linha_alterada_depois_da_conferencia_nao_e_marcada(self):
        r = self.relatorio()
        self.page.locator('#L1 .qtd').evaluate("e=>e.textContent='3'")
        self.selecionar(r)
        self.assertFalse(self.page.locator('#CB1').is_checked())
        self.assertTrue(any('mudou' in p for p in r.pendencias))

    def test_preco_generico_e_exibido_mas_nao_e_inventado_como_unitario_total(self):
        self.page.set_content('''<div role="dialog"><button>Nota Fiscal Anexada <span>1</span></button>
        <table aria-busy="false"><thead><tr><th></th><th>Status</th><th>Qtd</th>
        <th>Código da peça</th><th>Item</th><th>Preço</th></tr></thead><tbody>
        <tr id="L1"><td><input id="CB1" type="checkbox"></td><td>NF Anexada</td><td>1</td>
        <td>52160638</td><td>PORTA DIANT ESQ</td><td>R$ 3.309,91</td></tr></tbody></table></div>''')
        self.page._popup_pecas_elemento = self.page.locator('[role=dialog]').element_handle()
        self.page._tabela_pecas_elemento = self.page.locator('table').element_handle()
        leitura = ler_todas_pecas(self.page)
        peca = leitura.pecas[0]
        self.assertEqual(peca.codigo, '52160638')
        self.assertEqual(str(peca.valor_exibido), '3309.91')
        self.assertIsNone(peca.valor_unitario)
        self.assertIsNone(peca.valor_total)
        self.assertFalse(leitura.completa)
        self.assertFalse(self.page.locator('#CB1').is_checked())


if __name__ == '__main__':
    unittest.main()
