"""Campo de placa com layout variável e diagnóstico sem valores sensíveis."""
import unittest
from playwright.sync_api import sync_playwright
from cilia_consulta import (FalhaEtapa,SeletoresCilia,PLACA,BUSCAR,
                            _aguardar_campo_placa,_aguardar_buscar)
from test_fluxo_pecas import criar
import xml.etree.ElementTree as ET


class CampoPlacaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start()
        cls.browser=cls.p.chromium.launch(channel='chrome',headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.p.stop()

    def setUp(self):
        self.page=self.browser.new_page();self.addCleanup(self.page.close)
        self.s=SeletoresCilia(timeout_controles_ms=2500)

    def test_xpath_div5_e_buscar_no_mesmo_formulario(self):
        root=ET.Element('html')
        criar(root,PLACA.replace('/div[4]','/div[5]',1),id='placa')
        criar(root,BUSCAR.replace('/div[4]','/div[5]',1),id='buscar',type='button').text='Buscar'
        self.page.set_content(ET.tostring(root,encoding='unicode',method='html'))
        campo=_aguardar_campo_placa(self.page,self.s)
        self.assertEqual(campo.get_attribute('id'),'placa')
        botao=_aguardar_buscar(self.page,self.s,campo)
        self.assertTrue(botao.evaluate('(b,c)=>b.form===c.form',campo.element_handle()))

    def test_rotulo_expresso_e_formulario_sem_xpath_antigo(self):
        self.page.set_content('<input placeholder="Sinistro"><form><input aria-label="Placa do veículo" id=placa><button>Buscar</button></form>')
        campo=_aguardar_campo_placa(self.page,self.s)
        self.assertEqual(campo.get_attribute('id'),'placa')
        self.assertEqual(_aguardar_buscar(self.page,self.s,campo).inner_text(),'Buscar')

    def test_aguarda_renderizacao_do_campo(self):
        self.page.set_content('<form id=f></form><script>setTimeout(()=>f.innerHTML=\'<input placeholder="Placa" id="placa">\',200)</script>')
        self.assertEqual(_aguardar_campo_placa(self.page,self.s).get_attribute('id'),'placa')

    def test_html_real_placa_e_lupa_limitada_ao_formulario(self):
        self.page.set_content('''<button id=abrir><i data-name="search"></i></button>
            <form><input class="el-input__inner" maxlength="8" type="text" autocomplete="off"
            tabindex="0" placeholder="Placa" id="el-id-9190-15">
            <button id=enviar><i class="material-icons-outlined icon material-icons-round"
            role="img" aria-hidden="true" data-name="search" data-testid="md-icon"></i></button></form>''')
        campo=_aguardar_campo_placa(self.page,self.s)
        self.assertEqual(_aguardar_buscar(self.page,self.s,campo).get_attribute('id'),'enviar')

    def test_dois_campos_visiveis_bloqueiam(self):
        self.page.set_content('<input placeholder="Placa"><input aria-label="Placa">')
        with self.assertRaisesRegex(FalhaEtapa,'Mais de um campo'):
            _aguardar_campo_placa(self.page,self.s)

    def test_campo_oculto_nao_bloqueia_campo_visivel_rotulado(self):
        self.page.set_content('<input placeholder="Placa" hidden><form><input aria-label="Placa" id=p></form>')
        self.assertEqual(_aguardar_campo_placa(self.page,self.s).get_attribute('id'),'p')

    def test_diagnostico_campo_oculto_omite_valor(self):
        self.page.set_content('<input id=campo value="DADO-PRIVADO" style="display:none">')
        self.s.placa='#campo';self.s.timeout_controles_ms=200
        with self.assertRaises(FalhaEtapa) as ctx:_aguardar_campo_placa(self.page,self.s)
        self.assertIn('1 elemento(s), 0 visível(is)',str(ctx.exception))
        self.assertNotIn('DADO-PRIVADO',str(ctx.exception))
