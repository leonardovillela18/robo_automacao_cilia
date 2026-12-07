"""Seleção por código em HTML/PDF fictícios, sem sistemas reais."""
import contextlib
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright
from cilia_consulta import FalhaEtapa
from notas_conference import DadosNotaFiscal, ProdutoNota
from selecao_codigos_pdf import codigos_pdf, comparar_e_selecionar
from test_conference_api import xml_nfe


def linha(codigo, marcado=False):
    return f'''<tr><td><div><label><input type=checkbox {'checked' if marcado else ''}
        onchange="window.marcas++"><span><span>marcar</span></span></label></div></td>
        <td>Em transporte</td><td>1</td><td><div><span>{codigo}</span></div></td>
        <td><div><div><div></div><div><div>Descrição {codigo}</div></div></div></div></td>
        <td>R$ 100,00</td></tr>'''


class SelecaoCodigosTest(unittest.TestCase):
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
        self.page = self.context.new_page()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        xml = Path(self.tmp.name)/'nota.xml'
        xml.write_bytes(xml_nfe())
        self.nota = DadosNotaFiscal('123', serie='1', placa='ABC1234', cnpj_empresa='00000000000001',
                                    cpf_cnpj_cliente='00000000000002', caminho_xml=xml)
        self.nota.origens.update(nbs_direto=True, nbs_documento_validado=True,
                                empresa_cilia={'id_cilia': 'teste'},
                                sha256_xml=hashlib.sha256(xml.read_bytes()).hexdigest())
        self.abrir(['P1', 'P2'])

    def abrir(self, codigos, total=None, marcado=False):
        total = len(codigos) if total is None else total
        self.page.set_content(f'''<div role=dialog><button>Enviando sem atraso <span>{total}</span></button>
            <table><tbody>{''.join(linha(c,marcado) for c in codigos)}</tbody></table>
            <button id=entrega onclick="window.entregas++">Marcar como entregue</button></div>
            <script>window.marcas=0;window.entregas=0;</script>''')
        self.page._processo_cilia_confirmado = {'placa': 'ABC1234'}
        self.page._popup_pecas_elemento = self.page.locator('[role=dialog]').element_handle()
        self.page._tabela_pecas_elemento = self.page.locator('table').element_handle()

    def selecionar(self, encontrados={'P1','P2'}, ambiguos=set(), *, extrair=None):
        with patch.dict('os.environ', {'PERMITIR_FINALIZACAO':'false','CILIA_MARCAR_CONFERIDAS':'true'}), \
             contextlib.redirect_stdout(io.StringIO()):
            r = comparar_e_selecionar(self.page, self.nota,
                extrair_pdf=extrair or (lambda *args:(encontrados,ambiguos)))
        self.assertEqual(self.page.evaluate('window.entregas'), 0)
        return r

    def test_varias_pecas_sem_ids_estaveis_marca_e_para(self):
        r = self.selecionar()
        self.assertEqual(r.selecionadas, ['P1','P2'])
        self.assertEqual(self.page.locator('input:checked').count(), 2)
        self.assertEqual(self.page.evaluate('window.marcas'), 2)

    def test_tabela_de_layout_nao_recebe_a_marcacao(self):
        import xml.etree.ElementTree as ET
        from cilia_consulta import TABELA_PECAS
        from test_fluxo_pecas import criar
        root = ET.Element('html')
        criar(root, TABELA_PECAS, id='pecas-exatas')
        criar(root, 'xpath=/html/body/div[4]/div/div[4]', role='dialog')
        self.page.set_content(ET.tostring(root, encoding='unicode', method='html'))
        self.page.locator('#pecas-exatas').evaluate('(t,h)=>t.innerHTML="<tbody>"+h+"</tbody>"', linha('P1'))
        popup = self.page.locator('[role=dialog]')
        popup.evaluate('''p=>p.insertAdjacentHTML('afterbegin',
            '<button>Enviando sem atraso <span>1</span></button><table id=layout><tr><td><input type=checkbox></td></tr></table>')''')
        self.page.evaluate('window.marcas=0;window.entregas=0')
        self.page._popup_pecas_elemento = popup.element_handle()
        self.page._tabela_pecas_elemento = self.page.locator('#pecas-exatas').element_handle()
        r = self.selecionar({'P1'})
        self.assertEqual(r.selecionadas, ['P1'])
        self.assertTrue(self.page.locator('#pecas-exatas input').is_checked())
        self.assertFalse(self.page.locator('#layout input').is_checked())

    def test_so_codigo_correspondente(self):
        r = self.selecionar({'P2'})
        self.assertEqual(r.selecionadas, ['P2'])
        self.assertFalse(self.page.locator('input').nth(0).is_checked())

    def test_duplicados_nao_sao_escolhidos_por_posicao(self):
        self.abrir(['P1','P1'])
        self.assertEqual(self.selecionar().selecionadas, [])

    def test_total_incompleto_nao_marca(self):
        self.abrir(['P1'], total=2)
        self.assertEqual(self.selecionar().selecionadas, [])
        self.assertEqual(self.page.evaluate('window.marcas'), 0)

    def test_ja_marcado_nao_desmarca(self):
        self.abrir(['P1'], marcado=True)
        self.assertEqual(self.selecionar().selecionadas, [])
        self.assertTrue(self.page.locator('input').is_checked())
        self.assertEqual(self.page.evaluate('window.marcas'), 0)

    def test_tabela_mudou_antes_de_marcar(self):
        def extrair(*args):
            self.page.locator('tr').nth(0).locator('td').nth(3).locator('span').evaluate("e=>e.textContent='ALTERADO'")
            return {'P1','P2'},set()
        r = self.selecionar(extrair=extrair)
        self.assertEqual(r.selecionadas, [])
        self.assertTrue(any('alterada' in p for p in r.pendencias))

    def test_span_sem_associacao_nao_marca(self):
        self.page.locator('input').nth(0).evaluate("e=>e.parentElement.parentElement.appendChild(e)")
        r = self.selecionar()
        self.assertEqual(r.selecionadas, [])


