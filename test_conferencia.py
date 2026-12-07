"""Prompt 3: dados fictícios, arquivos locais e DOM interceptado. Sem produção."""
import ast
import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright
from conferencia_pecas import (
    AMBIGUA, CONFERIDA, INSUFICIENTE, QUANTIDADE, SEM_CILIA, SEM_NF, VALOR,
    PecaCilia, PoliticaComparacao, comparar_pecas, decimal_brasileiro,
)
from conferencia_cilia import APTA, FALHA, PENDENCIAS, conferir_pedido, validar_finalizacao_bloqueada
from cilia_consulta import FalhaEtapa, SeletoresCilia
from leitura_pecas_cilia import ConfiguracaoLeitura, LeituraPecas, ler_todas_pecas
from notas_conference import DadosNotaFiscal, ProdutoNota
from test_conference_api import xml_nfe


def produto(codigo='P1', descricao='Peça um', quantidade='2', unitario='12.50', total='25.00', item='1'):
    return ProdutoNota(codigo, descricao, D(quantidade), D(unitario), D(total), item, True)


def peca(identificador='L1', codigo='P1', descricao='Peça um', quantidade='2', unitario='12.50', total='25.00', marcado=False):
    return PecaCilia(identificador, codigo, descricao, D(quantidade), D(unitario), D(total), marcado, 'cb-' + identificador)


class ComparacaoTest(unittest.TestCase):
    def test_todas_corretas(self):
        itens = comparar_pecas([peca()], [produto()])
        self.assertEqual([i.situacao for i in itens], [CONFERIDA])
        self.assertTrue(itens[0].apta_checkbox)

    def test_valor_divergente(self):
        itens = comparar_pecas([peca(total='26')], [produto()])
        self.assertEqual(itens[0].situacao, VALOR)
        self.assertFalse(itens[0].apta_checkbox)

    def test_quantidade_divergente(self):
        self.assertEqual(comparar_pecas([peca(quantidade='3')], [produto()])[0].situacao, QUANTIDADE)

    def test_varias_divergencias_na_mesma_peca(self):
        item = comparar_pecas([peca(quantidade='3', unitario='99', total='297')], [produto()])[0]
        self.assertEqual(item.divergencias, {'quantidade', 'valor'})
        self.assertNotEqual(item.situacao, CONFERIDA)

    def test_produto_ausente_na_nf_e_no_cilia(self):
        itens = comparar_pecas([peca(codigo='OUTRO')], [produto()])
        self.assertEqual({i.situacao for i in itens}, {SEM_NF, SEM_CILIA})

    def test_codigo_repetido_com_valores_distintos_correspondencia_unica(self):
        itens = comparar_pecas([peca('L2', unitario='5', total='10'), peca()],
                              [produto(), produto(unitario='5', total='10', item='2')])
        self.assertEqual([i.situacao for i in itens], [CONFERIDA, CONFERIDA])
        indices = [i.indice_nf for i in itens]
        self.assertEqual(len(indices), len(set(indices)))

    def test_codigo_repetido_identico_e_ambiguo(self):
        itens = comparar_pecas([peca(), peca('L2')], [produto(), produto(item='2')])
        self.assertTrue(all(i.situacao == AMBIGUA for i in itens))
        self.assertFalse(any(i.apta_checkbox for i in itens))

    def test_nao_conta_mesma_ocorrencia_nf_duas_vezes(self):
        itens = comparar_pecas([peca(), peca('L2')], [produto()])
        self.assertEqual(sum(i.situacao == CONFERIDA for i in itens), 0)

    def test_excesso_cilia_nao_reutiliza_nf_consumida(self):
        itens = comparar_pecas([peca(), peca('L2', quantidade='9')], [produto()])
        self.assertEqual(sum(i.situacao == CONFERIDA for i in itens), 1)
        self.assertEqual(sum(i.situacao == SEM_NF for i in itens), 1)

    def test_diferenca_apenas_descricao_exige_revisao(self):
        self.assertEqual(comparar_pecas([peca(descricao='Outra peça')], [produto()])[0].situacao, AMBIGUA)
        self.assertEqual(comparar_pecas([peca(descricao=' PEÇA UM ')], [produto()])[0].situacao, CONFERIDA)

    def test_zeros_e_caracteres_significativos_preservados(self):
        itens = comparar_pecas([peca(codigo='123')], [produto(codigo='00123')])
        self.assertEqual({i.situacao for i in itens}, {SEM_NF, SEM_CILIA})
        self.assertEqual(comparar_pecas([peca(codigo=' p1 ')], [produto()])[0].situacao, CONFERIDA)
        self.assertNotEqual(comparar_pecas([peca(codigo='P-1')], [produto()])[0].situacao, CONFERIDA)

    def test_campo_ausente_nao_confere(self):
        p = peca()
        p.quantidade = None
        self.assertTrue(all(i.situacao == INSUFICIENTE for i in comparar_pecas([p], [produto()])))

    def test_codigo_ausente_na_nf_nao_e_tratado_como_ausencia_comprovada(self):
        self.assertTrue(all(i.situacao == INSUFICIENTE for i in comparar_pecas([peca()], [produto(codigo=None)])))

    def test_valores_br_e_sem_float(self):
        self.assertEqual(decimal_brasileiro('R$ 1.234,56', monetario=True), D('1234.56'))
        self.assertEqual(decimal_brasileiro('2,5000'), D('2.5000'))
        for valor in ('12.34', 'NaN', '-1,00', '1,2,3', 1.2):
            with self.assertRaises(ValueError):
                decimal_brasileiro(valor)

    def test_tolerancia_padrao_zero_e_explicita_com_justificativa(self):
        self.assertEqual(comparar_pecas([peca(total='25.01')], [produto()])[0].situacao, VALOR)
        politica = PoliticaComparacao(D('0.01'), 'Arredondamento confirmado no caso fictício')
        self.assertEqual(comparar_pecas([peca(total='25.01')], [produto()], politica)[0].situacao, CONFERIDA)
        with self.assertRaises(ValueError):
            PoliticaComparacao(D('0.01'))


class RelatorioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        conteudo = xml_nfe().replace(b'</prod>', b'<indTot>1</indTot></prod>').replace(
            b'<vNF>30.00</vNF>', b'<vProd>30.00</vProd><vFrete>5.00</vFrete><vNF>35.00</vNF>')
        xml = self.pasta / 'ficticia.xml'
        xml.write_bytes(conteudo)
        recibo = self.pasta / 'comprovante.pdf'
        recibo.write_bytes(b'%PDF-1.4\ncomprovante ficticio\n%%EOF')
        self.nota = DadosNotaFiscal('000123', serie='01', placa='ABC1D23', seguradora='Tokio Marine',
                                    empresa_conference='Empresa fictícia', codigo_empresa_conference='A',
                                    cnpj_empresa='00000000000001', cpf_cnpj_cliente='00000000000002',
                                    caminho_xml=xml, caminho_comprovante=recibo)
        self.nota.origens = {
            'empresa_cilia': {'criterio': 'cnpj', 'id_cilia': 'C-1'},
            'sha256_xml': hashlib.sha256(conteudo).hexdigest(),
            'comprovante_consulta': {'empresa': 'A', 'nota': '000123', 'serie': '01',
                                      'sha256': hashlib.sha256(recibo.read_bytes()).hexdigest()},
        }
        self.page = SimpleNamespace(_tabela_pecas_aberta=True, _processo_cilia_confirmado={'placa': 'ABC1D23'})
        self.leitura = LeituraPecas([peca(marcado=True), peca('L2', 'P2', 'Peça dois', '1', '5', '5', True)], True)

    def executar(self):
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            relatorio = conferir_pedido(self.page, self.nota, leitura=self.leitura)
        self.saida = saida.getvalue()
        return relatorio

    def test_todas_corretas_preselecionadas_apta_so_para_revisao(self):
        r = self.executar()
        self.assertEqual(r.status, APTA)
        self.assertEqual(r.resumo['conferidas'], 2)
        self.assertTrue(r.comprovante_vinculado)
        self.assertIn('PROCESSO NÃO FINALIZADO', self.saida)
        self.assertEqual(self.nota.totais_nf['vFrete'], D('5.00'))
        self.assertNotEqual(r.totais['Soma dos itens XML (todos)'], self.nota.valor_total_nf)

    def test_checkbox_desmarcado_preservado_na_previa_sem_clique(self):
        self.leitura.pecas[0].checkbox_marcado = False
        r = self.executar()
        self.assertEqual(r.status, APTA)
        self.assertFalse(self.leitura.pecas[0].checkbox_marcado)
        self.assertEqual(r.resumo['conferidas'], 2)
        self.assertTrue(any('não marcada' in p for p in r.avisos))

    def test_checkbox_preselecionado_divergente_e_preservado(self):
        self.leitura.pecas[0].valor_total = D('26')
        r = self.executar()
        self.assertEqual(r.status, PENDENCIAS)
        self.assertTrue(self.leitura.pecas[0].checkbox_marcado)
        self.assertTrue(any('preexistente' in p for p in r.pendencias))

    def test_xml_ausente_nao_usa_lista_de_produtos_sem_comprovacao(self):
        self.nota.caminho_xml = None
        self.nota.produtos = [produto()]
        r = self.executar()
        self.assertEqual(r.status, FALHA)
        self.assertFalse(r.documentos['XML'])
        self.assertTrue(all(i.situacao == INSUFICIENTE for i in r.itens))

    def test_xml_outra_nf_ou_alterado_nao_e_aceito(self):
        self.nota.caminho_xml.write_bytes(xml_nfe(numero='456'))
        self.assertEqual(self.executar().status, FALHA)

    def test_comprovante_indisponivel(self):
        self.nota.caminho_comprovante = None
        r = self.executar()
        self.assertEqual(r.status, PENDENCIAS)
        self.assertFalse(r.documentos['Comprovante'])

    def test_comprovante_de_outra_nf_nao_e_vinculado(self):
        self.nota.origens['comprovante_consulta']['nota'] = '456'
        self.assertFalse(self.executar().comprovante_vinculado)

    def test_comprovante_alterado_nao_e_vinculado(self):
        self.nota.caminho_comprovante.write_bytes(b'%PDF-1.4\noutro documento\n%%EOF')
        self.assertFalse(self.executar().comprovante_vinculado)

    def test_multiplas_pendencias_relatorio_detalhado(self):
        self.leitura.pecas[0].quantidade = D('3')
        self.leitura.pecas[0].valor_total = D('99')
        self.nota.caminho_comprovante = None
        r = self.executar()
        self.assertEqual(r.resumo['divergencias_valor'], 1)
        self.assertEqual(r.resumo['divergencias_quantidade'], 1)
        self.assertIn('SITUAÇÃO DA CONFERÊNCIA: ' + PENDENCIAS, self.saida)

    def test_leitura_parcial_e_falha_nunca_apta(self):
        self.leitura.completa = False
        self.leitura.pendencias = ['Página não carregada']
        r = self.executar()
        self.assertEqual(r.status, FALHA)
        self.assertFalse(any(i.apta_checkbox for i in r.itens))

    def test_contexto_de_processo_nao_confirmado(self):
        self.page._processo_cilia_confirmado = {'placa': 'XYZ9Z99'}
        r = self.executar()
        self.assertEqual(r.status, FALHA)
        self.assertFalse(any(i.apta_checkbox for i in r.itens))

    def test_finalizacao_true_recusada_antes_de_qualquer_leitura(self):
        with patch.dict(os.environ, {'PERMITIR_FINALIZACAO': 'true'}):
            with self.assertRaises(FalhaEtapa):
                validar_finalizacao_bloqueada()

    def test_tolerancia_configurada_sem_justificativa_e_recusada(self):
        with patch.dict(os.environ, {'CONFERENCIA_TOLERANCIA_MONETARIA': '0.01',
                                     'CONFERENCIA_JUSTIFICATIVA_TOLERANCIA': ''}):
            with self.assertRaises(FalhaEtapa):
                self.executar()

    def test_total_cilia_divergente_impede_aptidao(self):
        self.leitura.totais['vNF'] = D('36')
        r = self.executar()
        self.assertEqual(r.status, PENDENCIAS)
        self.assertTrue(any('Total vNF' in p for p in r.pendencias))

    def test_checkbox_sem_estado_verificavel_impede_aptidao(self):
        self.leitura.pecas[0].checkbox_marcado = None
        r = self.executar()
        self.assertEqual(r.status, PENDENCIAS)

    def test_main_com_flag_finalizacao_nao_inicia_api_ou_navegador(self):
        from robo_cilia import main
        with patch.dict(os.environ, {'PERMITIR_FINALIZACAO': 'true'}), \
             patch('sys.argv', ['robo_cilia.py']), \
             patch('robo_cilia.consultar_nota_terminal') as consultar, \
             patch('robo_cilia.iniciar_camoufox') as abrir, \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(), 1)
        consultar.assert_not_called()
        abrir.assert_not_called()

    def test_modulos_de_conferencia_nao_contem_cliques_checks_ou_submit(self):
        for nome in ('conferencia_cilia.py', 'leitura_pecas_cilia.py', 'conferencia_pecas.py'):
            arvore = ast.parse(Path(nome).read_text(encoding='utf-8'))
            for no in ast.walk(arvore):
                if isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute):
                    self.assertNotIn(no.func.attr, {'click', 'check', 'uncheck', 'set_checked', 'submit'})


