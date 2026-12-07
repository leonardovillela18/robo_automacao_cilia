"""Empresas e pedidos: dados fictícios e HTML interceptado, sem portais reais."""
import contextlib
import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright

from cilia_consulta import (
    FalhaEtapa, SeletoresCilia, identificar_resultado, normalizar_placa, pesquisar_placa,
)
from notas_conference import DadosNotaFiscal
from robo_cilia import (
    Empresa, FalhaFluxo, identificar_empresa_nota, preparar_empresa_nota, selecionar_modo,
)
from test_fluxo_pecas import html_cilia


class EmpresasTest(unittest.TestCase):
    def setUp(self):
        self.nota = DadosNotaFiscal('000123', cnpj_empresa='00000000000001',
                                    empresa_conference='Empresa Matriz', codigo_empresa_conference='CONF-1')
        self.matriz = Empresa('CILIA-9', 'Empresa Matriz', '00.000.000/0000-01')
        self.filial = Empresa('CILIA-10', 'Empresa Matriz Filial', '00.000.000/0000-02')

    def test_cnpj_exato_independe_nome_ordem_e_id(self):
        matriz = Empresa('outro-id', 'Razão social diferente', self.matriz.documento)
        self.assertEqual(identificar_empresa_nota([self.filial, matriz], self.nota, mapeamentos={}), matriz)

    def test_empresa_nao_encontrada(self):
        with self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([self.filial], self.nota, mapeamentos={})

    def test_nomes_semelhantes_nao_aceitam_correspondencia_parcial(self):
        self.nota.cnpj_empresa = None
        with self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([self.filial], self.nota, mapeamentos={})
        self.assertEqual(identificar_empresa_nota([self.filial, self.matriz], self.nota, mapeamentos={}), self.matriz)

    def test_nome_completo_normalizado_e_inequivoco(self):
        self.nota.cnpj_empresa = None
        self.nota.empresa_conference = '  EMPRESA MÁTRIZ '
        self.assertEqual(identificar_empresa_nota([self.matriz], self.nota, mapeamentos={}), self.matriz)

    def test_nomes_iguais_apos_normalizar_mostram_candidatas(self):
        self.nota.cnpj_empresa = None
        outra = Empresa('CILIA-11', 'EMPRESA MÁTRIZ', '')
        with contextlib.redirect_stdout(io.StringIO()) as saida, self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([self.matriz, outra], self.nota, mapeamentos={})
        self.assertIn('CILIA-9', saida.getvalue())
        self.assertIn('CILIA-11', saida.getvalue())

    def test_mapeamento_confirmado_nao_iguala_ids_dos_sistemas(self):
        self.nota.cnpj_empresa = None
        self.nota.empresa_conference = 'Nome Conference diferente'
        mapa = {'CONF-1': {'id_cilia': 'CILIA-9', 'origem': 'cadastro fictício confirmado'}}
        self.assertEqual(identificar_empresa_nota([self.matriz], self.nota, mapeamentos=mapa), self.matriz)

    def test_mapeamento_nao_sobrepoe_cnpj_contraditorio(self):
        mapa = {'CONF-1': {'id_cilia': 'CILIA-10', 'origem': 'cadastro fictício'}}
        with self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([self.filial], self.nota, mapeamentos=mapa)

    def test_nome_nao_sobrepoe_cnpj_contraditorio(self):
        outra = Empresa('id', 'Empresa Matriz', '00.000.000/0000-02')
        with self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([outra], self.nota, mapeamentos={})

    def test_seguradora_nao_e_usada_como_empresa(self):
        self.nota.cnpj_empresa = None
        self.nota.empresa_conference = None
        self.nota.seguradora = 'Empresa Matriz'
        with self.assertRaises(FalhaFluxo):
            identificar_empresa_nota([self.matriz], self.nota, mapeamentos={})

    def test_mapeamento_sem_origem_e_recusado(self):
        with patch.dict(os.environ, {'CILIA_MAPEAMENTO_EMPRESAS': '{"CONF-1":{"id_cilia":"CILIA-9"}}'}):
            with self.assertRaises(FalhaFluxo):
                identificar_empresa_nota([self.matriz], self.nota)

    def test_sessao_divergente_nao_troca_por_caminho_desconhecido(self):
        with patch('robo_cilia.ler_empresa_atual', return_value=self.filial), \
             patch('robo_cilia.selecionar_empresa') as selecionar, \
             self.assertRaisesRegex(FalhaFluxo, 'troca de conta validada'):
            preparar_empresa_nota(MagicMock(), [], self.nota)
        selecionar.assert_not_called()

    def test_sessao_correta_reaproveitada_sem_cliques(self):
        with patch('robo_cilia.ler_empresa_atual', return_value=self.matriz), \
             patch('robo_cilia.selecionar_empresa') as selecionar:
            self.assertEqual(preparar_empresa_nota(MagicMock(), [], self.nota), self.matriz)
        selecionar.assert_not_called()

    def test_camoufox_padrao_e_chrome_explicito(self):
        self.assertEqual(selecionar_modo([]), 'camoufox')
        self.assertEqual(selecionar_modo(['--chrome']), 'padrao')
        self.assertEqual(selecionar_modo(['--persistente']), 'padrao')