class LeituraPDFTest(unittest.TestCase):
    def extrair(self, texto, produtos=None):
        from pypdf import PdfReader
        leitor = MagicMock()
        leitor.pages = [MagicMock()]
        leitor.pages[0].extract_text.return_value = texto
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta)/'teste.pdf'
            conteudo = b'%PDF-ficticio'
            caminho.write_bytes(conteudo)
            nota = DadosNotaFiscal('1', caminho_pdf=caminho)
            nota.origens['sha256_pdf'] = hashlib.sha256(conteudo).hexdigest()
            with patch('pypdf.PdfReader', return_value=leitor):
                resultado = codigos_pdf(nota, produtos or [ProdutoNota(codigo='P1'),ProdutoNota(codigo='P2')])
                leitor.pages[0].extract_text.assert_called_once_with(extraction_mode='layout')
                return resultado

    def test_layout_separa_codigo_da_coluna_ipc(self):
        encontrados, ambiguos = self.extrair(
            'DADOS DOS PRODUTOS / SERVIÇOS\n51611T7TM01     AMORTECEDOR DIANT DI     IPC     765,85',
            [ProdutoNota(codigo='51611T7TM01')])
        self.assertEqual(encontrados, {'51611T7TM01'})
        self.assertEqual(ambiguos, set())

    def test_somente_secao_produtos_e_codigo_exato(self):
        encontrados, ambiguos = self.extrair('P2 cabeçalho\nDADOS DOS PRODUTOS / SERVIÇOS\nP1 PORTA\nXP2\nDADOS ADICIONAIS\nP2')
        self.assertEqual(encontrados, {'P1'})
        self.assertEqual(ambiguos, set())

    def test_pdf_sem_texto_validado_nao_libera_selecao(self):
        with self.assertRaises(FalhaEtapa):
            self.extrair('P1 texto sem seção de produtos')

    def test_ocorrencias_duplicadas_ambiguas(self):
        encontrados, ambiguos = self.extrair('DADOS DOS PRODUTOS\nP1 PORTA\nP1 OUTRA PORTA')
        self.assertEqual(encontrados, set())
        self.assertEqual(ambiguos, {'P1'})
