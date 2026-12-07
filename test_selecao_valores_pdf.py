"""Valores líquidos, rolagem e seleção em DOM/PDF fictícios."""
import contextlib
import hashlib
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright
from cilia_consulta import FalhaEtapa, SeletoresCilia
from notas_conference import DadosNotaFiscal, ProdutoNota
from selecao_valores_pdf import ValorPDF, extrair_valores_pdf, comparar_e_selecionar_valores, normalizar_codigo
from test_conference_api import xml_nfe
from test_selecao_codigos_pdf import linha


def texto_pdf(totais=('25,00','5,00'), descontos=None):
    header=''.join(f'{s:<{n}}' for s,n in [('COD PRODUTO',20),('DESCRICAO',35),('Qtde',12),
        ('Vlr Unit.',15),('Desc.',12),('Vlr. Total',15),('B. Icms',12)])
    rows=[]
    for i,total in enumerate(totais):
        rows.append(''.join(f'{s:<{n}}' for s,n in [(f'P{i+1}',20),('Nome no PDF',35),
            ('1,0000',12),('50,00',15),((descontos or ['0,00']*len(totais))[i],12),(total,15),(total,12)]))
    return 'DADOS DOS PRODUTOS / SERVIÇOS\n'+header+'\n'+'\n'.join(rows)+'\nDADOS ADICIONAIS\n999,99'


def linha_preco(codigo,valor,nf='123'):
    return linha(codigo).replace('R$ 100,00','R$ '+valor).replace(
        f'<div>Descrição {codigo}</div>',
        f'<div>Descrição {codigo}</div><div><span title="Nº: {nf}; Valor: R$ {valor}">NF de Venda</span></div>')


class ValoresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start()
        cls.browser=cls.p.chromium.launch(channel='chrome',headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.p.stop()

    def setUp(self):
        self.context=self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page=self.context.new_page()
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        xml=Path(self.tmp.name)/'nota.xml';xml.write_bytes(xml_nfe())
        self.nota=DadosNotaFiscal('123',serie='1',placa='ABC1234',cnpj_empresa='00000000000001',
            cpf_cnpj_cliente='00000000000002',caminho_xml=xml)
        self.nota.origens.update(nbs_documento_validado=True,empresa_cilia={'id_cilia':'ficticio'},
                                sha256_xml=hashlib.sha256(xml.read_bytes()).hexdigest())
        self.seletores=SeletoresCilia(conteiner_pecas='#cont',tabela_pecas='#pecas')
        self.abrir([('A','25,00'),('B','5,00')])

    def abrir(self,itens,total=None):
        total=len(itens) if total is None else total
        self.page.set_content(f'''<div role=dialog><button>Nota Fiscal Anexada <span>{total}</span></button>
            <div id=cont style="max-height:120px;overflow-y:auto"><table id=pecas>
            <thead><tr><th></th><th>Status</th><th>Qtd</th><th>Código</th><th>Item</th><th>Preço</th></tr></thead>
            <tbody>{''.join(linha_preco(c,v) for c,v in itens)}</tbody></table></div>
            <button onclick="window.entregas++">Iniciar entrega</button></div>
            <script>window.entregas=0;window.marcas=0;</script>''')
        self.page._processo_cilia_confirmado={'placa':'ABC1234'}
        self.page._popup_pecas_elemento=self.page.locator('[role=dialog]').element_handle()
        self.page._tabela_pecas_elemento=self.page.locator('#pecas').element_handle()

    def comparar(self,valores=None,extrair=None,habilitada=True):
        valores=valores if valores is not None else [ValorPDF(1,1,'Nome diferente',Decimal('25.00'),'A'),
                                                    ValorPDF(1,2,'Outro nome',Decimal('5.00'),'B')]
        with patch.dict('os.environ',{'PERMITIR_FINALIZACAO':'false','CILIA_MARCAR_CONFERIDAS':str(habilitada).lower()}), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            r=comparar_e_selecionar_valores(self.page,self.nota,seletores=self.seletores,
                                           extrair_pdf=extrair or (lambda *args:valores))
        self.assertEqual(self.page.evaluate('window.entregas'),0)
        return r,saida.getvalue()

    def test_marca_codigo_valor_iguais_mesmo_com_descricao_diferente(self):
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])
        self.assertIn('CÓDIGO NORMALIZADO E VALOR LÍQUIDO IGUAIS',texto)
        self.assertEqual(self.page.locator('input:checked').count(),2)

    def test_nf_anexada_marca_selo_fora_do_xpath_com_nf_explicita(self):
        self.page.get_by_text('NF de Venda', exact=True).first.evaluate("""selo => {
            const linha = selo.closest('tr');
            linha.cells[1].innerHTML = '<strong>Nota Fiscal de Venda: 000123</strong>';
            selo.remove();
        }""")
        r, _ = self.comparar()
        self.assertEqual(r.selecionadas, ['linha:1', 'linha:2'])
        self.assertEqual(self.page.locator('input:checked').count(), 2)

    def test_nf_anexada_le_tooltip_de_selo_movido_na_linha(self):
        self.page.get_by_text('NF de Venda', exact=True).first.evaluate("""selo => {
            const linha = selo.closest('tr');
            linha.cells[1].append(selo);
            selo.setAttribute('aria-describedby', 'nota-venda');
            selo.removeAttribute('title');
            selo.onmouseenter = () => {
                const dica = document.createElement('div');
                dica.id = 'nota-venda';
                dica.setAttribute('role', 'tooltip');
                dica.textContent = 'NF de Venda: 123';
                document.body.append(dica);
            };
            selo.onmouseleave = () => document.getElementById('nota-venda')?.remove();
        }""")
        r, _ = self.comparar()
        self.assertEqual(r.selecionadas, ['linha:1', 'linha:2'])

    def test_em_transporte_marca_com_cartao_azul_sem_papel_de_tooltip(self):
        self.abrir([('100261844', '146,76')])
        self.page.locator('[role=dialog] > button').first.evaluate("e => e.innerHTML = 'Enviando sem atraso <span>1</span>'")
        self.nota.numero = '855527'
        xml = xml_nfe(numero=self.nota.numero)
        self.nota.caminho_xml.write_bytes(xml)
        self.nota.origens['sha256_xml'] = hashlib.sha256(xml).hexdigest()
        self.page.get_by_text('NF de Venda', exact=True).evaluate("""selo => {
            selo.removeAttribute('title');
            selo.onmouseenter = () => {
                const caixa = selo.getBoundingClientRect();
                const cartao = document.createElement('div');
                cartao.id = 'cartao-azul';
                cartao.style.cssText = 'position:fixed;z-index:10;background:#19b8f4';
                cartao.style.left = (caixa.left - 10) + 'px';
                cartao.style.top = (caixa.bottom + 38) + 'px';
                cartao.innerHTML = '<div>N<sup>º</sup>: 855527</div><div>Data: 26/11/2026 - 11:41:28</div>' +
                    '<div>Valor: R$ 146,76</div>';
                document.body.append(cartao);
            };
            selo.onmouseleave = () => document.getElementById('cartao-azul')?.remove();
        }""")
        r, saida = self.comparar([ValorPDF(1, 4, 'MOLDURA PARALAM', Decimal('146.76'), '100261844')])
        self.assertEqual(r.selecionadas, ['linha:1'], saida)
        self.assertEqual(self.page.locator('input:checked').count(), 1)

    def test_codigos_com_espacos_barras_e_pontuacao_normalizados(self):
        self.abrir([('a /-','25,00'),('b. _','5,00')])
        valores=[ValorPDF(1,1,'PDF A',Decimal('25.00'),' A/'),ValorPDF(1,2,'PDF B',Decimal('5.00'),'b-')]
        r,texto=self.comparar(valores)
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])
        self.assertIn('Linha 1: A |',texto)

    def test_preco_igual_com_codigo_diferente_nao_marca(self):
        self.abrir([('OUTRO','25,00'),('B','5,00')])
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:2'])

    def test_precos_iguais_codigos_distintos_podem_ser_associados(self):
        self.abrir([('A','25,00'),('B','25,00')])
        valores=[ValorPDF(1,1,'A',Decimal('25.00'),'A'),ValorPDF(1,2,'B',Decimal('25.00'),'B')]
        r,_=self.comparar(valores)
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])

    def test_codigo_ausente_no_pdf_nao_marca(self):
        r,_=self.comparar([ValorPDF(1,1,'Descrição não é código',Decimal('25.00'))])
        self.assertEqual(r.selecionadas,[])

    def test_contador_colado_ao_rotulo_e_ocultos_ignorados(self):
        self.page.locator('[role=dialog] > button').first.evaluate("e=>e.innerHTML='Enviando sem atraso<span>2</span>'")
        self.page.locator('[role=dialog]').evaluate("e=>e.insertAdjacentHTML('beforeend','<button style=\"display:none\">Nota Fiscal Anexada 99</button>')")
        r,_=self.comparar()
        self.assertEqual(r.total_cilia,2)
        self.assertEqual(len(r.selecionadas),2)

    def test_contador_ausente_preserva_bloqueio_e_diagnostica(self):
        self.page.locator('[role=dialog] > button').first.evaluate("e=>e.textContent='Sem contador'")
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertIn('outerHTML do botão de status',texto)

    def test_enviando_com_atraso_confere_marca_e_libera_entrega(self):
        self.page.locator('[role=dialog] > button').first.evaluate("""e => e.outerHTML =
            '<div class="orders-status-select"><div class="el-select__placeholder">' +
            '<span>Enviando com atraso</span></div><span class="orders-status-select__badge">2</span></div>'""")
        relatorio = self.conferir_para_entrega()
        self.assertEqual(relatorio.selecionadas, ['linha:1', 'linha:2'])
        self.assertEqual(self.page._validar_entrega_conferida(), 2)

    def status_sem_contador(self):
        self.page.locator('[role=dialog] > button').first.evaluate('''e=>e.outerHTML=
            '<div class="el-select__wrapper el-tooltip__trigger"><div class="el-select__selection">'+
            '<div class="el-select__selected-item el-select__placeholder"><span>Enviando sem atraso</span></div></div></div>' ''')
        self.seletores.estabilidade_resultados_ms=100

    def test_status_real_sem_numero_le_todas_linhas_estaveis(self):
        self.status_sem_contador()
        r,texto=self.comparar()
        self.assertTrue(r.leitura_completa)
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])
        self.assertIn('Status sem contador',texto)

    def test_sem_contador_codigos_normalizados_liberam_preparacao(self):
        self.abrir([('a /','25,00'),('b-','5,00')])
        self.status_sem_contador()
        r=self.conferir_para_entrega()
        self.assertEqual(len(r.selecionadas),2)
        self.assertTrue(callable(self.page._validar_entrega_conferida))
        self.assertEqual(self.page._validar_entrega_conferida(),2)

    def test_cabecalho_separado_da_tabela_com_icones_de_ordenacao(self):
        self.status_sem_contador()
        self.page.locator('#pecas').evaluate('''t=>{
            const header=document.createElement('table');header.append(t.querySelector('thead'));
            header.querySelector('th:nth-child(6)').innerHTML='Preço<i aria-hidden="true">arrow_upward</i>';
            t.before(header);}''')
        r,texto=self.comparar()
        self.assertEqual(r.total_cilia,2)
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])
        self.assertIn('A | Descrição A | líquido=R$ 25,00',texto)

    def test_cabecalho_nao_lido_relata_codigos_sem_marcar(self):
        self.page.locator('#pecas thead').evaluate('e=>e.remove()')
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertEqual(r.total_cilia,2)
        self.assertIn('código=A',texto)
        self.assertIn('Cabeçalhos lidos: nenhum',texto)

    def test_cabecalhos_com_precos_em_colunas_contraditorias_bloqueiam(self):
        self.page.locator('#cont').evaluate('''c=>c.insertAdjacentHTML('afterbegin',
            '<table><thead><tr><th></th><th>Status</th><th>Qtd</th><th>Código</th><th>Item</th><th>Outro</th><th>Preço</th></tr></thead></table>')''')
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertIn('não identificada de forma única',texto)

    def test_sem_contador_aguarda_itens_carregados_na_rolagem(self):
        self.abrir([('A','25,00')])
        self.status_sem_contador()
        self.page.locator('#cont').evaluate('''(c,h)=>{c.style.height='100px';
            c.insertAdjacentHTML('beforeend','<div style="height:500px"></div>');
            c.addEventListener('scroll',()=>{if(!c.dataset.carregado){c.dataset.carregado='1';
                c.querySelector('tbody').insertAdjacentHTML('beforeend',h);}});}''',linha_preco('B','5,00'))
        r,_=self.comparar()
        self.assertEqual(r.total_cilia,2)
        self.assertEqual(len(r.selecionadas),2)

    def test_sem_contador_paginacao_bloqueia(self):
        self.status_sem_contador()
        self.page.locator('#cont').evaluate("e=>e.insertAdjacentHTML('beforeend','<div class=el-pagination>Próxima página</div>')")
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertIn('paginação',texto)

    def test_sem_contador_virtualizacao_reciclando_linha_bloqueia(self):
        self.abrir([('A','25,00')])
        self.status_sem_contador()
        self.page.locator('#cont').evaluate('''c=>{c.style.height='100px';
            c.insertAdjacentHTML('beforeend','<div style="height:500px"></div>');
            c.addEventListener('scroll',()=>c.querySelector('tr td:nth-child(4) span').textContent='OUTRO');}''')
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertIn('virtualização',texto)

    def conferir_para_entrega(self):
        valores=[ValorPDF(1,1,'A',Decimal('25.00'),'A'),ValorPDF(1,2,'B',Decimal('5.00'),'B')]
        with patch.dict('os.environ',{'PERMITIR_FINALIZACAO':'true','CILIA_MARCAR_CONFERIDAS':'true'}), \
             contextlib.redirect_stdout(io.StringIO()):
            return comparar_e_selecionar_valores(self.page,self.nota,seletores=self.seletores,
                                               extrair_pdf=lambda *args:valores,permitir_entrega=True)

    def test_entrega_revalida_selecao_inclusive_pecas_extras(self):
        self.abrir([('A','25,00'),('B','5,00'),('OUTRA-NF','9,00')])
        self.page.locator('span[title]').nth(2).evaluate("e=>e.title='Nº: 999; Valor: R$ 9,00'")
        self.conferir_para_entrega()
        validar=self.page._validar_entrega_conferida
        self.assertTrue(callable(validar))
        self.assertEqual(validar(),2)
        self.page.locator('#pecas tbody tr').nth(2).locator('input').check()
        with self.assertRaises(FalhaEtapa):validar(hover=False)
        self.assertEqual(self.page.evaluate('window.entregas'),0)

    def test_nf_com_item_extra_divergente_nao_libera_entrega(self):
        self.abrir([('A','25,00'),('B','5,00'),('EXTRA','9,00')])
        self.conferir_para_entrega()
        self.assertIsNone(self.page._validar_entrega_conferida)

    def test_entrega_bloqueada_se_faltar_item_da_nf(self):
        self.abrir([('A','25,00')])
        self.conferir_para_entrega()
        self.assertIsNone(self.page._validar_entrega_conferida)

    def test_conteiner_xpath_fornecido_ignora_tabela_de_layout(self):
        import xml.etree.ElementTree as ET
        from test_fluxo_pecas import criar
        from cilia_consulta import TABELA_PECAS, CONTEINER_PECAS
        root=ET.Element('html')
        criar(root,TABELA_PECAS,id='pecas-exatas')
        criar(root,CONTEINER_PECAS.rsplit('/div/div',1)[0],role='dialog')
        criar(root,CONTEINER_PECAS,id='novo-conteiner')
        self.page.set_content(ET.tostring(root,encoding='unicode',method='html'))
        self.page.locator('#pecas-exatas').evaluate('''(t,h)=>t.innerHTML=
            '<thead><tr><th></th><th>Status</th><th>Qtd</th><th>Código</th><th>Item</th><th>Preço</th></tr></thead><tbody>'+h+'</tbody>' ''',
            linha_preco('A','25,00'))
        self.page.locator('#novo-conteiner').evaluate('''c=>c.insertAdjacentHTML('afterbegin',
            '<button>Nota Fiscal Anexada <span>1</span></button><table id=layout><tr><td><input type=checkbox></td></tr></table>')''')
        self.page.evaluate('window.entregas=0;window.marcas=0')
        self.page._popup_pecas_elemento=self.page.locator('[role=dialog]').element_handle()
        self.page._tabela_pecas_elemento=self.page.locator('#pecas-exatas').element_handle()
        self.seletores=SeletoresCilia()
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1'])
        self.assertFalse(self.page.locator('#layout input').is_checked())

    def test_conteiner_div5_fornecido_ignora_tabela_de_layout(self):
        from cilia_consulta import TABELA_PECAS, CONTEINER_PECAS
        with patch('cilia_consulta.TABELA_PECAS',TABELA_PECAS.replace('/div[4]','/div[5]',1)), \
             patch('cilia_consulta.CONTEINER_PECAS',CONTEINER_PECAS.replace('/div[4]','/div[5]',1)):
            self.test_conteiner_xpath_fornecido_ignora_tabela_de_layout()

    def test_um_centavo_diferente_nao_marca(self):
        self.abrir([('A','25,01'),('B','5,00')])
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:2'])

    def test_preco_correto_mas_nf_diferente_nao_marca(self):
        self.page.locator('#pecas tbody tr').first.locator('span[title]').evaluate("e=>e.title='Nº: 999; Valor: R$ 25,00'")
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,['linha:2'])
        self.assertIn('NF do selo 999 difere de 123',texto)

    def test_cards_element_plus_marcam_so_nf_correta_e_preco_do_pdf(self):
        self.page.locator('#pecas tbody tr').evaluate_all('''rows=>{
            rows.forEach((r,i)=>{const s=r.querySelector('span[title]');
                const texto=s.title.replace('123',i?'999':'123');s.removeAttribute('title');
                const t=document.createElement('div');t.id='el-id-tip-'+i;t.className='el-popper is-dark';
                t.setAttribute('role','tooltip');t.setAttribute('aria-hidden','true');
                t.style='position:fixed;left:400px;top:10px';t.textContent=texto;document.body.append(t);
                s.setAttribute('aria-describedby',t.id);
                s.onmouseenter=()=>t.setAttribute('aria-hidden','false');
                s.onmouseleave=()=>t.setAttribute('aria-hidden','true');});}''')
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1'])
        self.assertIn('NF do selo=999',texto)
        self.assertTrue(self.page.locator('#pecas tbody tr').nth(0).locator('input').is_checked())
        self.assertFalse(self.page.locator('#pecas tbody tr').nth(1).locator('input').is_checked())

    def test_nf_errada_com_preco_igual_nao_torna_nf_correta_ambigua(self):
        self.abrir([('A','25,00'),('B','25,00')])
        self.page.locator('#pecas tbody tr').nth(1).locator('span[title]').evaluate("e=>e.title='Nº: 999; Valor: R$ 25,00'")
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1'])

    def test_total_da_nf_no_tooltip_nao_e_preco_da_peca(self):
        self.page.locator('#pecas tbody tr').first.locator('span[title]').evaluate("e=>e.title='Nº: 123; Valor: R$ 24,00'")
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])

    def test_nf_lida_uma_vez_por_linha(self):
        from tooltip_nota_cilia import ler_nota_da_linha
        chamadas=[]
        def ler(p,linha):
            chamadas.append(1)
            if len(chamadas)==3:
                linha.locator('span[title]').evaluate("e=>e.title='Nº: 999; Valor: R$ 25,00'")
            return ler_nota_da_linha(p,linha)
        with patch('selecao_valores_pdf.ler_nota_da_linha',side_effect=ler):
            r,_=self.comparar()
        self.assertEqual(r.selecionadas,['linha:1','linha:2'])
        self.assertEqual(len(chamadas),2)

    def test_repetido_no_cilia_nao_marca(self):
        self.abrir([('A','25,00'),('A/','25,00'),('B','5,00')])
        r,texto=self.comparar()
        self.assertEqual(r.selecionadas,['linha:3'])
        self.assertIn('código normalizado repetido/ambíguo',texto)

    def test_repetido_no_pdf_nao_marca(self):
        valores=[ValorPDF(1,1,'A',Decimal('25.00'),'A'),ValorPDF(1,2,'B',Decimal('25.00'),'A')]
        r,_=self.comparar(valores)
        self.assertEqual(r.selecionadas,[])

    def test_detalhes_expandidos_nao_sao_outros_itens(self):
        self.page.locator('#pecas tbody tr').first.evaluate('''r=>r.insertAdjacentHTML('afterend',
            '<tr><td colspan=6>Preço líquido <input disabled value="R$ 25,00"></td></tr>')''')
        r,_=self.comparar()
        self.assertEqual(r.total_cilia,2)
        self.assertEqual(len(r.selecionadas),2)

    def test_rolagem_carrega_novo_item_antes_de_selecionar(self):
        self.abrir([('A','25,00')],total=2)
        self.page.locator('#cont').evaluate('''(c,h)=>{c.style.height='100px';
            c.insertAdjacentHTML('beforeend','<div style="height:500px"></div>');
            c.addEventListener('scroll',()=>{if(!c.dataset.carregado){c.dataset.carregado='1';
                c.querySelector('tbody').insertAdjacentHTML('beforeend',h);}});}''',linha_preco('B','5,00'))
        r,_=self.comparar()
        self.assertEqual(r.total_cilia,2)
        self.assertEqual(len(r.selecionadas),2)

    def test_leitura_incompleta_nao_marca(self):
        self.abrir([('A','25,00')],total=2)
        r,_=self.comparar()
        self.assertEqual(r.selecionadas,[])
        self.assertFalse(r.leitura_completa)

    def test_valor_alterado_antes_do_clique_nao_marca(self):
        def extrair(*args):
            self.page.locator('#pecas tbody tr').first.locator('td').nth(5).evaluate("e=>e.textContent='R$ 99,00'")
            return [ValorPDF(1,1,'A',Decimal('25.00'),'A'),ValorPDF(1,2,'B',Decimal('5.00'),'B')]
        r,_=self.comparar(extrair=extrair)
        self.assertEqual(r.selecionadas,[])
        self.assertTrue(any('mudou' in x for x in r.pendencias))

    def test_modo_previa_nao_marca(self):
        r,_=self.comparar(habilitada=False)
        self.assertEqual(r.selecionadas,[])