class IdentificadoresTest(unittest.TestCase):
    def test_placas_brasileiras_aceitas_somente_para_comparacao(self):
        for valor, esperado in [('abc-1234', 'ABC1234'), ('ABC1D23', 'ABC1D23'), (' ABC-1D23 ', 'ABC1D23')]:
            self.assertEqual(normalizar_placa(valor), esperado)

    def test_placa_ausente_ou_invalida(self):
        for valor in (None, '', 'ABC123', 'AAA00000', 'ABC 1234', '1234567', 'ÁBC1234', 'ABſ1234'):
            with self.subTest(valor=valor), self.assertRaises(FalhaEtapa):
                normalizar_placa(valor)

    def test_processo_exato_entre_varios_da_mesma_placa(self):
        nota = DadosNotaFiscal('123', placa='ABC1D23', identificador_processo='P-2')
        dados = [{'placa': 'ABC-1D23', 'identificador_processo': 'P-1'},
                 {'placa': 'ABC1D23', 'identificador_processo': 'P-2'}]
        self.assertEqual(identificar_resultado(dados, nota.placa, nota), 1)

    def test_varios_processos_sem_identificador_nao_escolhem_primeiro(self):
        with self.assertRaises(FalhaEtapa):
            identificar_resultado([{'placa': 'ABC1D23'}, {'placa': 'ABC1D23'}], 'ABC1D23')

    def test_processo_sem_campo_no_cartao_nao_e_assumido(self):
        nota = DadosNotaFiscal('123', placa='ABC1D23', identificador_processo='P-2')
        with self.assertRaises(FalhaEtapa):
            identificar_resultado([{'placa': 'ABC1D23'}], nota.placa, nota)

    def test_processo_nao_usa_substring(self):
        nota = DadosNotaFiscal('123', placa='ABC1D23', identificador_processo='12')
        with self.assertRaises(FalhaEtapa):
            identificar_resultado([{'placa': 'ABC1D23', 'identificador_processo': '123'}], nota.placa, nota)

    def test_seguradora_e_cliente_desambiguam_quando_completos(self):
        nota = DadosNotaFiscal('123', placa='ABC1D23', seguradora='Seguradora teste')
        dados = [{'placa': 'ABC1D23', 'seguradora': 'Outra'},
                 {'placa': 'ABC1D23', 'seguradora': 'SEGURADORA TESTE'}]
        self.assertEqual(identificar_resultado(dados, nota.placa, nota), 1)
        dados[0].pop('seguradora')
        with self.assertRaises(FalhaEtapa):
            identificar_resultado(dados, nota.placa, nota)


