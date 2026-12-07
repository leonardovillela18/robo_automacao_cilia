"""Tooltip novo, tooltip antigo e vínculo por linha em página local."""
import unittest
from decimal import Decimal
from unittest.mock import patch

from playwright.sync_api import Locator, sync_playwright
from cilia_consulta import FalhaEtapa
from tooltip_nota_cilia import interpretar_tooltip,ler_nota_da_linha


class TextoTooltipTest(unittest.TestCase):
    def test_extrai_nf_e_valor_sem_confundir_data(self):
        r=interpretar_tooltip('<b>Nº:</b> 0032769<br>Data: 11/11/2026 - 14:14:17<br>Valor: R$ 246,09')
        self.assertEqual(r.numero,'32769')
        self.assertEqual(r.valor,Decimal('246.09'))

    def test_numeros_de_notas_diferentes_ambiguos(self):
        with self.assertRaises(FalhaEtapa):
            interpretar_tooltip('Nº: 123 NF: 456 Valor: R$ 10,00')

    def test_data_sozinha_nao_e_numero_da_nf(self):
        with self.assertRaises(FalhaEtapa):
            interpretar_tooltip('Data: 11/11/2026 Valor: R$ 10,00')

    def test_valor_malformado_nao_e_ignorado(self):
        with self.assertRaises(FalhaEtapa):
            interpretar_tooltip('Nº: 123 Valor: R$ inválido')


class HoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start();cls.browser=cls.p.chromium.launch(channel='chrome',headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.p.stop()

    def setUp(self):
        self.page=self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_content('''<table><tbody><tr id=a><td></td><td></td><td></td><td></td><td>
            <div><div><div></div><div><div>Peça</div><div><span id=selo style="display:inline-block;width:100px;height:20px">NF de Venda</span></div></div></div></div>
            </td></tr></tbody></table>''')

    def test_hover_revela_tooltip_fora_da_tabela(self):
        self.page.locator('#selo').evaluate('''s=>{s.onmouseenter=()=>{
            const t=document.createElement('div');t.id='tip';t.setAttribute('role','tooltip');
            t.style='position:fixed;left:200px;top:100px';t.textContent='Nº: 123 Data: 11/11/2026 Valor: R$ 25,00';
            document.body.append(t);s.setAttribute('aria-describedby','tip');};
            s.onmouseleave=()=>{document.querySelector('#tip')?.remove();s.removeAttribute('aria-describedby');};}''')
        r=ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500)
        self.assertEqual(r.numero,'123')
        self.assertEqual(r.valor,Decimal('25.00'))

    def test_usa_gatilho_element_plus_do_selo_de_venda(self):
        self.page.locator('#selo').evaluate("""selo => {
            selo.parentElement.className = 'invoice-status';
            selo.className = 'invoice-status__text--sale el-tooltip__trigger el-tooltip__trigger';
            selo.closest('tr').cells[1].textContent = 'NF de Venda';
            selo.onmouseenter = () => {
                const cartao = document.createElement('div');
                cartao.id = 'nota-associada';
                cartao.className = 'el-popper';
                cartao.setAttribute('role', 'tooltip');
                cartao.innerHTML = '<div>Nº: 855527</div><div>Data: 26/11/2026 - 11:41:28</div>' +
                    '<div>Valor: R$ 146,76</div>';
                document.body.append(cartao);
                selo.setAttribute('aria-describedby', cartao.id);
            };
        }""")
        leitura = ler_nota_da_linha(self.page, self.page.locator('#a'))
        self.assertEqual(leitura.numero, '855527')
        self.assertEqual(leitura.valor, Decimal('146.76'))

    def test_le_span_da_nf_vinculado_a_conteiner_sem_caixa(self):
        self.page.locator('#selo').evaluate("""selo => {
            selo.onmouseenter = () => {
                const cartao = document.createElement('div');
                cartao.id = 'el-id-4017-59';
                cartao.style.display = 'contents';
                cartao.innerHTML = '<span>Nº: 855527</span>';
                document.body.append(cartao);
                selo.setAttribute('aria-describedby', cartao.id);
            };
        }""")
        leitura = ler_nota_da_linha(self.page, self.page.locator('#a'))
        self.assertEqual(leitura.numero, '855527')

    def test_tooltip_antigo_nao_e_usado_para_outro_selo(self):
        self.page.evaluate('''()=>{const t=document.createElement('div');t.setAttribute('role','tooltip');
            t.textContent='Nº: 123 Valor: R$ 25,00';document.body.append(t);}''')
        with self.assertRaises(FalhaEtapa):
            ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500)

    def test_cartao_que_some_apos_hover_exige_vinculo_novo_e_exclusivo(self):
        self.page.locator('#selo').evaluate("""selo => {
            const cartao = document.createElement('div');
            cartao.id = 'nf-transitoria';
            cartao.hidden = true;
            cartao.innerHTML = '<span>Nº: 32255</span>';
            document.body.append(cartao);
            selo.onmouseenter = () => selo.setAttribute('aria-describedby', cartao.id);
        }""")
        linha = self.page.locator('#a')
        self.assertEqual(ler_nota_da_linha(self.page, linha, timeout_ms=350).numero, '32255')
        with self.assertRaises(FalhaEtapa):
            ler_nota_da_linha(self.page, linha, timeout_ms=350)

    def test_aguarda_hover_manual_e_le_numero_do_cartao_vinculado(self):
        self.page._interacoes_visiveis = True

        def mostrar_cartao():
            self.page.locator('#selo').evaluate("""selo => {
                selo.onmouseenter = () => {
                    const cartao = document.createElement('div');
                    cartao.id = 'cartao-manual';
                    cartao.innerHTML = '<span>Nº: 855527</span><span>Valor: R$ —</span>';
                    document.body.append(cartao);
                    selo.setAttribute('aria-describedby', cartao.id);
                };
                setTimeout(() => selo.dispatchEvent(new MouseEvent('mouseenter')), 100);
            }""")

        with patch.object(Locator, 'hover'), patch.object(self.page, 'bring_to_front', side_effect=mostrar_cartao):
            leitura = ler_nota_da_linha(self.page, self.page.locator('#a'), timeout_ms=100)
        self.assertEqual(leitura.numero, '855527')
        self.assertIsNone(leitura.valor)

    def test_cartao_sem_role_ja_aberto_nao_confirma_nf(self):
        self.page.locator('#selo').evaluate("""selo => {
            const caixa = selo.getBoundingClientRect();
            const cartao = document.createElement('div');
            cartao.style.cssText = 'position:fixed;width:170px';
            cartao.style.left = caixa.left + 'px';
            cartao.style.top = (caixa.bottom + 5) + 'px';
            cartao.innerHTML = '<div>Nº: 855487</div><div>Data: 26/11/2026 - 12:04:58</div>' +
                '<div>Valor: R$ 195,96</div>';
            document.body.append(cartao);
        }""")
        with self.assertRaises(FalhaEtapa):
            ler_nota_da_linha(self.page, self.page.locator('#a'), timeout_ms=1200)

    def test_hover_sem_aria_associa_apenas_tooltip_novo(self):
        self.page.locator('#selo').evaluate('''s=>{s.onmouseenter=()=>{
            const t=document.createElement('div');t.id='novo';t.className='tooltip';
            t.textContent='Nº: 123 Valor: R$ 25,00';document.body.append(t);};
            s.onmouseleave=()=>document.querySelector('#novo')?.remove();}''')
        self.assertEqual(ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500).numero,'123')

    def test_title_pertence_a_linha_atual(self):
        self.page.locator('#selo').evaluate("s=>s.setAttribute('title','Nº: 456 Valor: R$ 5,00')")
        self.assertEqual(ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500).numero,'456')

    def test_element_plus_tres_cards_com_conteudo_atrasado_e_rolagem(self):
        self.page.locator('#a').evaluate('''r=>{
            for(let i=1;i<3;i++){const n=r.cloneNode(true);n.id='linha'+i;r.parentNode.append(n);}
            const host=document.createElement('div');host.id='el-popper-container-8095';document.body.append(host);
            document.querySelectorAll('tr').forEach((r,i)=>{
                r.style.height='750px';const s=r.querySelector('span');s.removeAttribute('id');
                const tip=document.createElement('div');tip.id='el-id-8095-'+i;
                tip.className='el-popper is-dark';tip.setAttribute('role','tooltip');
                tip.setAttribute('aria-hidden','true');tip.style='position:fixed;top:20px;left:300px';
                host.append(tip);s.setAttribute('aria-describedby',tip.id);
                s.onmouseenter=()=>{tip.setAttribute('aria-hidden','false');
                    tip.setAttribute('data-popper-reference-hidden','false');tip.textContent='Carregando';
                    s.timer=setTimeout(()=>tip.innerHTML='<div style="display:flex;flex-direction:column">'+
                        '<span>Nº: '+(32769+i)+'</span><span>Data: 11/11/2026 - 14:14:17</span>'+
                        '<span>Valor: R$&nbsp;246,09</span></div><span class="el-popper__arrow"></span>',150);};
                s.onmouseleave=()=>{clearTimeout(s.timer);tip.setAttribute('aria-hidden','true');};
            });}''')
        numeros=[]
        for linha in self.page.locator('tr').all():
            leitura=ler_nota_da_linha(self.page,linha,timeout_ms=2500)
            numeros.append(leitura.numero)
            self.assertEqual(leitura.valor,Decimal('246.09'))
        self.assertEqual(numeros,['32769','32770','32771'])

    def test_popper_com_referencia_oculta_nao_e_lido(self):
        self.page.locator('#selo').evaluate('''s=>{s.onmouseenter=()=>{
            const t=document.createElement('div');t.setAttribute('role','tooltip');
            t.setAttribute('data-popper-reference-hidden','true');t.textContent='Nº: 123 Valor: R$ 25,00';
            document.body.append(t);};}''')
        with self.assertRaises(FalhaEtapa):
            ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500)

    def test_hover_percorre_duas_linhas_sem_reusar_nf(self):
        self.page.locator('#a').evaluate('''r=>{const outro=r.cloneNode(true);outro.id='b';
            outro.querySelector('span').id='segundo';r.after(outro);
            document.querySelectorAll('span').forEach((s,i)=>{
                s.onmouseenter=()=>{const t=document.createElement('div');t.id='ativo';
                    t.setAttribute('role','tooltip');t.style='position:fixed;left:300px;top:100px';
                    t.textContent='Nº: '+(i?456:123)+' Valor: R$ 25,00';document.body.append(t);};
                s.onmouseleave=()=>document.querySelector('#ativo')?.remove();});}''')
        self.assertEqual(ler_nota_da_linha(self.page,self.page.locator('#a'),timeout_ms=2500).numero,'123')
        self.assertEqual(ler_nota_da_linha(self.page,self.page.locator('#b'),timeout_ms=2500).numero,'456')
