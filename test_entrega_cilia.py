"""Confirmação de entrega somente em HTML e API fictícios."""
import base64
import contextlib
import hashlib
import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright
from cilia_consulta import FalhaEtapa
from conferencia_cilia import RelatorioConferencia
from notas_conference import DadosNotaFiscal
from entrega_cilia import obter_comprovante, solicitar_recebimento, executar, selecionar_data, BASE, BASE_DETALHES, RECEBEDOR, DATA, ANEXO, FINALIZAR, MARCAR_ENTREGUE_DETALHES
from test_fluxo_pecas import criar


class ContratoEntregaTest(unittest.TestCase):
    def test_envia_xml_antes_de_processar_nf_enviada_e_transporte(self):
        from decimal import Decimal
        from cilia_consulta import SeletoresCilia, _executar_status_por_peca

        nota = DadosNotaFiscal('123')
        chave = ('A', Decimal('10'))
        etapas = iter(('Aguardando NF', 'NF Enviada', 'Em transporte'))
        ordem = []
        abas = [Mock(), Mock(), Mock()]

        def ler(_aba, _seletores, _chaves, *, grupos, anunciar=True):
            status = next(etapas)
            grupos[status] = [chave]
            return {status: Mock()}

        def abrir_status(_aba, _clicar, status, _registro, _seletores):
            ordem.append(status[0])

        with patch('cilia_consulta._status_das_pecas', side_effect=ler), \
             patch('cilia_consulta._abrir_tabela_status', side_effect=abrir_status), \
             patch('anexo_nf_cilia.anexar_nota_fiscal', side_effect=lambda *args: ordem.append('XML')) as anexar:
            _executar_status_por_peca(Mock(), Mock(side_effect=abas), [0], [{}], Mock(), nota,
                                      SeletoresCilia(), {chave}, Mock(return_value=True), Mock(return_value=True))

        self.assertEqual(ordem, ['XML', 'NF Enviada', 'Em transporte'])
        self.assertEqual(anexar.call_args.args[-1], {chave})
        self.assertEqual(abas[-1]._pecas_do_status, {chave})
        self.assertEqual(nota.origens['pecas_pendentes_cilia'], {})

    def test_agrupa_anexadas_e_em_transporte_e_preserva_pendencias(self):
        from decimal import Decimal
        from cilia_consulta import SeletoresCilia, _executar_status_por_peca

        nota = DadosNotaFiscal('123')
        anexada, transporte, cancelada = [(codigo, Decimal('10')) for codigo in ('A', 'B', 'C')]
        novas_abas = [Mock(), Mock(), Mock()]
        principal = Mock()
        abrir = Mock(side_effect=novas_abas)
        preparar = Mock(return_value=True)
        aceitar = Mock(return_value=True)
        etapas = [
            {'Aguardando aprovação': [cancelada]},
            {'NF Anexada': [anexada], 'Em transporte': [transporte], 'Cancelado': [cancelada]},
            {'Em transporte': [anexada, transporte]},
        ]

        def ler(_aba, _seletores, _chaves, *, grupos, anunciar=True):
            grupos.update(etapas.pop(0))
            return {status: Mock() for status in grupos}

        with patch('cilia_consulta._status_das_pecas', side_effect=ler), \
             patch('cilia_consulta._abrir_tabela_status') as abrir_status:
            registro = _executar_status_por_peca(principal, abrir, [0, 1, 2], [{}, {}, {}], Mock(),
                                                 nota, SeletoresCilia(), {anexada, transporte, cancelada},
                                                 preparar, aceitar)
        self.assertEqual(registro, {})
        self.assertEqual(novas_abas[1]._pecas_do_status, {anexada})
        self.assertEqual(novas_abas[2]._pecas_do_status, {anexada, transporte})
        self.assertEqual([c.args[2][0] for c in abrir_status.call_args_list], ['NF Anexada', 'Em transporte'])
        self.assertEqual(nota.origens['pecas_pendentes_cilia'], {'C': 'Cancelado'})

    def test_peca_ja_entregue_em_oficina_so_confere(self):
        from decimal import Decimal
        from cilia_consulta import SeletoresCilia, _executar_status_por_peca

        nota = DadosNotaFiscal('123')
        chave = ('A', Decimal('10'))
        aba, preparar, aceitar = Mock(), Mock(), Mock()

        def ler(_aba, _seletores, _chaves, *, grupos=None, anunciar=True):
            if grupos is not None:
                grupos['Entregue na oficina'] = [chave]
            return {'Entregue na oficina': Mock()}

        with patch('cilia_consulta._status_das_pecas', side_effect=ler), \
             patch('cilia_consulta._abrir_tabela_status'), \
             patch('cilia_consulta._pecas_entregues', return_value={chave}):
            _executar_status_por_peca(Mock(), Mock(return_value=aba), [0], [{}], Mock(),
                                      nota, SeletoresCilia(), {chave}, preparar, aceitar)
        self.assertEqual(aba._resultado_status_pecas, 'entrega_ja_realizada')
        preparar.assert_not_called()
        aceitar.assert_not_called()

    def test_hora_de_hoje_fica_antes_do_minuto_atual(self):
        from entrega_cilia import sortear_horario_entrega

        agora = datetime(2026, 12, 1, 14, 29)
        with patch('entrega_cilia.randint', side_effect=lambda _, fim: fim) as sorteio:
            self.assertEqual(sortear_horario_entrega(agora.date(), agora), '14:28')
            sorteio.assert_called_once_with(480, 868)

    def test_data_passada_mantem_intervalo_e_hoje_antes_das_oito_bloqueia(self):
        from entrega_cilia import sortear_horario_entrega

        agora = datetime(2026, 12, 1, 7, 59)
        with patch('entrega_cilia.randint', return_value=1080) as sorteio:
            self.assertEqual(sortear_horario_entrega(date(2026, 11, 30), agora), '18:00')
            sorteio.assert_called_once_with(480, 1080)
        with self.assertRaisesRegex(FalhaEtapa, 'ainda não há horário válido'):
            sortear_horario_entrega(agora.date(), agora)
        with self.assertRaisesRegex(FalhaEtapa, 'no futuro'):
            sortear_horario_entrega(date(2026, 12, 2), agora)

    def test_fluxo_nbs_false_encaminha_para_preparar_entrega(self):
        from robo_cilia import executar_fluxo_completo
        nota=DadosNotaFiscal('123',placa='ABC1234')
        nota.origens['nbs_direto']=True
        nota.origens['codigo_interno_conference']='26757'
        relatorio=RelatorioConferencia(leitura_completa=True)
        page=Mock()
        with patch.dict(os.environ,{'PERMITIR_FINALIZACAO':'false'}), \
             patch('sys.argv',['robo_cilia.py','--camoufox','--finalizar-entrega','--verificar-nota']), \
             patch('robo_cilia.validar_correspondencia'),patch('robo_cilia.pesquisar_placa'), \
             patch('selecao_valores_pdf.comparar_e_selecionar_valores',return_value=relatorio) as comparar, \
             patch('entrega_cilia.executar',return_value='entrega_preparada') as preparar, \
             patch('robo_cilia.verificar_nota') as verificar:
            self.assertEqual(executar_fluxo_completo(Mock(),page,dados_nota=nota),('entrega_preparada',page))
        comparar.assert_called_once_with(page,nota,permitir_entrega=True)
        preparar.assert_called_once_with(page,nota,relatorio)
        verificar.assert_not_called()

    def test_checa_conference_depois_de_enviar_entrega(self):
        from robo_cilia import main

        nota = DadosNotaFiscal('123', placa='ABC1234')
        nota.origens['nbs_direto'] = True
        nota.origens['codigo_interno_conference'] = '26757'
        page = Mock()
        etapas = Mock()
        etapas.fluxo.return_value = ('entrega_enviada', page)
        etapas.verificar.return_value = (200, b'{"codigo":1}')

        def iniciar(pilha):
            pilha.callback(etapas.fechar)
            return Mock(), page

        with patch.dict(os.environ, {'PERMITIR_FINALIZACAO': 'true', 'CONFERENCE_API_TOKEN': 'token-teste'}), \
             patch('sys.argv', ['robo_cilia.py', '--finalizar-entrega', '--verificar-nota']), \
             patch('robo_cilia.consultar_nota_terminal', return_value=nota), \
             patch('robo_cilia.validar_correspondencia'), patch('robo_cilia.iniciar_camoufox', side_effect=iniciar), \
             patch('robo_cilia.garantir_sessao'), patch('robo_cilia.aguardar_empresas'), \
             patch('robo_cilia.preparar_empresa_nota'), patch('robo_cilia.MetricasExecucao'), \
             patch('robo_cilia.executar_fluxo_completo', etapas.fluxo), \
             patch('conference_api._transporte', etapas.verificar), patch('robo_cilia.manter_tela_aberta') as manter:
            self.assertEqual(main(), 0)
        self.assertEqual([chamada[0] for chamada in etapas.mock_calls], ['fluxo', 'fechar', 'verificar'])
        etapas.verificar.assert_called_once_with('checar_nota_fiscal', 'token-teste', {'codigo': '26757'}, 30)
        manter.assert_not_called()

    def test_data_e_nome_informados_sem_inferir(self):
        self.assertEqual(solicitar_recebimento(Mock(side_effect=[' Maria Silva ','12/11/2026'])),
                         ('Maria Silva',date(2026,11,12)))

    def test_data_inexistente_e_nome_vazio_bloqueiam(self):
        for respostas in (['','12/11/2026'],['Maria','31/02/2026']):
            with self.subTest(respostas=respostas), self.assertRaises(FalhaEtapa):
                solicitar_recebimento(Mock(side_effect=respostas))

    def test_consulta_por_empresa_conference_cnpj_exato_nf_serie(self):
        api=Mock()
        api.consultar_empresas.return_value=[{'codigo':'73','descricao':'Empresa teste','cnpj':'00000000000001'}]
        api.consultar_comprovante_entrega.return_value=base64.b64encode(b'%PDF-1.4\nmock\n%%EOF').decode()
        nota=DadosNotaFiscal('27159',serie='1',empresa_erp='11',cnpj_empresa='00000000000001')
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ,{'CONFERENCE_API_TOKEN':'ficticio'}):
            p=obter_comprovante(nota,api=api,pasta=pasta)
            self.assertTrue(p.exists())
        api.consultar_comprovante_entrega.assert_called_once_with('73','27159','1')
        self.assertEqual(len(api.method_calls),2)

    def test_cnpj_duplicado_bloqueia_sem_buscar_comprovante(self):
        api=Mock()
        api.consultar_empresas.return_value=[{'codigo':str(i),'descricao':'Teste','cnpj':'00000000000001'} for i in (1,2)]
        with patch.dict(os.environ,{'CONFERENCE_API_TOKEN':'ficticio'}),self.assertRaises(FalhaEtapa):
            obter_comprovante(DadosNotaFiscal('123',cnpj_empresa='00000000000001'),api=api)
        api.consultar_comprovante_entrega.assert_not_called()