class PDFLiquidoTest(unittest.TestCase):
    def test_normalizacao_preserva_zeros_e_nao_confunde_letras(self):
        self.assertEqual(normalizar_codigo(' 00 ab /-12. '),'00AB12')
        self.assertNotEqual(normalizar_codigo('O-1'),normalizar_codigo('0-1'))

    def test_codigo_pdf_normalizado_de_coluna_propria(self):
        texto=texto_pdf(('25,00',)).replace('P1'+' '*18,'p /1'+' '*16)
        valores=self.extrair(texto,[ProdutoNota(codigo='P-1',valor_total=Decimal('25'))])
        self.assertEqual(valores[0].codigo,'P1')

    def test_descricao_um_caractere_antes_do_cabecalho_nao_contamina_codigo(self):
        texto = texto_pdf(('25,00',)).replace(' Nome no PDF', 'Nome no PDF ', 1)
        valores = self.extrair(texto, [ProdutoNota(codigo='P1', valor_total=Decimal('25'))])
        self.assertEqual(valores[0].codigo, 'P1')
        self.assertEqual(valores[0].descricao, 'Nome no PDF')

    def test_pdf_codigo_diferente_com_mesmo_valor_rejeitado(self):
        with self.assertRaisesRegex(FalhaEtapa,'Códigos/valores'):
            self.extrair(texto_pdf(('25,00',)),[ProdutoNota(codigo='OUTRO',valor_total=Decimal('25'))])

    def extrair(self,texto,produtos=None):
        leitor=MagicMock();leitor.pages=[MagicMock()]
        leitor.pages[0].extract_text.return_value=texto
        with tempfile.TemporaryDirectory() as pasta:
            pdf=Path(pasta)/'nota.pdf';pdf.write_bytes(b'%PDF-ficticio')
            nota=DadosNotaFiscal('123',caminho_pdf=pdf)
            nota.origens['sha256_pdf']=hashlib.sha256(pdf.read_bytes()).hexdigest()
            produtos=produtos or [ProdutoNota(codigo='P1',valor_total=Decimal('25.00')),ProdutoNota(codigo='P2',valor_total=Decimal('5.00'))]
            with patch('pypdf.PdfReader',return_value=leitor):
                return extrair_valores_pdf(nota,produtos)

    def test_coluna_total_e_nao_unitario_nem_rodape(self):
        valores=self.extrair(texto_pdf())
        self.assertEqual([v.liquido for v in valores],[Decimal('25.00'),Decimal('5.00')])

    def test_valor_liquido_confere_com_desconto_xml(self):
        produtos=[ProdutoNota(codigo='P1',valor_total=Decimal('50'),desconto=Decimal('25'))]
        valores=self.extrair(texto_pdf(('25,00',),('25,00',)),produtos)
        self.assertEqual(valores[0].liquido,Decimal('25.00'))

    def test_total_bruto_nao_e_tratado_como_liquido(self):
        produtos=[ProdutoNota(codigo='P1',valor_total=Decimal('50'),desconto=Decimal('25'))]
        with self.assertRaisesRegex(FalhaEtapa,'base líquida não comprovada'):
            self.extrair(texto_pdf(('50,00',),('25,00',)),produtos)

    def test_pdf_sem_cabecalho_nao_usa_numero_qualquer(self):
        with self.assertRaises(FalhaEtapa):
            self.extrair('P1 25,00 P2 5,00')