class PaginaCiliaTest(unittest.TestCase):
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
        self.context.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8', body=html_cilia()))
        self.page = self.context.new_page()
        self.page.goto('https://sistema.cilia.com.br/users/sign_in')
        self.nota = DadosNotaFiscal('000123', placa='ABC1D23')
        self.seletores = SeletoresCilia(timeout_resultados_ms=800, timeout_popup_ms=300, espera_tabela_ms=0,
                                       timeout_controles_ms=800)

    def tearDown(self):
        self.context.close()

    def executar(self, *, nota=None, seletores=None, clicar=None):
        with patch('builtins.input', side_effect=AssertionError('não pedir placa ou empresa')):
            return pesquisar_placa(self.page, clicar or (lambda p, e: e.click()),
                                  dados_nota=nota or self.nota, seletores=seletores or self.seletores)

    def test_abre_popup_sem_marcar_pecas_ou_finalizar(self):
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar', 'resultado'])
        self.assertTrue(self.page.locator('[role=dialog]').is_visible())
        self.assertFalse(self.page.locator('[type=checkbox]').is_checked())
        self.assertEqual(self.page.evaluate('window.baixas'), 0)
        self.assertTrue(self.page._tabela_pecas_aberta)

    def test_pesquisa_ja_aberta_nao_clica_lupa_que_oculta_campo(self):
        self.page.locator(self.seletores.placa).evaluate("e=>e.setAttribute('placeholder','Placa')")
        self.page.locator(self.seletores.pesquisar).evaluate('''b=>b.onclick=()=>{
            window.acoes.push('fechou_pesquisa');document.querySelector('form').style.display='none';}''')
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'),['buscar','resultado'])
        self.assertTrue(self.page.locator('[role=dialog]').is_visible())
        self.assertFalse(self.page.locator('[type=checkbox]').is_checked())
        self.assertEqual(self.page.evaluate('window.baixas'), 0)
        self.assertTrue(self.page._tabela_pecas_aberta)

    def test_nbs_div5_abre_caminhao_mesmo_com_nf_anexada(self):
        self.preparar_botao_nf_anexada(manter_original=True)
        self.page.locator(self.seletores.placa).evaluate("e=>e.placeholder='Placa'")
        self.page.evaluate("()=>document.body.prepend(document.createElement('div'))")
        self.nota.origens.update(nbs_direto=True,nbs_documento_validado=True)
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'),['buscar','resultado'])
        self.assertTrue(self.page._tabela_pecas_aberta)
        self.assertEqual(self.page.evaluate('window.baixas'),0)

    def test_xpath_da_tabela_distingue_tabela_de_layout(self):
        self.page.locator('#popup table').evaluate("t=>t.id='pecas-confirmadas'")
        self.page.locator('#popup').evaluate("p=>p.insertAdjacentHTML('afterbegin','<table><tr><td>Layout</td></tr></table>')")
        self.seletores.tabela_pecas = '#pecas-confirmadas'
        self.executar()
        self.assertEqual(self.page._tabela_pecas_elemento.get_attribute('id'), 'pecas-confirmadas')
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_xpath_absoluto_fornecido_resolve_tabela_dentro_do_popup(self):
        import xml.etree.ElementTree as ET
        from cilia_consulta import TABELA_PECAS, _tabelas_pecas
        from test_fluxo_pecas import criar
        root = ET.Element('html')
        tabela = criar(root, TABELA_PECAS, id='tabela-pecas-exata')
        ET.SubElement(ET.SubElement(ET.SubElement(tabela, 'tbody'), 'tr'), 'td').text = 'Peça'
        popup = criar(root, 'xpath=/html/body/div[4]/div/div[4]', role='dialog')
        ET.SubElement(ET.SubElement(ET.SubElement(popup, 'table'), 'tr'), 'td').text = 'Layout'
        self.page.set_content(ET.tostring(root, encoding='unicode', method='html'))
        tabelas = _tabelas_pecas(self.page.locator('[role=dialog]'), self.seletores)
        self.assertEqual(len(tabelas), 1)
        self.assertEqual(tabelas[0].get_attribute('id'), 'tabela-pecas-exata')

    def test_duas_tabelas_transitorias_aguarda_sem_repetir_clique(self):
        self.page.locator('#popup').evaluate("p=>p.insertAdjacentHTML('afterbegin','<table id=temporaria><tr><td>Carregando</td></tr></table>')")
        self.page.locator('#cartao button').evaluate("b=>b.addEventListener('click',()=>setTimeout(()=>document.querySelector('#temporaria').remove(),100))")
        self.executar()
        self.assertEqual(self.page.evaluate("window.acoes.filter(a=>a==='resultado').length"), 1)
        self.assertTrue(self.page._tabela_pecas_aberta)

    def test_ambiguidade_persistente_nao_escolhe_primeira_tabela(self):
        self.page.locator('#popup').evaluate("p=>p.insertAdjacentHTML('afterbegin','<table><tr><td>Outra tabela</td></tr></table>')")
        with self.assertRaisesRegex(FalhaEtapa, 'última contagem: 2'):
            self.executar()
        self.assertFalse(getattr(self.page, '_tabela_pecas_aberta', False))

    def test_captura_tabela_nova_depois_da_espera(self):
        self.seletores.espera_tabela_ms = 150
        self.seletores.timeout_popup_ms = 800
        self.page.locator('#cartao button').evaluate("""b=>b.addEventListener('click',()=>setTimeout(()=>{
            const t=document.querySelector('#popup table'); const nova=t.cloneNode(true);
            nova.id='tabela-nova'; t.replaceWith(nova);},50))""")
        self.executar()
        self.assertEqual(self.page._tabela_pecas_elemento.get_attribute('id'), 'tabela-nova')

    def test_portal_sem_aria_busy_confirma_placa_e_sinistro_antes_de_abrir(self):
        self.nota.identificador_sinistro = '204202611043829'
        self.seletores.estabilidade_resultados_ms = 60
        self.page.locator('#cartao p').evaluate("e=>e.innerText='ABC1D23\\nChassi: Não informado Sinistro: 204202611043829 Orçamento: 2013720 Pedido: 23171276'")
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');document.querySelector('#lista').removeAttribute('aria-busy');
            document.querySelector('#cartao').style.display='block';}""")
        self.executar()
        self.assertTrue(self.page._tabela_pecas_aberta)
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_portal_sem_aria_busy_nao_abre_sinistro_divergente(self):
        self.nota.identificador_sinistro = '12345'
        self.seletores.estabilidade_resultados_ms = 60
        self.page.locator('#cartao p').evaluate("e=>e.innerText='ABC1D23\\nSinistro: 99999'")
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');document.querySelector('#lista').removeAttribute('aria-busy');
            document.querySelector('#cartao').style.display='block';}""")
        with self.assertRaises(FalhaEtapa):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])

    def test_portal_sem_aria_busy_nao_reutiliza_lista_antiga_sem_resposta_nova(self):
        self.nota.identificador_sinistro = '12345'
        self.seletores.estabilidade_resultados_ms = 60
        self.page.locator('#cartao p').evaluate("e=>e.innerText='ABC1D23\\nSinistro: 12345'")
        self.page.locator('#lista').evaluate("e=>e.removeAttribute('aria-busy')")
        self.page.locator('#cartao').evaluate("e=>e.style.display='block'")
        self.page.locator('button').filter(has_text='Buscar').evaluate(
            "e=>e.onclick=()=>window.acoes.push('buscar')")
        with self.assertRaises(FalhaEtapa):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])

    def preparar_botao_nf_anexada(self, *, manter_original):
        self.page.locator('#cartao').evaluate("""(cartao, manter) => {
            const original = cartao.querySelector('button');
            const coluna = original.parentElement.parentElement.parentElement;
            const nova = coluna.cloneNode(true);
            const botao = nova.querySelector('button');
            botao.innerHTML = '7<span><i></i></span>';
            botao.onclick = () => {window.acoes.push('nf_anexada');
                document.querySelector('#popup').style.display='block';};
            coluna.parentElement.append(nova);
            if (!manter) original.remove();
        }""", manter_original)

    def test_abre_tabela_pelo_botao_alternativo_nf_anexada(self):
        self.preparar_botao_nf_anexada(manter_original=False)
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar', 'nf_anexada'])
        self.assertTrue(self.page._tabela_pecas_aberta)
        self.assertFalse(self.page.locator('[type=checkbox]').is_checked())
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_prioriza_nf_anexada_quando_ambos_botoes_existem(self):
        self.preparar_botao_nf_anexada(manter_original=True)
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar', 'nf_anexada'])
        self.assertFalse(self.page.locator('[type=checkbox]').is_checked())
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_botao_alternativo_de_finalizacao_permanece_bloqueado(self):
        self.preparar_botao_nf_anexada(manter_original=True)
        self.page.locator('#cartao').locator(self.seletores.abrir_resultado_nf_anexada).evaluate(
            "e=>e.setAttribute('aria-label','Marcar como entregue')")
        with self.assertRaisesRegex(FalhaEtapa, 'Clique bloqueado'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_nao_usa_botao_alternativo_de_outro_processo(self):
        self.preparar_botao_nf_anexada(manter_original=False)
        self.page.locator('#cartao').evaluate("""cartao => {
            const outro = cartao.cloneNode(true);
            outro.id = 'outro-processo';
            outro.querySelector('p').textContent = 'Placa: XYZ9Z99';
            outro.querySelector('button').onclick = () => window.acoes.push('processo_errado');
            cartao.parentElement.append(outro);
            cartao.querySelector('button').remove();
        }""")
        with self.assertRaises(FalhaEtapa):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_placa_ausente_nao_clica(self):
        self.nota.placa = None
        with self.assertRaises(FalhaEtapa):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_botao_marcar_como_entregue_nao_e_clicado(self):
        self.page.locator('#cartao button').evaluate("e=>e.textContent='Marcar como entregue'")
        with self.assertRaisesRegex(FalhaEtapa, 'Clique bloqueado'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_botao_finalizar_em_aria_label_nao_e_clicado(self):
        self.page.locator('#cartao button').evaluate("e=>e.setAttribute('aria-label','Finalizar processo')")
        with self.assertRaisesRegex(FalhaEtapa, 'Clique bloqueado'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])
        self.assertEqual(self.page.evaluate('window.baixas'), 0)

    def test_mascara_que_altera_placa_interrompe_antes_de_buscar(self):
        self.nota.placa = 'abc-1d23'
        self.page.locator('input').first.evaluate("e=>e.oninput=()=>e.value=e.value.toUpperCase().replace('-','')")
        with self.assertRaisesRegex(FalhaEtapa, 'formato da placa'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar'])

    def test_nenhum_resultado_na_consulta_concluida(self):
        self.page.locator('#cartao').evaluate('e=>e.remove()')
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');document.querySelector('#lista').setAttribute('aria-busy','false');
            document.querySelector('#lista').textContent='Nenhum resultado';}""")
        with self.assertRaisesRegex(FalhaEtapa, 'Nenhum resultado'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar', 'buscar'])

    def test_multiplos_processos_ambiguos_nao_abrem(self):
        self.page.locator('#cartao').evaluate("""e=>{const copia=e.cloneNode(true);
            copia.id='outro';copia.style.display='block';e.after(copia);}""")
        with self.assertRaisesRegex(FalhaEtapa, '2 candidatos'):
            self.executar()
        self.assertFalse(self.page.locator('#popup').is_visible())

    def test_multiplos_processos_com_identificador_abrem_o_correto(self):
        self.nota.identificador_pedido = 'PED-2'
        self.page.locator('#cartao').evaluate("""e=>{
            const copia=e.cloneNode(true);copia.id='outro';copia.style.display='block';e.after(copia);
            for(const [c,id] of [[e,'PED-1'],[copia,'PED-2']]){
                const p=document.createElement('p');p.textContent='Pedido: '+id;c.prepend(p);
                c.querySelector('button').onclick=()=>{window.pedidoAberto=id;document.querySelector('#popup').style.display='block';};
            }}""")
        self.executar()
        self.assertEqual(self.page.evaluate('window.pedidoAberto'), 'PED-2')

    def test_atraso_no_carregamento_envia_busca_uma_vez(self):
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');setTimeout(()=>{
                document.querySelector('#lista').setAttribute('aria-busy','false');
                document.querySelector('#cartao').style.display='block';},300);}""")
        self.executar()
        self.assertEqual(self.page.evaluate("window.acoes.filter(x=>x==='buscar').length"), 1)

    def test_sinal_pronto_ausente_nao_escolhe_cartao_visivel(self):
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');document.querySelector('#lista').removeAttribute('aria-busy');
            document.querySelector('#cartao').style.display='block';}""")
        with self.assertRaisesRegex(FalhaEtapa, 'resultados concluídos'):
            self.executar()
        self.assertFalse(self.page.locator('#popup').is_visible())

    def test_xpath_mudou_seletor_configurado_funciona(self):
        self.page.locator('button').filter(has_text='Pesquisar').evaluate("""e=>{
            const container=document.createElement('aside');e.parentElement.append(container);container.append(e);e.id='pesquisa-confirmada';}""")
        self.seletores.pesquisar = '#pesquisa-confirmada'
        self.executar()
        self.assertTrue(self.page.locator('#popup').is_visible())

    def test_xpath_incorreto_nao_clica_em_outro_botao(self):
        self.seletores.pesquisar = '#inexistente'
        with self.assertRaisesRegex(FalhaEtapa, 'Botão de pesquisa'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_icone_search_real_funciona_sem_xpath_absoluto(self):
        self.seletores.pesquisar = '#xpath-antigo'
        self.page.locator('button').filter(has_text='Pesquisar').evaluate('''e=>{
            const novo=document.createElement('aside');document.body.prepend(novo);novo.append(e);
            e.innerHTML='<i class="material-icons-outlined icon material-icons-round" role="img" aria-hidden="true" data-name="search" data-testid="md-icon"></i>';
        }''')
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar','buscar','resultado'])

    def test_aguarda_botao_apos_transicao_da_empresa(self):
        self.page.locator('button').filter(has_text='Pesquisar').evaluate('''e=>{
            e.style.display='none'; setTimeout(()=>e.style.display='block',250);
        }''')
        self.executar()
        self.assertEqual(self.page.evaluate("window.acoes.filter(a=>a==='pesquisar').length"), 1)

    def test_duas_lupas_sem_xpath_valido_nao_escolhe_por_posicao(self):
        self.seletores.pesquisar = '#xpath-antigo'
        self.page.evaluate('''()=>{for(let i=0;i<2;i++){
            const b=document.createElement('button');b.innerHTML='<i data-name="search"></i>';
            b.style='width:30px;height:30px';b.onclick=()=>window.acoes.push('indevido');document.body.append(b);}}''')
        with self.assertRaisesRegex(FalhaEtapa, 'Botões com ícone search visíveis: 2'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_xpath_aponta_outro_botao_nao_clica_nesse_botao(self):
        self.page.locator('button').filter(has_text='Pesquisar').evaluate('''e=>{
            const lupa=e.cloneNode(true);lupa.innerHTML='<i data-name="search"></i>';
            lupa.onclick=()=>window.acoes.push('pesquisar');document.body.append(lupa);
            e.innerHTML='<i data-name="chat"></i>';e.onclick=()=>window.acoes.push('chat-indevido');}''')
        self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar','buscar','resultado'])

    def test_lupa_muda_acao_durante_pausa_nao_clica(self):
        def clicar(p, e):
            if type(e).__name__ == '_BotaoVerificado' and e._handle.text_content().strip() == 'Pesquisar':
                e._handle.evaluate("b=>b.textContent='Finalizar'")
            e.click()
        with self.assertRaisesRegex(FalhaEtapa, 'deixou de indicar pesquisa'):
            self.executar(clicar=clicar)
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_buscar_associado_a_outro_formulario_nao_envia(self):
        def clicar(p, e):
            if type(e).__name__ == '_BotaoVerificado' and e._handle.text_content().strip() == 'Buscar':
                e._handle.evaluate('''b=>{const f=document.createElement('form');f.id='outro-form';
                    document.body.append(f);b.setAttribute('form','outro-form');}''')
            e.click()
        with self.assertRaisesRegex(FalhaEtapa, 'não pertence ao formulário da placa'):
            self.executar(clicar=clicar)
        self.assertEqual(self.page.evaluate('window.acoes'), ['pesquisar'])

    def test_falha_popup_nao_repete_clique(self):
        self.page.locator('#cartao button').evaluate("e=>e.onclick=()=>window.acoes.push('resultado')")
        with self.assertRaisesRegex(FalhaEtapa, 'pop-up'):
            self.executar()
        self.assertEqual(self.page.evaluate("window.acoes.filter(x=>x==='resultado').length"), 1)

    def test_tabela_anterior_nao_e_assumida_como_nova_abertura(self):
        self.page.locator('#popup').evaluate("e=>e.style.display='block'")
        with self.assertRaisesRegex(FalhaEtapa, 'Já existe'):
            self.executar()
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_lista_anterior_nao_e_resultado_da_nova_consulta(self):
        self.page.locator('#lista').evaluate("e=>e.setAttribute('aria-busy','false')")
        self.page.locator('#cartao').evaluate("e=>e.style.display='block'")
        with self.assertRaisesRegex(FalhaEtapa, 'resultados concluídos'):
            self.executar()
        self.assertFalse(self.page.locator('#popup').is_visible())

    def test_mudanca_durante_pausa_de_clique_nao_abre_outro_pedido(self):
        def clicar(p, e):
            # Agora lupa e Buscar também são protegidos; esta simulação pertence
            # apenas ao clique de abertura do resultado, após validar a placa.
            if type(e).__name__ == '_BotaoVerificado' and e._handle.evaluate('b=>!!b.closest("#cartao")'):
                p.locator('#cartao p').evaluate("e=>e.textContent='Placa: XYZ9Z99'")
            e.click()
        with self.assertRaisesRegex(FalhaEtapa, 'Resultados mudaram'):
            self.executar(clicar=clicar)
        self.assertFalse(self.page.locator('#popup').is_visible())

    def test_campos_sem_rotulo_exigem_seletor_explicito(self):
        self.page.locator('#cartao p').evaluate("e=>{e.className='veiculo-confirmado';e.textContent='ABC1D23';}")
        self.seletores.campos_resultado = {'placa': '.veiculo-confirmado'}
        self.executar()
        self.assertTrue(self.page.locator('#popup').is_visible())

    def test_ler_conta_atual_por_cnpj_confirmado(self):
        self.page.evaluate("""()=>{const h=document.createElement('header');h.id='conta-cnpj';
            h.textContent='00.000.000/0000-01';document.body.prepend(h);}""")
        nota = DadosNotaFiscal('123', cnpj_empresa='00000000000001')
        with patch.dict(os.environ, {'CILIA_SELETORES': json.dumps({'conta_atual_cnpj': '#conta-cnpj'})}):
            preparar_empresa_nota(self.page, [], nota)
        self.assertEqual(self.page.evaluate('window.acoes'), [])

    def test_sinal_concluido_configurado_explicito(self):
        self.page.locator('button').filter(has_text='Buscar').evaluate("""e=>e.onclick=()=>{
            window.acoes.push('buscar');document.querySelector('#lista').removeAttribute('aria-busy');
            document.querySelector('#cartao').style.display='block';
            const pronto=document.createElement('span');pronto.id='pronto-confirmado';pronto.textContent='Concluído';
            document.body.append(pronto);}""")
        self.seletores.resultados_prontos = '#pronto-confirmado'
        self.executar()
        self.assertTrue(self.page._tabela_pecas_aberta)

    def test_placa_de_outro_veiculo_nao_abre_resultado(self):
        self.page.locator('#cartao p').evaluate("e=>e.textContent='Placa: XYZ9Z99'")
        with self.assertRaisesRegex(FalhaEtapa, 'placa exata'):
            self.executar()
        self.assertFalse(self.page.locator('#popup').is_visible())

    def test_id_de_processo_da_api_ausente_no_dom_nao_abre(self):
        self.nota.identificador_processo = 'PROC-123'
        with self.assertRaisesRegex(FalhaEtapa, 'identificadores suficientes'):
            self.executar()
        self.assertFalse(self.page.locator('#popup').is_visible())


if __name__ == '__main__':
    unittest.main()