class TelaEntregaTest(unittest.TestCase):
    def test_anexa_nf_com_titulo_fora_do_conteudo_e_sem_xpath_absoluto(self):
        from decimal import Decimal
        from anexo_nf_cilia import anexar_nota_fiscal

        self.page.set_content("""
            <button id="abrir" onclick="document.querySelector('section').hidden=false">Aguardando NF</button>
            <section hidden>
              <header><span>Peças aguardando nota fiscal</span></header>
              <main>
                <label><strong>Clique para localizar</strong> ou arraste o arquivo
                  <input id="arquivo" type="file" hidden onchange="
                    document.querySelector('output').textContent=this.files[0].name;
                    window.arquivo=this.files[0].type">
                </label>
                <output></output>
                <table><tbody>
                  <tr><td><div><label><input id="alvo" type="checkbox">
                    <span><span>Selecionar</span></span></label></div></td>
                    <td>Aguardando NF</td><td>1</td><td><div><span>52045824</span></div></td></tr>
                  <tr><td><input id="outra" type="checkbox"></td>
                    <td>Aguardando NF</td><td>1</td><td><div><span>999</span></div></td></tr>
                </tbody></table>
              </main>
              <footer><button onclick="window.enviado=true; this.closest('section').hidden=true">
                Alterar status da tarefa</button></footer>
            </section>
        """)
        with patch('anexo_nf_cilia.identificar_resultado'):
            anexar_nota_fiscal(self.page, lambda _, elemento: elemento.click(),
                              self.page.locator('#abrir'), self.nota, {},
                              {('52045824', Decimal('244.17'))})
        self.assertTrue(self.page.evaluate('window.enviado'))
        self.assertEqual(self.page.evaluate('window.arquivo'), 'application/xml')
        self.assertEqual(self.page.locator('output').text_content(), 'nf.xml')
        self.assertTrue(self.page.locator('#alvo').is_checked())
        self.assertFalse(self.page.locator('#outra').is_checked())

    def test_tabela_geral_localiza_pecas_da_nf_antes_de_escolher_status(self):
        from decimal import Decimal
        from cilia_consulta import SeletoresCilia, _status_das_pecas

        rows = [('Ag. Aprovação', 'OUTRA', '195,96'),
                ('Entregue na Oficina', '52181830', '200,00'),
                ('Em transporte', '52-181830', '195,96'),
                ('NF Anexada', '100261844', '1.592,97')]
        corpo = ''.join(f'''<tr><td><button class="orders-order-table-pieces__status">
            <span class="el-tag__content">{status}</span></button></td>
            <td>1</td><td>{codigo}</td><td>Descrição</td><td>Fornecedor</td><td>R$ {valor}</td></tr>'''
            for status, codigo, valor in rows)
        self.page.set_content(f'<table data-testid="orders-order-table-pieces"><tbody>{corpo}</tbody></table>')
        seletores = SeletoresCilia()
        self.assertEqual(_status_das_pecas(self.page, seletores, {('OUTRA', Decimal('1.00'))}), {})
        encontrados = _status_das_pecas(self.page, seletores, {
            ('52181830', Decimal('195.96')), ('100261844', Decimal('1592.97'))})
        self.assertEqual(set(encontrados), {'Em transporte', 'NF Anexada'})
        self.assertEqual(encontrados['Em transporte'].locator('xpath=ancestor::tr/td[3]').inner_text(), '52-181830')

    def test_status_impeditivos_priorizam_aprovacao_e_exigem_a_mesma_nf(self):
        from cilia_consulta import NotaComStatusImpeditivo, SeletoresCilia, _verificar_status_impeditivos

        casos = (
            ('123', '123', 'Aguardando aprovação', ['Ag. Aprovação']),
            ('999', '123', 'Entregue na oficina', ['Ag. Aprovação', 'Entregue na Oficina']),
            ('999', '888', None, ['Ag. Aprovação', 'Entregue na Oficina']),
        )
        seletores = SeletoresCilia()
        for nf_aprovacao, nf_oficina, motivo, esperados in casos:
            with self.subTest(motivo=motivo):
                aberturas = []

                def abrir(indice):
                    aba = self.browser.new_page()
                    self.addCleanup(aba.close)
                    status, numero = [('Entregue na Oficina', nf_oficina), ('Ag. Aprovação', nf_aprovacao)][indice]
                    aba.set_content(f'''<table data-testid="orders-order-table-pieces"><tbody><tr><td>
                        <button class="orders-order-table-pieces__status"
                            onclick="document.querySelector('section').hidden=false">
                            <span class="el-tag__content">{status}</span>
                        </button></td></tr></tbody></table>
                        <section role="dialog" hidden><table><tbody><tr><td>
                          <span title="Nº: {numero}">NF de Venda</span>
                        </td></tr></tbody></table></section>''')
                    return aba

                def clicar(aba, botao):
                    aberturas.append(botao.inner_text().strip())
                    botao.click()

                argumentos = (abrir, [0, 1], [{}, {}], clicar, self.nota, seletores)
                if motivo:
                    with self.assertRaisesRegex(NotaComStatusImpeditivo, motivo):
                        _verificar_status_impeditivos(*argumentos)
                else:
                    _verificar_status_impeditivos(*argumentos)
                self.assertEqual(aberturas, esperados)

    def test_tabela_espera_linhas_e_fim_do_carregamento_sem_pausa_fixa(self):
        from cilia_consulta import SeletoresCilia, _abrir_tabela_status

        self.page.set_content('''<button>Abrir</button><section role="dialog" hidden>
            <div class="el-loading-mask">Carregando</div>
            <table><tbody></tbody></table></section>
            <script>document.querySelector('button').onclick = () => {
                const popup = document.querySelector('section');
                popup.hidden = false;
                setTimeout(() => {
                    popup.querySelector('tbody').innerHTML = '<tr><td>Peça disponível</td></tr>';
                    popup.querySelector('.el-loading-mask').remove();
                }, 250);
            };</script>''')
        with patch.object(self.page, 'wait_for_timeout', wraps=self.page.wait_for_timeout) as espera:
            _abrir_tabela_status(self.page, lambda _, botao: botao.click(),
                                 ('NF Anexada', self.page.get_by_role('button')), {},
                                 SeletoresCilia(timeout_popup_ms=2000))
        self.assertEqual(self.page._tabela_pecas_elemento.inner_text(), 'Peça disponível')
        self.assertTrue(all(chamada.args[0] <= 100 for chamada in espera.call_args_list))

    def test_busca_entrega_resultados_novos_sem_pausa_fixa(self):
        from cilia_consulta import SeletoresCilia, _esperar_resultados

        self.page.set_content('<section id="lista"><a>Placa: ABC1234</a></section>')
        nota = DadosNotaFiscal('123', placa='ABC1234')
        nota.origens.update(nbs_direto=True, nbs_documento_validado=True)
        seletores = SeletoresCilia(lista_resultados='#lista', cartao='a', timeout_resultados_ms=1000)
        with patch.object(self.page, 'wait_for_timeout') as espera:
            cartoes = _esperar_resultados(self.page, seletores, anteriores=['Placa: ABC9999'],
                                          dados_nota=nota, rede={'pendentes': set(), 'concluida': True})
        self.assertEqual([cartao.inner_text() for cartao in cartoes], ['Placa: ABC1234'])
        espera.assert_not_called()

    def test_iniciar_entrega_confirma_uma_vez_e_fecha_tabela(self):
        from entrega_cilia import iniciar_entrega, INICIAR_ENTREGA, CONFIRMAR_INICIO, FECHAR_TABELA

        root=ET.Element('html')
        criar(root, FECHAR_TABELA.rsplit('/header',1)[0], id='tabela')
        criar(root, FECHAR_TABELA, onclick="document.querySelector('#tabela').hidden=true").text='Fechar'
        criar(root, INICIAR_ENTREGA, onclick="document.querySelector('#sim').hidden=false").text='Iniciar entrega'
        criar(root, CONFIRMAR_INICIO, id='sim', hidden='hidden',
              onclick="window.inicios=(window.inicios||0)+1;this.hidden=true").text='Sim, iniciar entrega'
        self.page.set_content(ET.tostring(root,encoding='unicode',method='html'))
        self.page._popup_pecas_elemento=self.page.locator('#tabela').element_handle()
        self.page._validar_inicio_entrega=Mock(return_value=1)
        self.assertTrue(iniciar_entrega(self.page,self.relatorio))
        self.assertEqual(self.page.evaluate('window.inicios'),1)
        self.assertFalse(self.page.locator('#tabela').is_visible())

    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start()
        cls.browser=cls.p.chromium.launch(channel='chrome',headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.p.stop()

    def setUp(self):
        self.page=self.browser.new_page();self.addCleanup(self.page.close)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.amb=patch.dict(os.environ,{'PERMITIR_FINALIZACAO':'true','CONFERENCE_API_TOKEN':'ficticio'})
        self.amb.start();self.addCleanup(self.amb.stop)
        self.argv=patch('sys.argv',['robo_cilia.py','--camoufox','--finalizar-entrega'])
        self.argv.start();self.addCleanup(self.argv.stop)
        root=ET.Element('html')
        criar(root,MARCAR_ENTREGUE_DETALHES,id='marcar',type='button').text='Marcar como entregue'
        criar(root,RECEBEDOR.replace(BASE, BASE_DETALHES),id='nome')
        criar(root,DATA.replace(BASE, BASE_DETALHES),id='data',type='text')
        criar(root,ANEXO.replace(BASE, BASE_DETALHES),id='drag')
        criar(root,FINALIZAR.replace(BASE, BASE_DETALHES),id='sim')
        criar(root,'xpath='+BASE_DETALHES,id='confirmar',style='display:none')
        self.page.set_content(ET.tostring(root,encoding='unicode',method='html'))
        self.page.evaluate('''()=>{
            const confirmar=document.querySelector('#confirmar');
            const popup=confirmar.parentElement.parentElement.parentElement.parentElement;popup.id='popup';
            const b=document.querySelector('#marcar');
            b.onclick=()=>{confirmar.style.display='block';window.abertas++;};
            const drag=document.querySelector('#drag');drag.className='el-upload-dragger';
            drag.textContent='Clique para adicionar comprovante de entrega';
            const pai=drag.parentElement;pai.className='el-upload';
            pai.insertAdjacentHTML('beforeend','<input type=file id=arquivo style="display:none">');
            window.cliquesUpload=0;
            drag.onclick=()=>{window.cliquesUpload++;document.querySelector('#arquivo').click();};
            document.querySelector('#arquivo').onchange=e=>{
                const li=document.createElement('li');li.className='el-upload-list__item is-success';
                li.textContent=e.target.files[0].name;confirmar.append(li);};
            const sim=document.querySelector('#sim');sim.textContent='Sim, finalizar entrega';
            sim.parentElement.onclick=()=>{window.finais++;confirmar.style.display='none';};
            window.abertas=0;window.finais=0;}''')
        self.page.evaluate('''()=>{
            const campo=document.querySelector('#data');campo.readOnly=true;
            const painel=document.createElement('div');painel.className='el-picker-panel';
            painel.style.display='none';document.body.append(painel);
            window.ano=2026;window.mes=10;window.diaBloqueado=0;
            window.renderCalendario=()=>{
                const nomes=['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
                painel.innerHTML='<span class="el-date-picker__header-label">'+window.ano+'</span>'+
                    '<span class="el-date-picker__header-label">'+nomes[window.mes]+'</span>'+
                    '<button aria-label="Mês anterior">Anterior</button><button aria-label="Próximo mês">Próximo</button>'+
                    '<table class="el-date-table"><tbody><tr><td class="prev-month"><span class="el-date-table-cell__text">12</span></td></tr></tbody></table>';
                painel.querySelectorAll('button').forEach((b,i)=>b.onclick=()=>{
                    const d=new Date(window.ano,window.mes+(i?1:-1),1);window.ano=d.getFullYear();window.mes=d.getMonth();window.renderCalendario();});
                painel.insertAdjacentHTML('beforeend','<input placeholder="Selecione a hora"><div class="el-time-panel" hidden><button class="el-time-panel__btn confirm">Confirmar</button></div><button class="confirmar-data">OK</button>');
                const seletor=painel.querySelector('.el-time-panel');
                const escolhas=['00','00'];
                [24,60].forEach((total,coluna)=>{
                    const lista=document.createElement('ul');lista.className='el-time-spinner__list';
                    for(let i=0;i<total;i++){
                        const item=document.createElement('li');item.className='el-time-spinner__item';item.textContent=String(i).padStart(2,'0');
                        item.onclick=()=>escolhas[coluna]=item.textContent;lista.append(item);
                    }
                    seletor.insertBefore(lista,seletor.querySelector('button'));
                });
                painel.querySelector('input').onclick=()=>seletor.hidden=false;
                seletor.querySelector('button').onclick=()=>{campo.value+=' '+escolhas.join(':');seletor.hidden=true;};
                painel.querySelector('.confirmar-data').onclick=()=>painel.style.display='none';
                const tr=painel.querySelector('tr');
                for(let d=1;d<=new Date(window.ano,window.mes+1,0).getDate();d++){
                    const td=document.createElement('td');td.className=d===window.diaBloqueado?'normal disabled':'available';
                    td.innerHTML='<span class="el-date-table-cell__text">'+d+'</span>';
                    td.onclick=()=>{if(td.classList.contains('disabled'))return;
                        campo.value=window.ano+'-'+String(window.mes+1).padStart(2,'0')+'-'+String(d).padStart(2,'0');
                    };tr.append(td);
                }
            };
            campo.onclick=()=>{window.renderCalendario();painel.style.display='block';};
        }''')
        self.page._popup_pecas_elemento=self.page.locator('#popup').element_handle()
        self.validar=Mock(return_value=1)
        self.page._validar_entrega_conferida=self.validar
        xml=Path(self.tmp.name)/'nf.xml';xml.write_bytes(b'xml ficticio')
        pdf=Path(self.tmp.name)/'nf.pdf';pdf.write_bytes(b'%PDF-1.4\nficticio\n%%EOF')
        self.nota=DadosNotaFiscal('123',serie='1',cnpj_empresa='00000000000001',caminho_xml=xml,caminho_pdf=pdf)
        self.nota.origens.update(sha256_xml=hashlib.sha256(xml.read_bytes()).hexdigest(),
                                sha256_pdf=hashlib.sha256(pdf.read_bytes()).hexdigest())
        self.api=Mock()
        self.api.consultar_empresas.return_value=[{'codigo':'73','descricao':'Teste','cnpj':'00000000000001'}]
        self.api.consultar_comprovante_entrega.return_value=base64.b64encode(b'%PDF-1.4\nrecibo\n%%EOF').decode()
        self.relatorio=RelatorioConferencia(leitura_completa=True)

    def rodar(self):
        with contextlib.redirect_stdout(io.StringIO()), patch('entrega_cilia.randint', return_value=485):
            return executar(self.page,self.nota,self.relatorio,api=self.api,pasta=self.tmp.name,
                            entrada=Mock(side_effect=['Maria Silva','12/11/2026']))

    def test_preenche_anexa_e_envia_uma_vez(self):
        with patch('sys.argv', ['robo_cilia.py', '--finalizar-entrega', '--verificar-nota']):
            self.assertEqual(self.rodar(),'entrega_enviada')
        self.assertEqual(self.page.locator('#nome').input_value(),'Maria Silva')
        self.assertEqual(self.page.locator('#data').input_value(),'2026-11-12 08:05')
        self.assertEqual(self.page.evaluate('window.finais'),1)
        self.assertEqual(self.page.evaluate('window.cliquesUpload'),1)
        self.assertEqual(self.validar.call_count, 2)
        with self.assertRaises(FalhaEtapa):self.rodar()
        self.assertEqual(self.page.evaluate('window.finais'),1)

    def test_false_preenche_tudo_e_bloqueia_so_ultimo_clique(self):
        with patch.dict(os.environ,{'PERMITIR_FINALIZACAO':'false'}):
            self.assertEqual(self.rodar(),'entrega_preparada')
        self.assertEqual(self.page.evaluate('window.abertas'),1)
        self.assertEqual(self.page.locator('#nome').input_value(),'Maria Silva')
        self.assertEqual(self.page.locator('#data').input_value(),'2026-11-12 08:05')

        self.assertEqual(self.page.locator('.el-upload-list__item.is-success').count(),1)
        self.assertTrue(self.page.locator('#confirmar').is_visible())
        self.assertEqual(self.page.evaluate('window.finais'),0)
        self.assertFalse(getattr(self.page,'_entrega_enviada',False))
        self.api.consultar_comprovante_entrega.assert_called_once()

    def test_finaliza_sem_anexo_quando_api_nao_tem_comprovante(self):
        self.api.consultar_comprovante_entrega.return_value = None
        self.nota.caminho_comprovante = Path('comprovante-antigo.jpg')
        self.assertEqual(self.rodar(), 'entrega_enviada')
        self.assertEqual(self.page.locator('#nome').input_value(), 'Maria Silva')
        self.assertEqual(self.page.locator('#data').input_value(), '2026-11-12 08:05')
        self.assertEqual(self.page.evaluate('window.cliquesUpload'), 0)
        self.assertEqual(self.page.evaluate('window.finais'), 1)
        self.assertIsNone(self.nota.caminho_comprovante)

    def test_falha_na_consulta_do_comprovante_bloqueia_finalizacao(self):
        from conference_api import ErroTimeout

        self.api.consultar_comprovante_entrega.side_effect = ErroTimeout('Consulta expirou.')
        with self.assertRaisesRegex(FalhaEtapa, 'Comprovante não obtido'):
            self.rodar()
        self.assertEqual(self.page.evaluate('window.finais'), 0)

    def test_comprovante_jpeg_confirmado_por_miniatura_sem_nome(self):
        self.api.consultar_comprovante_entrega.return_value = base64.b64encode(b'\xff\xd8\xff\xd9').decode()
        self.page.locator('#arquivo').evaluate("""campo => {
            campo.onchange = event => {
                const item = document.createElement('li');
                item.className = 'el-upload-list__item is-success';
                const imagem = document.createElement('img');
                imagem.className = 'el-upload-list__item-thumbnail';
                imagem.src = URL.createObjectURL(event.target.files[0]);
                item.append(imagem);
                document.querySelector('#confirmar').append(item);
            };
        }""")
        self.assertEqual(self.rodar(), 'entrega_enviada')
        self.assertEqual(self.page.evaluate('window.finais'), 1)

    def test_finaliza_pelo_xpath_com_anexo_pronto_para_envio_no_formulario(self):
        self.page.locator('#arquivo').evaluate("""campo => {
            campo.onchange = event => {
                const item = document.createElement('li');
                item.className = 'el-upload-list__item is-ready';
                item.title = event.target.files[0].name;
                const modal = document.querySelector('#confirmar');
                modal.append(item);
                modal.insertAdjacentHTML('afterbegin',
                    '<button onclick="window.finais += 100">Sim, finalizar entrega</button>');
            };
        }""")
        self.assertEqual(self.rodar(), 'entrega_enviada')
        self.assertEqual(self.page.evaluate('window.finais'), 1)

    def test_clica_span_exato_com_nome_do_comprovante_fora_da_lista(self):
        from playwright.sync_api import Locator, TimeoutError

        self.page.locator('#sim').evaluate("""legenda => {
            legenda.textContent = ' Sim, finalizar entrega';
            legenda.parentElement.insertAdjacentHTML('beforeend', '<i>check</i>');
        }""")
        self.page.locator('#arquivo').evaluate("""campo => {
            campo.onchange = event => {
                const nome = document.createElement('span');
                nome.textContent = event.target.files[0].name;
                document.querySelector('#confirmar').append(nome);
            };
        }""")
        esperar = Locator.wait_for

        def sem_lista(alvo, **opcoes):
            if opcoes.get('timeout') == 30000:
                raise TimeoutError('O comprovante está no campo do formulário.')
            return esperar(alvo, **opcoes)

        with patch.object(Locator, 'wait_for', sem_lista):
            self.assertEqual(self.rodar(), 'entrega_enviada')
        self.assertEqual(self.page.evaluate('window.finais'), 1)

    def test_sem_flag_nao_prepara_entrega(self):
        with patch('sys.argv',['robo_cilia.py','--camoufox']),self.assertRaises(FalhaEtapa):self.rodar()
        self.assertEqual(self.page.evaluate('window.abertas'),0)
        self.api.consultar_empresas.assert_not_called()

    def test_xpath_de_entrega_apontando_para_outra_acao_bloqueia(self):
        self.page.locator('#marcar').evaluate("e=>e.textContent='Iniciar entrega'")
        with self.assertRaisesRegex(FalhaEtapa,'outra ação'):self.rodar()
        self.assertEqual(self.page.evaluate('window.abertas'),0)

    def test_xpath_de_finalizacao_errado_informa_a_etapa_do_clique(self):
        self.page.locator('#sim').evaluate("e => e.textContent = 'Cancelar'")
        with self.assertRaisesRegex(FalhaEtapa, 'aponta para outro botão') as falha:
            self.rodar()
        self.assertEqual(falha.exception.etapa, 'localizar e clicar em Sim, finalizar entrega')
        self.assertEqual(self.page.evaluate('window.finais'), 0)

    def test_permissao_revogada_antes_do_clique_preserva_janela(self):
        def informar(entrada):
            os.environ['PERMITIR_FINALIZACAO'] = 'false'
            return solicitar_recebimento(entrada)

        with patch('entrega_cilia.solicitar_recebimento', side_effect=informar):
            self.assertEqual(self.rodar(),'entrega_preparada')
        self.assertEqual(self.page.evaluate('window.finais'),0)

    def test_conferencia_pendente_nao_abre_entrega(self):
        self.relatorio.pendencias.append('Peça divergente')
        with self.assertRaises(FalhaEtapa):self.rodar()
        self.assertEqual(self.page.evaluate('window.abertas'),0)

    def test_finaliza_sem_reabrir_tabela_depois_do_upload(self):
        self.validar.side_effect = [1, 1, FalhaEtapa('Pop-up do processo mudou')]
        self.assertEqual(self.rodar(), 'entrega_enviada')
        self.assertEqual(self.validar.call_count, 2)
        self.assertEqual(self.page.evaluate('window.finais'), 1)

    def test_documento_alterado_bloqueia_antes_de_abrir_modal(self):
        self.nota.caminho_pdf.write_bytes(b'outro PDF')
        with self.assertRaises(FalhaEtapa):self.rodar()
        self.assertEqual(self.page.evaluate('window.abertas'),0)

    def test_upload_sem_confirmacao_nao_finaliza(self):
        from playwright.sync_api import Locator, TimeoutError
        original=Locator.wait_for
        def esperar(alvo,*args,**kwargs):
            if kwargs.get('timeout')==30000:raise TimeoutError('mock sem sucesso')
            return original(alvo,*args,**kwargs)
        self.page.locator('#arquivo').evaluate('e=>e.onchange=null')
        with patch.object(Locator,'wait_for',esperar),self.assertRaisesRegex(FalhaEtapa,'não confirmou o upload'):
            self.rodar()
        self.assertEqual(self.page.evaluate('window.finais'),0)

    def test_calendario_navega_mes_e_ano_sem_digitar(self):
        self.page.locator('#marcar').click()
        for alvo in (date(2025,12,12),date(2026,2,28),date(2027,1,5)):
            with self.subTest(alvo=alvo):
                self.assertEqual(selecionar_data(self.page,self.page.locator('#data'),alvo),alvo.isoformat())

    def test_dia_desabilitado_bloqueia_antes_de_upload(self):
        self.page.evaluate('window.diaBloqueado=12')
        with self.assertRaisesRegex(FalhaEtapa,'Dia solicitado'):
            self.rodar()
        self.assertEqual(self.page.evaluate('window.cliquesUpload'),0)
        self.assertEqual(self.page.evaluate('window.finais'),0)

    def test_calendario_com_hora_e_botao_ok(self):
        self.page.locator('#marcar').click()
        self.page.evaluate('''()=>{
            const render=window.renderCalendario;
            window.renderCalendario=()=>{
                render();const p=document.querySelector('.el-picker-panel');
                p.querySelector('.confirmar-data').remove();
                p.querySelectorAll('td.available').forEach(td=>td.onclick=()=>{window.dia=td.textContent;});
                const ok=document.createElement('button');ok.textContent='OK';
                ok.onclick=()=>{document.querySelector('#data').value=window.ano+'-'+String(window.mes+1).padStart(2,'0')+'-'+String(window.dia).padStart(2,'0')+' 14:30:00';p.style.display='none';};
                p.append(ok);
            };
        }''')
        self.assertEqual(selecionar_data(self.page,self.page.locator('#data'),date(2026,11,16)),
                         '2026-11-16 14:30:00')
