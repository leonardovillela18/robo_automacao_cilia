"""Testes locais da sequência de Frete, sem acessar o portal real."""
import tempfile
import unittest
import xml.etree.ElementTree as ET
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from playwright.sync_api import sync_playwright
import frete_conference as frete
from fluxo_pecas import EmpresaConference, FalhaEtapa
from robo_cilia import clicar, escolher_empresa
from test_fluxo_pecas import criar


def pagina():
    root = ET.Element('html')
    for seletor, nome in [(frete.FRETE, 'frete'), (frete.MENU, 'menu'), (frete.SUBMENU, 'submenu')]:
        criar(root, seletor, onclick=f"window.acoes.push('{nome}')").text = nome
    select = criar(root, frete.EMPRESA)
    for valor, nome in [('outra', 'Empresa A'), ('destino', 'EMPRESA B')]:
        ET.SubElement(select, 'option', value=valor).text = nome
    criar(root, frete.CONSULTA, onkeydown="if(event.key==='Enter')window.acoes.push('enter')")
    criar(root, frete.BUSCAR, type='button', onclick="window.acoes.push('buscar')").text = 'Buscar'
    criar(root, frete.BAIXAR, onclick="window.acoes.push('baixar');const a=document.createElement('a');a.href='/nota.xml';a.download='nota.xml';a.click();").text = 'XML'

    return ET.tostring(root, encoding='unicode', method='html') + '<script>window.acoes=[]</script>'


class FreteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                download = self.path == '/nota.xml'
                self.send_response(200)
                self.send_header('Content-Type', 'application/xml' if download else 'text/html; charset=utf-8')
                if download:
                    self.send_header('Content-Disposition', 'attachment; filename=nota.xml')
                self.end_headers()
                self.wfile.write(b'<?xml version="1.0"?><nota>001234</nota>' if download else pagina().encode('utf-8'))

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        from camoufox.sync_api import Camoufox
        cls.camoufox = Camoufox(headless=True, main_world_eval=True, exclude_addons=list(__import__("camoufox").DefaultAddons))
        cls.browser = cls.camoufox.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.camoufox.__exit__(None, None, None)
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.context = self.browser.new_context(accept_downloads=True)
        self.page = self.context.new_page()
        self.page.set_default_timeout(10000)
        self.page.goto(f'http://127.0.0.1:{self.server.server_port}/')
        self.page._empresa_conference = EmpresaConference('login-b', 'Empresa B')

    def tearDown(self):
        self.context.close()

    def test_ordem_empresa_e_nota_previamente_informada(self):
        with tempfile.TemporaryDirectory() as pasta, patch('builtins.input', return_value='1') as entrada:
            resultado = frete.processar_frete(self.page, clicar, escolher_empresa, ' 001-Ab ', pasta=pasta)
            xml = self.page._pagina_xml
            self.assertIs(xml.context, self.context)
            self.assertTrue(xml.url.startswith('file:///'))
            self.assertIn('001234', xml.content())
            xml.close()
        self.assertEqual(resultado, 'sucesso')
        entrada.assert_called_once()
        self.assertEqual(self.page.locator(frete.EMPRESA).input_value(), 'outra')
        self.assertEqual(self.page.locator(frete.CONSULTA).input_value(), ' 001-Ab ')
        self.assertEqual(self.page.evaluate('mw:window.acoes'), ['frete','menu','submenu','buscar','baixar'])
        with self.assertRaises(FalhaEtapa):
            frete.processar_frete(self.page, clicar, escolher_empresa, '123')

    def test_cancelar_empresa_nao_busca(self):
        with patch('builtins.input', return_value='0'):
            self.assertEqual(frete.processar_frete(self.page, clicar, escolher_empresa, '123'), 'cancelado')
        self.assertEqual(self.page.evaluate('mw:window.acoes'), ['frete','menu','submenu'])

    def test_nota_vazia_nao_inicia(self):
        with self.assertRaises(FalhaEtapa):
            frete.processar_frete(self.page, clicar, escolher_empresa, ' ')
        self.assertEqual(self.page.evaluate('mw:window.acoes'), [])

    def test_download_ausente_nao_repete_clique(self):
        self.page.locator(frete.BAIXAR).evaluate("e=>e.setAttribute('onclick', \"window.acoes.push('baixar')\")")
        with self.assertRaises(FalhaEtapa):
            frete.baixar_abrir_xml(self.page, clicar, timeout=2000)
        self.assertEqual(self.page.evaluate('mw:window.acoes'), ['baixar'])

    def test_resultados_ambiguos_nao_baixa(self):
        self.page.locator(frete.BAIXAR).evaluate('e=>e.parentElement.append(e.cloneNode(true))')
        with self.assertRaises(FalhaEtapa):
            frete.baixar_abrir_xml(self.page, clicar)
        self.assertEqual(self.page.evaluate('mw:window.acoes'), [])

    def test_arquivo_invalido_nao_abre(self):
        self.context.route('**/nota.xml', lambda r: r.fulfill(
            status=200, headers={'Content-Disposition': 'attachment; filename=nota.xml'},
            content_type='application/xml', body='isto nao e XML'))
        with tempfile.TemporaryDirectory() as pasta, self.assertRaises(FalhaEtapa):
            frete.baixar_abrir_xml(self.page, clicar, pasta=pasta)
        self.assertEqual(len(self.context.pages), 1)