HTML = """<div role="dialog"><span id="total">2</span><span id="fim" hidden>Fim</span>
<div style="height:35px;overflow:auto"><table aria-busy="false"><tbody>
<tr id="L1"><td><input type="checkbox" id="CB1" onchange="window.gravacoes++"></td><td class="desc">Peça um</td>
<td class="qtd">2</td><td><div><span>P1</span></div></td><td class="unit">R$ 12,50</td><td class="valor">R$ 25,00</td></tr>
<tr id="L2"><td><input type="checkbox" id="CB2" checked onchange="window.gravacoes++"></td><td class="desc">Peça dois</td>
<td class="qtd">1</td><td><div><span>P2</span></div></td><td class="unit">R$ 5,00</td><td class="valor">R$ 5,00</td></tr>
</tbody></table></div>
<button type="submit" onclick="window.finalizacoes++">Finalizar</button>
</div><script>window.gravacoes=0;window.finalizacoes=0</script>"""


class LeituraDOMTest(unittest.TestCase):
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
        self.context.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8', body=HTML))
        self.page = self.context.new_page()
        self.page.goto('https://sistema.cilia.com.br/base')
        self.config = ConfiguracaoLeitura(descricao='.desc', quantidade='.qtd', valor_unitario='.unit',
                                          valor_total='.valor', total_linhas='#total', timeout_ms=500)

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.gravacoes'), 0)
        self.assertEqual(self.page.evaluate('window.finalizacoes'), 0)
        self.context.close()

    def ler(self, **kw):
        return ler_todas_pecas(self.page, config=self.config, **kw)

    def test_varias_linhas_inclusive_fora_da_area_visivel(self):
        r = self.ler()
        self.assertTrue(r.completa)
        self.assertEqual([p.codigo for p in r.pecas], ['P1', 'P2'])
        self.assertEqual(r.pecas[0].valor_total, D('25.00'))
        self.assertFalse(r.pecas[0].checkbox_marcado)
        self.assertTrue(r.pecas[1].checkbox_marcado)
        self.assertEqual([p.checkbox_identificador for p in r.pecas], ['CB1', 'CB2'])

    def test_falha_em_uma_linha_preserva_demais_e_reporta_incompletude(self):
        self.page.locator('#L2 .qtd').evaluate("e=>e.textContent='não disponível'")
        r = self.ler()
        self.assertFalse(r.completa)
        self.assertEqual(len(r.pecas), 2)
        self.assertIsNone(r.pecas[1].quantidade)

    def test_checkbox_auto_gravacao_nao_e_acionado(self):
        r = self.ler()
        self.assertTrue(r.completa)
        self.assertFalse(self.page.locator('#CB1').is_checked())
        self.assertTrue(self.page.locator('#CB2').is_checked())

    def test_id_linha_ausente_interrompe_completude(self):
        self.page.locator('#L2').evaluate("e=>e.removeAttribute('id')")
        self.assertFalse(self.ler().completa)

    def test_sem_prova_de_completude_nao_assume_todas_as_pecas(self):
        self.config.total_linhas = None
        self.assertFalse(self.ler().completa)

    def test_virtualizacao_sem_adaptador_nao_assume_todas_as_linhas(self):
        self.page.locator('#total').evaluate("e=>e.textContent='100'")
        self.assertFalse(self.ler().completa)

    def test_paginacao_com_adaptador_local_auditado_e_sem_cliques(self):
        self.page.locator('#L2').evaluate("e=>e.remove()")
        def pagina_seguinte(page):
            page.evaluate("""()=>{const r=document.querySelector('tr');r.id='L2';
                r.querySelector('span').textContent='P2';r.querySelector('input').id='CB2';}""")
        r = self.ler(paginar=pagina_seguinte)
        self.assertTrue(r.completa)
        self.assertEqual([p.identificador for p in r.pecas], ['L1', 'L2'])

    def test_paginacao_linhas_textualmente_iguais_mas_ids_distintos(self):
        self.page.locator('#L2').evaluate("e=>e.remove()")
        def pagina_seguinte(page):
            page.evaluate("""()=>{const r=document.querySelector('tr');r.id='L2';r.querySelector('input').id='CB2';}""")
        r = self.ler(paginar=pagina_seguinte)
        self.assertTrue(r.completa)
        self.assertEqual([p.identificador for p in r.pecas], ['L1', 'L2'])

    def test_ids_duplicados_e_checkbox_duplicado_sao_bloqueados(self):
        self.page.locator('#L2').evaluate("e=>e.id='L1'")
        self.assertFalse(self.ler().completa)

    def test_tabela_ainda_carregando_nao_conclui(self):
        self.page.locator('table').evaluate("e=>e.setAttribute('aria-busy','true')")
        self.assertFalse(self.ler().completa)

    def test_modo_auditado_nao_clica_em_finalizar_apos_conferencia(self):
        with tempfile.TemporaryDirectory() as pasta:
            nota = DadosNotaFiscal('123', serie='1', placa='ABC1D23', cnpj_empresa='00000000000001',
                                    seguradora='Tokio Marine', caminho_xml=Path(pasta) / 'nf.xml')
            nota.caminho_xml.write_bytes(xml_nfe())
            nota.origens['empresa_cilia'] = {'criterio': 'cnpj', 'id_cilia': 'C-1'}
            self.page._tabela_pecas_aberta = True
            self.page._processo_cilia_confirmado = {'placa': 'ABC1D23'}
            self.page._popup_pecas_elemento = self.page.locator('[role=dialog]').element_handle()
            self.page._tabela_pecas_elemento = self.page.locator('table').element_handle()
            with contextlib.redirect_stdout(io.StringIO()):
                r = conferir_pedido(self.page, nota, config=self.config)
            self.assertEqual(r.resumo['conferidas'], 2)
            self.assertEqual(r.status, PENDENCIAS)
            self.assertFalse(self.page.locator('#CB1').is_checked())
            self.assertTrue(self.page.locator('#CB2').is_checked())

    def test_substituicao_da_tabela_invalida_vinculo_ao_processo(self):
        self.page._tabela_pecas_elemento = self.page.locator('table').element_handle()
        self.page.locator('table').evaluate("t=>t.replaceWith(t.cloneNode(true))")
        r = self.ler()
        self.assertFalse(r.completa)
        self.assertTrue(any('substituída' in p for p in r.pendencias))


if __name__ == '__main__':
    unittest.main()
