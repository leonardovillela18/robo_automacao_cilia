"""Estrutura do HTML recebido, com documentos e hover fictícios, sem rede."""
import contextlib
import hashlib
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright
from cilia_consulta import SeletoresCilia, _tabelas_pecas, pesquisar_placa
from notas_conference import DadosNotaFiscal
from selecao_valores_pdf import comparar_e_selecionar_valores

ITENS=[('682005RA0A','PAINEL PRINCIPAL','3166.01'),
       ('K85815RA0A','SENSOR FRONTAL DO AIR BAG','3914.26'),
       ('F20315RLCH','REFORÇO DO PARACHOQUE DIANT','1265.09'),
       ('868855RA8C','CINTO DE SEGURANÇA DIANTEIRO ESQ','767.96')]


def html_estrutura():
    titulos=['','Status','Qtd','Código da peça','Item','Preço','']
    header=''.join('<th><div class=cell>'+t+'<span class=caret-wrapper><i class=sort-caret></i></span></div></th>' for t in titulos)
    rows=[]
    for codigo,desc,valor in ITENS:
        moeda=f'{Decimal(valor):,.2f}'.replace(',','x').replace('.',',').replace('x','.')
        rows.append(f'''<tr class=el-table__row>
            <td><div class=cell><label class=el-checkbox><span class=el-checkbox__input>
            <input type=checkbox class=el-checkbox__original><span class=el-checkbox__inner style="display:inline-block;width:15px;height:15px;border:1px solid"></span>
            </span></label></div></td><td><div>Em transporte</div></td><td><span>1</span></td>
            <td><div class=cell><span class=highlight-value>{codigo}</span></div></td>
            <td><div class=cell><div style="display:flex"><div class=piece-image></div>
            <div class=orders-order-action-modal-piece-table__piece-name><div class=highlight-value>{desc}</div>
            <div class=invoice-status><span class=invoice-status__text--sale data-moeda="{moeda}">NF de Venda</span></div></div></div></div></td>
            <td><div class=cell><div><div class=highlight-value>R$&nbsp;{moeda}</div></div></div></td><td></td></tr>''')
    return f'''<div role=dialog id=cont><div class=orders-status-select>
        <div class=el-select><div class=el-select__wrapper><div class=el-select__selection>
        <div class=el-select__placeholder><span>Enviando sem atraso</span></div></div></div></div>
        <span class=orders-status-select__badge>4</span></div>
        <form><div class=el-table><div class=el-table__inner-wrapper>
        <div class=el-table__header-wrapper><table class=el-table__header><thead><tr>{header}</tr></thead></table></div>
        <div class=el-table__body-wrapper><div class=el-scrollbar><div class=el-scrollbar__wrap>
        <div class=el-scrollbar__view><table id=bodytable class=el-table__body><tbody>{''.join(rows)}</tbody></table>
        </div></div></div></div></div></div></form>
        <div class=orders-order-action-modal-order-footer><button id=entregar disabled>Marcar como entregue</button></div></div>
        <script>window.entregas=0;document.querySelector('#entregar').onclick=()=>window.entregas++;
        document.querySelectorAll('input[type=checkbox]').forEach(c=>c.onchange=()=>{{
            document.querySelector('#entregar').disabled=[...document.querySelectorAll('input[type=checkbox]')].some(c=>!c.checked);}});
        document.querySelectorAll('.invoice-status__text--sale').forEach(s=>{{
            s.onmouseenter=()=>{{const tip=document.createElement('div');tip.id='nf-ativo';tip.setAttribute('role','tooltip');
                tip.style='position:fixed;left:850px;top:10px';tip.textContent='Nº: '+(s.dataset.nf||'145052')+' Valor: R$ 9.113,32';
                document.body.append(tip);s.setAttribute('aria-describedby',tip.id);}};
            s.onmouseleave=()=>{{document.querySelector('#nf-ativo')?.remove();s.removeAttribute('aria-describedby');}};}});
        </script>'''


class TabelaRealEstruturaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start();cls.browser=cls.p.chromium.launch(channel='chrome',headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.p.stop()

    def setUp(self):
        self.page=self.browser.new_page(viewport={'width':1200,'height':900});self.addCleanup(self.page.close)
        self.page.set_content(html_estrutura())
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        xml=Path(self.tmp.name)/'nf.xml';pdf=Path(self.tmp.name)/'nf.pdf'
        # Todos os valores/identificadores de documento são fixtures, não retornos de API.
        produtos=''.join(f'<det nItem="{i}"><prod><cProd>{c}</cProd><xProd>Item teste</xProd><qCom>1</qCom><vUnCom>{v}</vUnCom><vProd>{v}</vProd></prod></det>' for i,(c,_,v) in enumerate(ITENS,1))
        xml.write_text('<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe><ide><nNF>145052</nNF><serie>1</serie></ide><emit><CNPJ>00000000000001</CNPJ></emit><dest><CNPJ>00000000000002</CNPJ></dest>'+produtos+'</infNFe></NFe>',encoding='utf-8')
        pdf.write_bytes(b'%PDF-1.4\nficticio\n%%EOF')
        self.nota=DadosNotaFiscal('145052',serie='1',placa='ABC1234',cnpj_empresa='00000000000001',cpf_cnpj_cliente='00000000000002',caminho_xml=xml,caminho_pdf=pdf)
        self.nota.origens.update(nbs_documento_validado=True,empresa_cilia={'id_cilia':'teste'},sha256_xml=hashlib.sha256(xml.read_bytes()).hexdigest(),sha256_pdf=hashlib.sha256(pdf.read_bytes()).hexdigest())
        self.page._processo_cilia_confirmado={'placa':'ABC1234'}
        self.page._popup_pecas_elemento=self.page.locator('#cont').element_handle()
        self.page._tabela_pecas_elemento=self.page.locator('#bodytable').element_handle()
        self.s=SeletoresCilia(conteiner_pecas='#cont',tabela_pecas='#bodytable')
        # PDF em ordem diferente da tabela; a associação deve ser por código+valor.
        header=f'{"COD PRODUTO":20}{"DESCRICAO":35}{"Qtde":12}{"Vlr Unit.":15}{"Desc.":12}{"Vlr. Total":15}'
        rows=[]
        for c,_,v in reversed(ITENS):
            moeda=v.replace('.',',');rows.append(f'{c:20}{"Descrição teste":35}{"1,0000":12}{moeda:15}{"0,00":12}{moeda:15}')
        self.leitor=MagicMock();self.leitor.pages=[MagicMock()]
        self.leitor.pages[0].extract_text.return_value='DADOS DOS PRODUTOS/SERVICOS\n'+header+'\n'+'\n'.join(rows)+'\nDADOS ADICIONAIS'

    def comparar(self):
        with patch.dict('os.environ',{'PERMITIR_FINALIZACAO':'false','CILIA_MARCAR_CONFERIDAS':'true'}),patch('pypdf.PdfReader',return_value=self.leitor),contextlib.redirect_stdout(io.StringIO()) as out:
            r=comparar_e_selecionar_valores(self.page,self.nota,seletores=self.s,permitir_entrega=True)
        self.assertEqual(self.page.evaluate('window.entregas'),0)
        return r,out.getvalue()

    def test_quatro_pecas_cabecalho_separado_badge_e_checkbox(self):
        self.s = SeletoresCilia()
        tabelas = _tabelas_pecas(self.page.locator('#cont'), self.s)
        self.assertEqual([t.get_attribute('id') for t in tabelas], ['bodytable'])
        r,texto=self.comparar()
        self.assertEqual(r.total_cilia,4)
        self.assertEqual(r.selecionadas,['linha:1','linha:2','linha:3','linha:4'])
        self.assertIn('Total informado pelo portal: 4',texto)
        self.assertEqual(self.page.locator('input:checked').count(),4)
        self.assertTrue(self.page.locator('#entregar').is_enabled())
        self.assertEqual(self.page._validar_entrega_conferida(),4)

    def test_dois_corpos_no_popup_continuam_ambiguos(self):
        self.page.locator('#bodytable').evaluate('''t => {
            const copia = t.cloneNode(true);
            copia.id = 'segundo-corpo';
            t.after(copia);
        }''')
        tabelas = _tabelas_pecas(self.page.locator('#cont'), SeletoresCilia())
        self.assertEqual([t.get_attribute('id') for t in tabelas], ['bodytable', 'segundo-corpo'])

    def test_pesquisa_pedidos_por_data_ate_encontrar_todas_as_pecas(self):
        self.page.set_content("""<form><input placeholder="Placa">
            <button type="button" onclick="document.querySelector('#resultados').hidden=false">Buscar</button></form>
            <div id="resultados" aria-busy="false" hidden>
                <a href="https://cilia.test/pedido/1" target="_blank"><span>Abrir</span><p>Placa: ABC1234</p><p>Pedido: 1</p><p>Data do pedido: 28/11/2026</p></a>
                <a href="https://cilia.test/pedido/2" target="_blank"><span>Abrir</span><p>Placa: ABC1234</p><p>Pedido: 2</p><p>02/12/2026 09:00</p></a>
                <a href="https://cilia.test/pedido/3" target="_blank"><span>Abrir</span><p>Placa: ABC1234</p><p>Pedido: 3</p><p>Data do pedido: 02/12/2026 às 10:00</p></a>
            </div>""")
        pedidos = []

        def abrir_pedido(rota):
            numero = rota.request.url.rsplit('/', 1)[1]
            pedidos.append(numero)
            status = 'NF Anexada' if numero == '3' else 'Em transporte'
            itens = ITENS[:1] if numero == '3' else ITENS
            linhas = ''.join(f"""
                <tr><td><button class="orders-order-table-pieces__status"
                    onclick="document.querySelector('[role=dialog]').hidden=false">
                    <span class="el-tag__content">{status}</span>
                </button></td><td></td><td>{codigo}</td><td></td><td></td>
                <td>R$ {valor.replace('.', ',')}</td></tr>""" for codigo, _, valor in itens)
            rota.fulfill(content_type='text/html; charset=utf-8', body=f"""
                <table data-testid="orders-order-table-pieces"><tbody>{linhas}</tbody></table>
                <div role="dialog" hidden><table><tbody><tr><td>Peça fictícia</td></tr></tbody></table></div>""")

        self.page.context.route('https://cilia.test/pedido/*', abrir_pedido)
        self.nota.origens['nbs_direto'] = True
        seletores = SeletoresCilia(lista_resultados='#resultados', cartao=':scope > a',
                                  abrir_resultado='span')
        inspecionados = []
        iniciados = []

        def preparar(aba):
            iniciados.append(aba._processo_cilia_confirmado['identificador_pedido'])
            return True

        def aceitar(aba):
            numero = aba._processo_cilia_confirmado['identificador_pedido']
            inspecionados.append(numero)
            return numero == '2'

        with patch('pypdf.PdfReader', return_value=self.leitor):
            registro = pesquisar_placa(self.page, lambda _, alvo: alvo.click(),
                                       dados_nota=self.nota, seletores=seletores, aceitar_pedido=aceitar,
                                       preparar_pedido=preparar)
        self.assertEqual(pedidos, ['3', '2'])
        self.assertEqual(iniciados, [])
        self.assertEqual(inspecionados, ['2'])
        self.assertEqual(registro['identificador_pedido'], '2')
        detalhes = self.page._aba_processo_cilia
        self.assertEqual(self.page.context.pages, [self.page, detalhes])
        self.assertTrue(detalhes.get_by_role('dialog').is_visible())

    def test_pedido_com_um_dos_quatro_itens_nao_marca_checkbox(self):
        self.page.locator('#bodytable tbody tr').evaluate_all('linhas=>linhas.slice(1).forEach(l=>l.remove())')
        self.page.locator('.orders-status-select__badge').evaluate("e=>e.textContent='1'")
        with patch.dict('os.environ', {'PERMITIR_FINALIZACAO':'false','CILIA_MARCAR_CONFERIDAS':'true'}), \
             patch('pypdf.PdfReader', return_value=self.leitor), contextlib.redirect_stdout(io.StringIO()):
            relatorio = comparar_e_selecionar_valores(self.page, self.nota, seletores=self.s,
                                                      permitir_entrega=True, exigir_nf_completa=True)
        self.assertEqual((relatorio.total_cilia, relatorio.total_nf), (1, 4))
        self.assertIs(relatorio.nf_completa, False)
        self.assertEqual(self.page.locator('input:checked').count(), 0)

    def test_preco_divergente_nao_marca_linha_nem_libera_entrega(self):
        self.page.locator('#bodytable tbody tr').nth(1).locator('td').nth(5).evaluate("e=>e.textContent='R$ 3.914,25'")
        r,_=self.comparar()
        self.assertEqual(len(r.selecionadas),3)
        self.assertFalse(self.page.locator('#bodytable tbody tr').nth(1).locator('input').is_checked())
        self.assertIsNone(self.page._validar_entrega_conferida)

    def test_cards_lidos_uma_vez_e_entrega_sem_novo_hover(self):
        self.page.locator('.invoice-status__text--sale').evaluate_all('''selos=>selos.forEach(s=>{
            const abrir=s.onmouseenter;s.entradas=0;
            s.onmouseenter=()=>{s.entradas++;if(s.entradas===1)abrir();};
        })''')
        r,_=self.comparar()
        self.assertFalse(r.pendencias)
        self.assertEqual(len(r.selecionadas),4)
        self.assertEqual(self.page._validar_entrega_conferida(),4)
        self.assertEqual(self.page._validar_entrega_conferida(hover=False),4)
        self.assertEqual(self.page.locator('.invoice-status__text--sale').evaluate_all('(ss)=>ss.map(s=>s.entradas)'),[1,1,1,1])
