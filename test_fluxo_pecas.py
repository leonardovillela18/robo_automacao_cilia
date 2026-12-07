"""Valida novas etapas com HTML local, sem autenticar nos portais reais."""
import contextlib
import io
import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import sync_playwright
import fluxo_pecas as fluxo
from robo_cilia import clicar, escolher_empresa, main
from credenciais_conference import salvar, transformar
from notas_conference import DadosNotaFiscal
from conferencia_cilia import APTA


def criar(root, caminho, **atributos):
    if '//*[@id=' in caminho:
        identificador = caminho.split('"')[1]
        tag = {'login': 'input', 'senha': 'input', 'botao-logar': 'button', 'not_empresa': 'select', 'not_nota': 'input'}[identificador]
        corpo = root.find('body')
        if corpo is None:
            corpo = ET.SubElement(root, 'body')
        return ET.SubElement(corpo, tag, id=identificador, **atributos)
    atual = root
    for parte in caminho.removeprefix('xpath=').split('/')[2:]:
        tag, numero = re.fullmatch(r'([a-z]+)(?:\[(\d+)\])?', parte).groups()
        indice = int(numero or '1')
        filhos = atual.findall(tag)
        while len(filhos) < indice:
            filhos.append(ET.SubElement(atual, tag))
        atual = filhos[indice-1]
    atual.attrib.update(atributos)
    return atual


def html_cilia():
    root = ET.Element('html')
    criar(root, fluxo.PESQUISAR, type='button', onclick="window.acoes.push('pesquisar')").text = 'Pesquisar'
    criar(root, fluxo.PLACA, type='text')
    criar(root, fluxo.BUSCAR, type='button', onclick="""window.acoes.push('buscar');
        document.querySelector('#lista').setAttribute('aria-busy','false');
        document.querySelector('#cartao').style.display='block';""").text = 'Buscar'
    criar(root, 'xpath=/html/body/div[4]/div/div[2]', id='lista', **{'aria-busy':'true'})
    cartao = criar(root, 'xpath=/html/body/div[4]/div/div[2]/a', id='cartao', style='display:none')
    ET.SubElement(cartao, 'p').text = 'Placa: ABC1D23'
    criar(root, fluxo.RESULTADO, type='button', onclick="""window.acoes.push('resultado');
        document.querySelector('#popup').style.display='block'""").text = 'Peças'
    popup = ET.SubElement(root.find('body'), 'section', id='popup', role='dialog', style='display:none')
    tabela = ET.SubElement(popup, 'table')
    linha = ET.SubElement(ET.SubElement(tabela, 'tbody'), 'tr')
    celula = ET.SubElement(linha, 'td')
    ET.SubElement(celula, 'input', type='checkbox')
    ET.SubElement(celula, 'span').text = 'Peça fictícia'
    ET.SubElement(popup, 'button', type='button', onclick="window.baixas++").text = 'Finalizar'
    # Os XPaths incluem links aninhados: o portal pode criá-los por JS, mas o
    # parser HTML corrigiria essa estrutura. Monta o DOM sem alterar os caminhos.
    def serializar(no):
        return {'tag':no.tag, 'attrs':no.attrib, 'texto':no.text or '', 'filhos':[serializar(f) for f in no]}
    dados = json.dumps(serializar(root.find('body')))
    return "<body><script>function montar(n){const e=document.createElement(n.tag);for(const [k,v] of Object.entries(n.attrs))e.setAttribute(k,v);e.append(n.texto);for(const f of n.filhos)e.append(montar(f));return e;}document.body.replaceChildren(...montar(" + dados + ").childNodes);window.acoes=[];window.baixas=0;</script>"


def html_conference():
    root = ET.Element('html')
    criar(root, fluxo.LOGIN, type='text')
    criar(root, fluxo.SENHA, type='password', onblur="document.querySelector('select').value='b';window.tabs++")
    select = criar(root, fluxo.EMPRESAS)
    for valor, nome in (('', 'Selecione'), ('a','Empresa A'), ('b','Empresa B')):
        ET.SubElement(select, 'option', value=valor).text = nome
    ET.SubElement(select, 'option', value='x', disabled='disabled').text = 'Indisponível'
    criar(root, fluxo.LOGAR, type='button', onclick='window.envios++').text = 'Logar'
    return ET.tostring(root, encoding='unicode', method='html') + '<script>window.envios=0;window.tabs=0</script>'


class EtapasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from camoufox.sync_api import Camoufox
        cls.camoufox = Camoufox(headless=True, main_world_eval=True, exclude_addons=list(__import__("camoufox").DefaultAddons))
        cls.browser = cls.camoufox.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.camoufox.__exit__(None, None, None)

    def setUp(self):
        self.context = self.browser.new_context()
        self.context.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8', body=html_conference() if 'conference.atri' in r.request.url else html_cilia()))
        self.page = self.context.new_page()
        self.page.set_default_timeout(10000)
        self.page.goto('https://sistema.cilia.com.br/base')

    def tearDown(self):
        self.context.close()

    def test_placa_exata_espera_e_botao_seguinte(self):
        with patch('builtins.input', side_effect=AssertionError('placa vem da API')), patch.object(self.page, 'wait_for_timeout') as espera:
            fluxo.pesquisar_placa(self.page, clicar, placa=' abC-1d23 ')

        self.assertEqual(self.page.locator(fluxo.PLACA).input_value(), ' abC-1d23 ')
        self.assertEqual(self.page.evaluate('mw:window.acoes'), ['pesquisar','buscar','resultado'])
        self.assertEqual(espera.call_count, 5)
        self.assertEqual([c.args[0] for c in espera.call_args_list], [1000, 1000, 1000, 1000, 5000])
        with self.assertRaises(fluxo.FalhaEtapa):
            fluxo.pesquisar_placa(self.page, clicar, placa='ABC1D23')

    def test_nbs_camoufox_lupa_campo_busca_tabela_e_checkboxes(self):
        import hashlib
        from unittest.mock import MagicMock
        from robo_cilia import executar_fluxo_completo
        from test_conference_api import xml_nfe
        from test_selecao_valores_pdf import linha_preco, texto_pdf
        botao = self.page.locator(fluxo.PESQUISAR)
        botao.evaluate('''e=>{const outro=document.createElement('aside');document.body.append(outro);
            outro.append(e);e.innerHTML='<i class="material-icons-outlined icon material-icons-round" role="img" aria-hidden="true" data-name="search" data-testid="md-icon"></i>';}''')
        self.page.locator('#popup table').evaluate('''(t,h)=>t.innerHTML=
            '<thead><tr><th></th><th>Status</th><th>Qtd</th><th>Código</th><th>Item</th><th>Preço</th></tr></thead><tbody>'+h+'</tbody>' ''',
            linha_preco('P/ 1','25,00')+linha_preco('P-2','5,00'))
        self.page.locator('#popup').evaluate('''p=>p.insertAdjacentHTML('afterbegin',
            '<button>Enviando sem atraso <span>2</span></button>')''')
        self.page.evaluate('mw:window.marcas=0')
        leitor = MagicMock()
        leitor.pages = [MagicMock()]
        leitor.pages[0].extract_text.return_value = texto_pdf()
        with tempfile.TemporaryDirectory() as pasta:
            xml, pdf = Path(pasta)/'nota.xml', Path(pasta)/'nota.pdf'
            xml.write_bytes(xml_nfe())
            pdf.write_bytes(b'%PDF-1.4\nficticio\n%%EOF')
            nota = DadosNotaFiscal('123', serie='1', placa='ABC1D23', cnpj_empresa='00000000000001',
                                  cpf_cnpj_cliente='00000000000002', caminho_xml=xml, caminho_pdf=pdf)
            nota.origens.update(nbs_direto=True, nbs_documento_validado=True, numero_informado='123',
                                placa_informada='ABC1D23', empresa_cilia={'id_cilia':'teste'},
                                sha256_xml=hashlib.sha256(xml.read_bytes()).hexdigest(),
                                sha256_pdf=hashlib.sha256(pdf.read_bytes()).hexdigest())
            with patch.dict('os.environ', {'PERMITIR_FINALIZACAO':'false','CILIA_MARCAR_CONFERIDAS':'true'}), \
                 patch('pypdf.PdfReader', return_value=leitor), patch.object(self.page, 'wait_for_timeout'):
                codigo, pagina = executar_fluxo_completo(self.context, self.page, dados_nota=nota)
            self.assertIs(pagina,self.page)
            self.assertEqual(codigo,'conferencia_pendencias')
            self.assertEqual(self.page.evaluate('mw:window.acoes'), ['pesquisar','buscar','resultado'])
            self.assertEqual(self.page.evaluate('mw:window.marcas'), 2)
            self.assertEqual(self.page.evaluate('mw:window.baixas'), 0)
            self.assertEqual(self.page.locator('#popup input:checked').count(), 2)
            self.assertEqual(self.page._relatorio_conferencia.selecionadas, ['linha:1','linha:2'])

    @patch('robo_cilia.conferir_pedido', lambda *_, **__: SimpleNamespace(status=APTA))
    def test_main_pesquisa_placa_da_api_e_preserva_cilia(self):
        def conferir_ultima_tela(ultima):
            self.assertEqual(len(self.context.pages), 1)
            self.assertFalse(self.page.is_closed())
            self.assertEqual(self.page.locator(fluxo.PLACA).input_value(), 'ABC1D23')
            self.assertEqual(self.page.evaluate('mw:window.acoes'), ['pesquisar','buscar','resultado'])
            self.assertTrue(self.page.locator('[role=dialog]').is_visible())
            self.assertFalse(self.page.locator('[type=checkbox]').is_checked())
            self.assertEqual(self.page.evaluate('mw:window.baixas'), 0)
            self.assertIs(ultima, self.page)
        with tempfile.TemporaryDirectory() as pasta, patch('sys.argv', ['robo_cilia.py', '--camoufox']), patch('robo_cilia.consultar_nota_terminal', return_value=DadosNotaFiscal('001234', placa='ABC1D23')), patch('robo_cilia.preparar_empresa_nota'), patch('robo_cilia.processar_frete') as frete, patch('robo_cilia.iniciar_camoufox', return_value=(self.context,self.page)), patch('robo_cilia.garantir_sessao', return_value='autenticada'), patch('robo_cilia.aguardar_empresas', return_value=[]), patch('robo_cilia.manter_tela_aberta', side_effect=conferir_ultima_tela) as manter, patch('builtins.input', side_effect=AssertionError('NF já consultada')), patch.object(self.page,'wait_for_timeout'), patch('metricas.ARQUIVO_METRICAS', Path(pasta)/'execucoes.jsonl'):
            self.assertEqual(main(), 0)
            manter.assert_called_once()
            frete.assert_not_called()
    def test_placa_vazia_nao_aciona_resultado(self):
        with patch('builtins.input', return_value=' '), self.assertRaises(fluxo.FalhaEtapa):
            fluxo.pesquisar_placa(self.page, clicar)
        self.assertEqual(self.page.evaluate('mw:window.acoes'), [])

    def test_conference_na_segunda_aba_menu_e_envio_unico(self):
        segunda = self.context.new_page()
        saida = io.StringIO()
        with patch('fluxo_pecas.obter', return_value=('usuario-teste','senha-ficticia')), patch('builtins.input', side_effect=AssertionError('Login nao deve perguntar empresa')), contextlib.redirect_stdout(saida):
            self.assertEqual(fluxo.acessar_conference(segunda, clicar), 'sucesso')
        self.assertEqual(len(self.context.pages), 2)
        self.assertEqual(self.page.url, 'https://sistema.cilia.com.br/base')
        self.assertEqual(segunda.locator(fluxo.LOGIN).input_value(), 'usuario-teste')
        self.assertEqual(segunda.locator(fluxo.SENHA).input_value(), 'senha-ficticia')
        self.assertEqual(segunda.locator(fluxo.EMPRESAS).input_value(), 'b')
        self.assertEqual(segunda.evaluate('mw:window.tabs'), 1)
        self.assertEqual(segunda.evaluate('mw:window.envios'), 1)
        self.assertNotIn('EMPRESAS DISPON?VEIS', saida.getvalue())
        self.assertNotIn('Indisponível', saida.getvalue())
        self.assertNotIn('senha-ficticia', saida.getvalue())
        with self.assertRaises(fluxo.FalhaEtapa):
            fluxo.acessar_conference(segunda, clicar)



class CredenciaisTest(unittest.TestCase):
    def test_arquivo_protegido_nao_contem_senha_em_texto(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta)/'conference.bin'
            salvar('teste', 'senha-ficticia', arquivo)
            dados = arquivo.read_bytes()
            self.assertNotIn(b'senha-ficticia', dados)
            self.assertIn(b'senha-ficticia', transformar(dados, False))


if __name__ == '__main__':
    unittest.main()
