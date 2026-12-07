"""Páginas interceptadas localmente: nenhum login ou CAPTCHA real é executado."""
import contextlib
import ast
import csv
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import ANY, patch
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright
from notas_conference import DadosNotaFiscal
from metricas import MetricasExecucao
from analisar_metricas import resumir
from robo_cilia import (
    Empresa, FalhaFluxo, PORTAL, PROFILE_DIR, aguardar_acesso, aguardar_empresas,
    clicar, detectar_estado, escolher_empresa, garantir_sessao, iniciar_navegador, ler_empresas,
    main, obter_credenciais, selecionar_empresa, sessao_esta_autenticada, confirmar_sessao,
    fazer_login,
)

FORMULARIO = '''<div id="login"><div class="messages"></div><form id="loginform">
    <input id="user_cpf"><input id="user_password" type="password">
    <button id="btn_login_user" type="button">Entrar</button></form></div>'''
EMPRESAS = '''<ul id="account_results" style="height:40px;overflow:auto">
    <li><a class="select_account_id" data-id="a"><b>Empresa A</b><small>111</small></a></li>
    <li style="margin-top:300px"><a class="select_account_id" data-id="b"><b>Empresa B</b><small>222</small></a></li></ul>'''
AUTENTICADA = '<nav><a href="/users/sign_out">Sair</a></nav><main>Área de teste</main>'
CAPTCHA = FORMULARIO + '<iframe src="/recaptcha/api2/anchor?size=normal"></iframe>'
SCRIPT_LOGIN = '''<script>
    document.addEventListener('click', async e => {
        if (e.target.id !== 'btn_login_user') return;
        window.valoresEnviados = [document.querySelector('#user_cpf').value, document.querySelector('#user_password').value];
        try {
            const r = await fetch('/api/users/sign_in', {method:'POST', body:'teste-local'});
            document.querySelector('main').innerHTML = await r.text();
        } catch (_) { /* O teste de rede é observado pelo robô. */ }
    });
</script>'''


class RoboTest(unittest.TestCase):
    def preparar_confirmacao(self, avancar=True):
        self.page.goto(PORTAL)
        self.page.evaluate("history.replaceState({}, '', '/users/ask')")
        self.page.set_content('''<div></div><div><div><form><main><div>
            <div></div><div></div><div><input type="radio" checked>SIM</div>
            <div><input type="password"></div><div><input type="button" value="Entrar"></div>
            </div></main></form></div></div>''')
        self.page.evaluate("""avancar => {
            window.enviosConfirmacao=0;
            document.querySelector('[type=button]').onclick=()=>{
                window.enviosConfirmacao++;
                window.senhaRecebida=document.querySelector('[type=password]').value;
                if(avancar){history.replaceState({}, '', '/base#/orders?page=1&per_page=10');document.body.innerHTML='<main>Pedidos</main>';}
            };
        }""", avancar)

    def test_confirmacao_sessao_preenche_senha_e_envia_uma_vez(self):
        self.preparar_confirmacao()
        self.assertEqual(detectar_estado(self.page), "confirmar_sessao")
        with patch("getpass.getpass", side_effect=AssertionError("Reutilizar senha")):
            self.assertEqual(confirmar_sessao(self.page, senha="senha-ficticia"), "autenticada")
        self.assertEqual(self.page.evaluate("window.enviosConfirmacao"), 1)
        self.assertEqual(self.page.evaluate("window.senhaRecebida"), "senha-ficticia")

    def test_confirmacao_sem_avanco_nao_reenvia(self):
        self.preparar_confirmacao(avancar=False)
        with patch("robo_cilia.TIMEOUT_CAPTCHA", 0.3), self.assertRaises(FalhaFluxo):
            confirmar_sessao(self.page, senha="senha-ficticia")
        self.assertEqual(self.page.evaluate("window.enviosConfirmacao"), 1)

    def test_acesso_direto_pedidos_pula_confirmacao(self):
        self.page.goto(PORTAL)
        self.page.set_content('<main>Pedidos</main>')
        self.page.evaluate("history.replaceState({}, '', '/base#/orders?page=1&per_page=10')")
        with patch("robo_cilia.confirmar_sessao", side_effect=AssertionError("Não confirmar")):
            self.assertEqual(aguardar_acesso(self.page, timeout=1), "autenticada")

    @classmethod
    def setUpClass(cls):
        cls.p = sync_playwright().start()
        cls.browser = cls.p.chromium.launch(channel="chrome", headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.p.stop()

    def setUp(self):
        self.inicial, self.destino = FORMULARIO, EMPRESAS
        self.status, self.envios, self.navegacoes = 200, 0, 0
        self.rede_falha = False
        self.context = self.browser.new_context()
        self.context.route("**/*", self.rota)
        self.page = self.context.new_page()
        self.page.set_default_timeout(2000)

    def tearDown(self):
        self.context.close()

    def rota(self, route):
        caminho = urlsplit(route.request.url).path
        if caminho == "/api/users/sign_in":
            self.envios += 1
            if self.rede_falha:
                route.abort("failed")
            else:
                route.fulfill(status=self.status, content_type="text/html", body=self.destino)
        elif caminho == "/recaptcha/api2/anchor":
            route.fulfill(content_type="text/html", body="<button>Verificação manual de teste</button><script>window.cliques=0;document.onclick=()=>window.cliques++;</script>")
        else:
            self.navegacoes += 1
            route.fulfill(content_type="text/html; charset=utf-8", body="<main>" + self.inicial + "</main>" + SCRIPT_LOGIN)

    def test_sessao_valida_nao_pede_credenciais_nem_envia_login(self):
        self.inicial = AUTENTICADA
        with patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Não deve pedir credenciais")):
            self.assertEqual(garantir_sessao(self.page), "autenticada")
        self.assertTrue(sessao_esta_autenticada(self.page))
        self.assertEqual(self.envios, 0)
        self.assertEqual(len(self.context.pages), 1)

    def test_lista_existente_nao_repete_login(self):
        self.inicial = EMPRESAS
        with patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Não deve pedir credenciais")):
            self.assertEqual(garantir_sessao(self.page), "empresas")
        self.assertEqual(len(aguardar_empresas(self.page, timeout=1)), 2)
        self.assertEqual(self.envios, 0)

    def test_sessao_expirada_realiza_um_login_sem_expor_credenciais(self):
        saida = io.StringIO()
        with patch("robo_cilia.obter_credenciais", return_value=("12345678901", "senha-ficticia")) as credenciais, contextlib.redirect_stdout(saida):
            self.assertEqual(garantir_sessao(self.page, timeout_acesso=2), "empresas")
        credenciais.assert_called_once()
        self.assertEqual(self.envios, 1)
        self.assertEqual(self.navegacoes, 1)
        self.assertEqual(self.page.url, PORTAL)
        self.assertEqual(self.page.evaluate("window.valoresEnviados"), ["12345678901", "senha-ficticia"])
        self.assertNotIn("12345678901", saida.getvalue())
        self.assertNotIn("senha-ficticia", saida.getvalue())

    def test_url_sozinha_nao_comprova_sessao(self):
        self.inicial = "<h1>Carregando</h1>"
        self.page.goto(PORTAL)
        self.assertFalse(sessao_esta_autenticada(self.page))
        with patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Não deve tentar login às cegas")), self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, timeout=0.2)
        self.assertEqual(self.envios, 0)

    def test_erros_http_nao_repetem_login(self):
        for status in (401, 429, 503):
            with self.subTest(status=status):
                self.page._login_attempts = 0  # Cenários independentes de execução.
                self.status, self.destino = status, FORMULARIO
                antes = self.envios
                with patch("robo_cilia.obter_credenciais", return_value=("12345678901", "teste")), self.assertRaisesRegex(FalhaFluxo, f"HTTP {status}"):
                    garantir_sessao(self.page, timeout_acesso=2)
                self.assertEqual(self.envios - antes, 1)

    def test_falha_rede_nao_repete_login(self):
        self.rede_falha = True
        with patch("robo_cilia.obter_credenciais", return_value=("12345678901", "teste")), self.assertRaisesRegex(FalhaFluxo, "Falha de rede"):
            garantir_sessao(self.page, timeout_acesso=2)
        self.assertEqual(self.envios, 1)

    def test_erro_do_formulario_nao_expoe_mensagem_sensivel(self):
        self.destino = FORMULARIO.replace('<div class="messages"></div>', '<div class="messages">Erro para 12345678901</div>')
        with patch("robo_cilia.obter_credenciais", return_value=("12345678901", "teste")), self.assertRaises(FalhaFluxo) as erro:
            garantir_sessao(self.page, timeout_acesso=2)
        self.assertNotIn("12345678901", str(erro.exception))
        self.assertEqual(self.envios, 1)

    def test_ausencia_empresas_timeout_preserva_pagina(self):
        self.page.goto(PORTAL)
        self.page.evaluate("localStorage.setItem('teste','preservado')")
        inicio = time.monotonic()
        with patch("builtins.input", side_effect=AssertionError("Não bloquear no terminal")), self.assertRaises(FalhaFluxo):
            aguardar_empresas(self.page, timeout=0.25)
        self.assertLess(time.monotonic() - inicio, 2)
        self.assertFalse(self.page.is_closed())
        self.assertEqual(self.page.evaluate("localStorage.getItem('teste')"), "preservado")
        self.assertEqual(self.envios, 0)

    def test_captcha_manual_continua_quando_aplicacao_libera(self):
        self.inicial = CAPTCHA
        self.page.goto(PORTAL)
        # Simula a aplicação pronta após intervenção externa. Não resolve o desafio.
        self.page.evaluate("html => setTimeout(() => document.querySelector('main').insertAdjacentHTML('beforeend',html),250)", EMPRESAS)
        saida = io.StringIO()
        with patch("robo_cilia.clicar", side_effect=AssertionError("Não clicar no CAPTCHA")), patch("builtins.input", side_effect=AssertionError("Não pedir Enter")), contextlib.redirect_stdout(saida):
            self.assertEqual(aguardar_acesso(self.page, timeout=2), "empresas")
        self.assertIn("Aguardando intervenção manual", saida.getvalue())
        self.assertEqual(self.envios, 0)
        frame = next(f for f in self.page.frames if "/recaptcha/" in f.url)
        self.assertEqual(frame.evaluate("window.cliques"), 0)

    def test_desaparecimento_captcha_nao_comprova_sucesso(self):
        self.inicial = CAPTCHA
        self.page.goto(PORTAL)
        self.page.evaluate("setTimeout(() => document.querySelector('iframe').remove(),100)")
        with self.assertRaises(FalhaFluxo):
            aguardar_acesso(self.page, timeout=0.3)
        self.assertEqual(self.envios, 0)

    def test_badge_invisivel_nao_e_tratado_como_desafio(self):
        self.inicial = FORMULARIO + '<div class="grecaptcha-badge"><iframe src="/recaptcha/api2/anchor?size=invisible"></iframe></div>'
        self.page.goto(PORTAL)
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida), self.assertRaises(FalhaFluxo):
            aguardar_acesso(self.page, timeout=0.2)
        self.assertNotIn("[CAPTCHA]", saida.getvalue())

    def test_empresas_disponiveis_tem_prioridade_sobre_captcha(self):
        self.inicial = CAPTCHA + EMPRESAS
        self.page.goto(PORTAL)
        with patch("robo_cilia.tratar_captcha", side_effect=AssertionError("Página já liberada")):
            self.assertEqual(aguardar_acesso(self.page, timeout=1), "empresas")

    def test_clique_nativo_espera_botao_habilitado(self):
        self.inicial = '<button id="alvo" disabled>Entrar</button>'
        self.page.goto(PORTAL)
        self.page.evaluate("window.cliques=0;const b=document.querySelector('#alvo');b.onclick=()=>window.cliques++;setTimeout(()=>b.disabled=false,100)")
        clicar(self.page, self.page.locator("#alvo"))
        self.assertEqual(self.page.evaluate("window.cliques"), 1)

    def test_credenciais_invalidas_sao_classificadas_sem_expor_texto(self):
        self.inicial = FORMULARIO.replace('<div class="messages"></div>', '<div class="messages">CPF ou senha inválidos: 12345678901</div>')
        self.page.goto(PORTAL)
        self.assertEqual(detectar_estado(self.page), "credenciais_invalidas")
        with self.assertRaises(FalhaFluxo) as erro:
            aguardar_acesso(self.page, timeout=1)
        self.assertEqual(erro.exception.codigo, "credenciais_invalidas")
        self.assertNotIn("12345678901", str(erro.exception))

    def test_metricas_login_necessario(self):
        metricas = MetricasExecucao()
        with metricas.observar(self.page), patch("robo_cilia.obter_credenciais", return_value=("12345678901", "teste")):
            self.assertEqual(garantir_sessao(self.page, timeout_acesso=2, metricas=metricas), "empresas")
        self.assertFalse(metricas.sessao_reaproveitada)
        self.assertTrue(metricas.login_necessario)
        self.assertFalse(metricas.captcha_apareceu)
        self.assertEqual(metricas.navegacoes, 1)
        self.assertEqual(metricas.tentativas_login, 1)
        self.assertEqual(metricas.requisicoes_autenticacao, 1)

    def test_metricas_sessao_existente_sem_login(self):
        self.inicial = AUTENTICADA
        metricas = MetricasExecucao()
        with metricas.observar(self.page), patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Não solicitar credenciais")):
            garantir_sessao(self.page, metricas=metricas)
        self.assertTrue(metricas.sessao_reaproveitada)
        self.assertFalse(metricas.login_necessario)
        self.assertEqual(metricas.tentativas_login, 0)
        self.assertEqual(metricas.requisicoes_autenticacao, 0)
        self.assertEqual(metricas.navegacoes, 1)

    def simular_liberacao_externa(self):
        # Simula somente a próxima tela da aplicação, não a resolução do CAPTCHA.
        self.page.add_init_script("""new MutationObserver(() => {
            if (document.querySelector('iframe[src*="recaptcha"]') && !window.agendado) {
                window.agendado=true;
                setTimeout(() => document.querySelector('main').innerHTML=""" + json.dumps(EMPRESAS) + """, 300);
            }
        }).observe(document, {childList:true, subtree:true});""")

    def test_captcha_apos_envio_nao_provoca_novo_login(self):
        self.status, self.destino = 406, CAPTCHA
        self.simular_liberacao_externa()
        metricas = MetricasExecucao()
        with metricas.observar(self.page), patch("robo_cilia.obter_credenciais", return_value=("12345678901", "teste")), patch("builtins.input", side_effect=AssertionError("Não pedir Enter")):
            self.assertEqual(garantir_sessao(self.page, timeout_acesso=2, metricas=metricas), "empresas")
        self.assertTrue(metricas.captcha_apareceu)
        self.assertEqual(metricas.tentativas_login, 1)
        self.assertEqual(metricas.requisicoes_autenticacao, 1)
        self.assertEqual(metricas.navegacoes, 1)  # Não conta o iframe do desafio.
        self.assertEqual(len(self.context.pages), 1)

    def test_captcha_inicial_nao_dispara_preenchimento(self):
        self.inicial = CAPTCHA
        from robo_cilia import tratar_captcha

        def liberar_apos_deteccao(page, **kwargs):
            page.evaluate("html => setTimeout(() => document.querySelector('main').innerHTML=html, 300)", EMPRESAS)
            return tratar_captcha(page, **kwargs)

        metricas = MetricasExecucao()
        with patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Aguardar o desafio inicial")), patch("robo_cilia.tratar_captcha", side_effect=liberar_apos_deteccao):
            self.assertEqual(garantir_sessao(self.page, timeout_acesso=2, metricas=metricas), "empresas")
        self.assertEqual(self.envios, 0)
        self.assertTrue(metricas.captcha_apareceu)
        self.assertIsNone(metricas.login_necessario)

    def test_rolagem_e_selecao_por_id_apos_reordenar(self):
        self.inicial = EMPRESAS
        self.page.goto(PORTAL)
        empresas = ler_empresas(self.page)
        self.assertEqual([e.nome for e in empresas], ["Empresa A", "Empresa B"])
        self.page.evaluate("""html => {
            document.querySelector('#account_results').prepend(document.querySelector('#account_results li:last-child'));
            document.querySelector('[data-id=b]').onclick=()=>{window.escolhida='b';document.querySelector('main').innerHTML=html;};
        }""", AUTENTICADA)
        selecionar_empresa(self.page, empresas[1])
        self.assertEqual(self.page.evaluate("window.escolhida"), "b")
        self.assertEqual(len(self.context.pages), 1)

    def test_empresa_removida_nao_seleciona_outra(self):
        self.inicial = EMPRESAS
        self.page.goto(PORTAL)
        empresas = ler_empresas(self.page)
        self.page.locator('[data-id="b"]').evaluate("e=>e.remove()")
        with patch("robo_cilia.clicar", side_effect=AssertionError("Não selecionar outra empresa")), self.assertRaises(RuntimeError):
            selecionar_empresa(self.page, empresas[1])

    def test_opcoes_invalidas_e_escolha(self):
        empresas = [Empresa('a','Empresa A','111'), Empresa('b','Empresa B','222')]
        with patch.dict(os.environ, {'CILIA_EMPRESA_ID':'invalido'}), patch('builtins.input', side_effect=['texto','-1','3','2']):
            self.assertEqual(escolher_empresa(empresas), empresas[1])
        with patch('builtins.input', return_value='0'):
            self.assertIsNone(escolher_empresa(empresas))

    def test_espera_nao_reenvia_login_com_formulario_presente(self):
        self.destino = FORMULARIO
        with patch('robo_cilia.obter_credenciais', return_value=('12345678901', 'teste')):
            with self.assertRaises(FalhaFluxo):
                garantir_sessao(self.page, timeout_acesso=0.3)
        self.assertEqual(self.envios, 1)
        self.assertEqual(detectar_estado(self.page), 'login')

    def test_preenchimento_direto_e_clique_no_campo(self):
        from interacoes import preencher
        self.page.goto(PORTAL)
        self.page._interacoes_visiveis = True
        campo = self.page.locator('#user_password')
        campo.fill('anterior')
        original = campo.press_sequentially
        with patch('robo_cilia.pausar') as pausa, patch.object(campo, 'press_sequentially') as digitar:
            preencher(self.page, campo, 'aB3!', clicar)
        pausa.assert_called_once_with(self.page)
        self.assertEqual(campo.input_value(), 'aB3!')
        digitar.assert_not_called()

    def test_clique_variavel_permanece_dentro_do_botao(self):
        from interacoes import posicao_interna, pausar
        self.page.goto(PORTAL)
        botao = self.page.locator('#btn_login_user')
        tamanho = botao.evaluate('e => ({largura:e.clientWidth, altura:e.clientHeight})')
        pontos = [posicao_interna(botao) for _ in range(5)]
        self.assertGreater(len({(p['x'],p['y']) for p in pontos}), 1)
        for ponto in pontos:
            self.assertTrue(0 < ponto['x'] < tamanho['largura'])
            self.assertTrue(0 < ponto['y'] < tamanho['altura'])
        with patch.object(self.page, 'wait_for_timeout') as espera:
            pausar(self.page)
        intervalo = espera.call_args.args[0]
        self.assertEqual(intervalo, 1000)

    def test_main_conclui_sem_perguntas_e_fecha_contexto(self):
        self.inicial = EMPRESAS.replace('222', '00000000000002')
        self.page.add_init_script("""document.addEventListener('click', e => {
            if(e.target.closest('.select_account_id')) {
                window.empresaEscolhida = e.target.closest('.select_account_id').dataset.id;
                history.replaceState({}, '', '/base#/orders?page=1&per_page=10');
                document.querySelector('main').innerHTML='<h1>Pedidos</h1>';
            }
        });""")
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta)/'execucoes.jsonl'
            nota = DadosNotaFiscal(numero='1', placa='ABC1D23', cnpj_empresa='00000000000002')
            # O main fecha o navegador; a fixture compartilha esse browser com os demais testes.
            with patch.object(self.browser, 'close') as fechar_browser, patch('sys.argv', ['robo_cilia.py', '--chrome']), patch('robo_cilia.preparar_conexao', side_effect=AssertionError('No remote connection')), patch('interacoes.pausar'), patch('robo_cilia.consultar_nota_terminal', return_value=nota), patch('robo_cilia.executar_fluxo_completo', return_value=('sucesso', self.page)) as fluxo, patch('robo_cilia.manter_tela_aberta', side_effect=lambda pagina: self.assertEqual(pagina.evaluate('window.empresaEscolhida'), 'b')) as manter, patch('robo_cilia.sync_playwright'), patch('robo_cilia.iniciar_navegador', return_value=(self.context, self.page)), patch('metricas.ARQUIVO_METRICAS', arquivo), patch('builtins.input', side_effect=AssertionError('Sem perguntas')), patch('getpass.getpass', side_effect=AssertionError('Sem senha')), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(), 0)
                fluxo.assert_called_once_with(self.context, self.page, dados_nota=nota, metricas=ANY)
                manter.assert_called_once_with(self.page)
                fechar_browser.assert_called_once_with()
            self.assertTrue(self.page.is_closed())
            dados = json.loads(arquivo.read_text(encoding='utf-8'))
            self.assertEqual(dados['tentativas_login'], 0)
            self.assertEqual(dados['requisicoes_autenticacao'], 0)
            self.assertTrue(dados['sessao_reaproveitada'])

    def test_falha_rede_nao_repete_navegacao(self):
        from playwright.sync_api import Error
        metricas = MetricasExecucao()
        with patch.object(self.page, 'goto', side_effect=Error('net::ERR_CONNECTION_RESET')) as navegar, patch('robo_cilia.time.sleep') as backoff, self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, metricas=metricas)
        navegar.assert_called_once_with(PORTAL, wait_until="domcontentloaded")
        backoff.assert_not_called()

    def test_timeout_nao_autoriza_nova_navegacao(self):
        from playwright.sync_api import TimeoutError
        metricas = MetricasExecucao()
        with patch.object(self.page, 'goto', side_effect=TimeoutError('teste')) as navegar, patch('robo_cilia.time.sleep') as backoff, self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, metricas=metricas)
        navegar.assert_called_once_with(PORTAL, wait_until="domcontentloaded")
        backoff.assert_not_called()

    def test_429_nao_faz_retry(self):
        self.context.unroute('**/*')
        chamadas = []
        self.context.route('**/*', lambda r: (chamadas.append(1), r.fulfill(status=429, body='Rate limited')))
        metricas = MetricasExecucao()
        with patch('robo_cilia.time.sleep') as backoff, self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, metricas=metricas)
        self.assertEqual(len(chamadas), 1)
        backoff.assert_not_called()

    def test_get_503_nao_repete_mesmo_com_resposta_seguinte_disponivel(self):
        chamadas = []
        def rota(route):
            chamadas.append(1)
            route.fulfill(status=503 if len(chamadas)==1 else 200, content_type='text/html',
                          body='<p>Unavailable</p>' if len(chamadas)==1 else FORMULARIO)
        self.context.unroute('**/*')
        self.context.route('**/*', rota)
        metricas = MetricasExecucao()
        with patch('robo_cilia.time.sleep') as backoff, self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, metricas=metricas)
        backoff.assert_not_called()
        self.assertEqual(len(chamadas), 1)
        self.assertEqual(metricas.tentativas_login, 0)

    def test_get_503_persistente_encerra_sem_repetir(self):
        self.context.unroute('**/*')
        chamadas = []
        self.context.route('**/*', lambda r: (chamadas.append(1), r.fulfill(status=503, body='Unavailable')))
        metricas = MetricasExecucao()
        with patch('robo_cilia.time.sleep') as backoff, self.assertRaises(FalhaFluxo):
            garantir_sessao(self.page, metricas=metricas)
        self.assertEqual(len(chamadas), 1)
        backoff.assert_not_called()

    def test_captcha_bloqueante_nao_causa_navegacao_contexto_ou_login(self):
        self.inicial = CAPTCHA
        self.page.goto(PORTAL)
        metricas = MetricasExecucao(etapa='ANTES_LOGIN')
        with metricas.observar(self.page), patch.object(self.page, 'reload', side_effect=AssertionError('Sem reload')), patch.object(self.page, 'goto', side_effect=AssertionError('Sem goto')), patch.object(self.context, 'new_page', side_effect=AssertionError('Mesma pagina')), patch.object(self.browser, 'new_context', side_effect=AssertionError('Mesmo contexto')):
            with self.assertRaises(FalhaFluxo):
                aguardar_acesso(self.page, timeout=0.3, metricas=metricas)
        self.assertTrue(metricas.captcha_apareceu)
        self.assertEqual(metricas.etapa, 'ANTES_LOGIN')
        self.assertEqual(metricas.reload_count, 0)
        self.assertEqual(metricas.tentativas_login, 0)
        self.assertEqual(metricas.cliques, 0)

    def test_classifica_presenca_visibilidade_e_bloqueio_captcha(self):
        self.inicial = FORMULARIO + '<div class="grecaptcha-badge"><iframe src="/recaptcha/api2/anchor?size=invisible"></iframe></div>'
        self.page.goto(PORTAL)
        self.assertEqual(detectar_estado(self.page), 'login')
        self.page.set_content(CAPTCHA)
        self.assertEqual(detectar_estado(self.page), 'captcha')
        self.page.set_content(CAPTCHA + EMPRESAS)
        self.assertEqual(detectar_estado(self.page), 'empresas')


class PerfilTest(unittest.TestCase):
    def test_anonimo_nao_reaproveita_dados(self):
        with sync_playwright() as p:
            for _ in range(2):
                context, page = iniciar_navegador(p, headless=True, anonimo=True)
                browser = context.browser
                try:
                    context.route('https://sistema.cilia.com.br/**', lambda r: r.fulfill(body='<main>Teste local</main>'))
                    page.goto(PORTAL)
                    self.assertEqual(context.cookies(), [])
                    self.assertIsNone(page.evaluate("localStorage.getItem('teste')"))
                    context.add_cookies([{'name':'teste','value':'valor','url':PORTAL}])
                    page.evaluate("localStorage.setItem('teste','valor')")
                    page.goto('chrome://version')
                    argumentos = page.locator('#command_line').inner_text()
                    self.assertIn('--incognito', argumentos)
                    self.assertNotIn('--no-sandbox', argumentos)
                finally:
                    context.close()
                    browser.close()

    def test_perfil_persistente_reaproveita_dados_e_sessao(self):
        self.assertEqual(PROFILE_DIR, Path(__file__).resolve().parent / "chrome_profile")
        with tempfile.TemporaryDirectory() as pasta, sync_playwright() as p:
            perfil = Path(pasta) / "chrome_profile"
            for execucao in (1, 2):
                with patch.object(p.chromium, "launch_persistent_context", wraps=p.chromium.launch_persistent_context) as iniciar:
                    context, page = iniciar_navegador(p, profile_dir=perfil, headless=True, anonimo=False)
                self.assertEqual(iniciar.call_args.kwargs["channel"], "chrome")
                self.assertNotIn("args", iniciar.call_args.kwargs)
                self.assertTrue(iniciar.call_args.kwargs["no_viewport"])
                try:
                    def rota(route):
                        autenticada = "teste=valor" in route.request.headers.get("cookie", "")
                        route.fulfill(content_type="text/html", body=AUTENTICADA if autenticada else FORMULARIO)
                    context.route("**/*", rota)
                    page.goto(PORTAL)
                    self.assertEqual(len(context.pages), 1)
                    if execucao == 1:
                        self.assertEqual(context.cookies(), [])
                        context.add_cookies([{"name":"teste", "value":"valor", "url":PORTAL, "expires":time.time()+3600}])
                        page.evaluate("localStorage.setItem('teste','valor')")
                        page.evaluate("() => new Promise(resolve => { const req=indexedDB.open('teste',1); req.onsuccess=()=>{req.result.close();resolve();}; })")
                    else:
                        metricas = MetricasExecucao()
                        with patch("robo_cilia.obter_credenciais", side_effect=AssertionError("Não repetir login")):
                            self.assertEqual(garantir_sessao(page, metricas=metricas), "autenticada")
                        self.assertTrue(metricas.sessao_reaproveitada)
                        self.assertEqual(metricas.tentativas_login, 0)
                        self.assertEqual(page.evaluate("localStorage.getItem('teste')"), "valor")
                        self.assertTrue(any(db["name"] == "teste" for db in page.evaluate("indexedDB.databases()")))
                finally:
                    context.close()

    def test_credenciais_por_variaveis_de_ambiente(self):
        with patch.dict(os.environ, {"CILIA_LOGIN":"12345678901", "CILIA_SENHA":"senha-ficticia"}), patch("builtins.input", side_effect=AssertionError("Não pedir CPF")), patch("getpass.getpass", side_effect=AssertionError("Não pedir senha")):
            self.assertEqual(obter_credenciais(), ("12345678901", "senha-ficticia"))


class MetricasTest(unittest.TestCase):
    def test_ctrl_c_na_espera_encerra_depois_da_chamada_playwright(self):
        import signal
        from robo_cilia import manter_tela_aberta

        chamadas = []

        class Aba:
            def is_closed(self):
                return False

            def wait_for_timeout(self, timeout):
                signal.raise_signal(signal.SIGINT)
                chamadas.append(timeout)

        sinal_anterior = signal.getsignal(signal.SIGINT)
        with self.assertRaises(KeyboardInterrupt):
            manter_tela_aberta(Aba())
        self.assertEqual(chamadas, [200])
        self.assertIs(signal.getsignal(signal.SIGINT), sinal_anterior)

    def test_resumo_mostra_duracao_status_e_etapas(self):
        metricas = MetricasExecucao(_inicio=100)
        metricas.status_percorridos.extend(['NF Anexada', 'Em transporte', 'Em transporte'])
        metricas.etapas_concluidas.extend(['Pesquisa da placa', 'Checagem da NF no Conference'])
        with patch('metricas.time.monotonic', return_value=425):
            metricas.finalizar('entrega_enviada')
        self.assertEqual(metricas.resumo(),
                         'Robô demorou 5:25 min para terminar o processo.\n'
                         'Status percorridos: NF Anexada, Em transporte.\n'
                         'Etapas concluídas: Pesquisa da placa → Checagem da NF no Conference.')
        self.assertTrue(metricas.resumo('855951').startswith('NF 855951 — processo concluído.'))
        self.assertTrue(metricas.resumo('855951', interrompida=True).startswith('NF 855951 — interrompida.'))

    def test_migracao_csv_preserva_registro_anterior(self):
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta)/'automation_metrics.csv'
            destino.write_text('execucao,resultado\nanterior,sucesso\n', encoding='utf-8')
            metricas = MetricasExecucao(modo_navegador='anonimo')
            metricas.finalizar('sucesso')
            metricas.salvar(Path(pasta)/'execucoes.jsonl')
            with destino.open(encoding='utf-8', newline='') as stream:
                linhas = list(csv.DictReader(stream))
            self.assertEqual(len(linhas), 2)
            self.assertEqual(linhas[0]['execucao'], 'anterior')
            self.assertEqual(linhas[1]['modo_navegador'], 'anonimo')

    def test_codigo_produtivo_nao_recarrega_pagina(self):
        for nome in ('robo_cilia.py', 'metricas.py', 'analisar_metricas.py'):
            arvore = ast.parse(Path(nome).read_text(encoding='utf-8'))
            for no in ast.walk(arvore):
                if isinstance(no, ast.Call):
                    funcao = no.func
                    alvo = funcao.id if isinstance(funcao, ast.Name) else getattr(funcao, 'attr', '')
                    self.assertNotEqual(alvo, 'reload')

    def test_configuracao_ausente_valida_entrada_manual(self):
        with patch('credenciais_cilia.obter', return_value=None), patch.dict(os.environ, {'CILIA_LOGIN':'', 'CILIA_SENHA':''}), patch('builtins.input', return_value=''), patch('getpass.getpass', return_value='senha-ficticia'):
            with self.assertRaises(FalhaFluxo):
                obter_credenciais()

    def test_csv_eventos_sem_segredos_e_resumo(self):
        with tempfile.TemporaryDirectory() as pasta:
            metricas = MetricasExecucao()
            metricas.sessao_reaproveitada = False
            metricas.login_necessario = True
            metricas.captcha_apareceu = True
            metricas.etapas_captcha = ['LOGIN']
            metricas.evento('CAPTCHA_REQUIRED', etapa='LOGIN', url='https://sistema.cilia.com.br/users/sign_in?senha=segredo#token')
            metricas.finalizar('sucesso')
            metricas.salvar(Path(pasta)/'execucoes.jsonl')
            for arquivo in Path(pasta).iterdir():
                self.assertNotIn('segredo', arquivo.read_text(encoding='utf-8'))
                self.assertNotIn('#token', arquivo.read_text(encoding='utf-8'))
            with (Path(pasta)/'automation_metrics.csv').open(encoding='utf-8', newline='') as stream:
                resumo = resumir(csv.DictReader(stream))
            self.assertEqual(resumo['Execuções'], 1)
            self.assertEqual(resumo['CAPTCHA no login'], 1)
            self.assertEqual(resumo['Erros'], 0)

    def test_jsonl_acrescenta_registros_sem_dados_extras(self):
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / "execucoes.jsonl"
            metricas = MetricasExecucao()
            metricas.senha = "segredo-nao-registravel"
            metricas.token = "token-nao-registravel"
            metricas.finalizar("sucesso")
            metricas.salvar(destino)
            metricas.salvar(destino)
            texto = destino.read_text(encoding="utf-8")
            linhas = [json.loads(linha) for linha in texto.splitlines()]
            self.assertEqual(len(linhas), 2)
            self.assertNotIn("segredo-nao-registravel", texto)
            self.assertNotIn("token-nao-registravel", texto)
            self.assertEqual(set(linhas[0]), {"anonimo", "modo_navegador", "cookies_cilia_presentes", "perfil_preexistente", "requisicoes", "execucao", "goto_count", "reload_count", "cliques", "confirmacoes", "duracao_ate_login", "etapas_captcha", "versao_fluxo", "horario", "sessao_reaproveitada", "login_necessario", "captcha_apareceu", "navegacoes", "tentativas_login", "requisicoes_autenticacao", "duracao_segundos", "status_percorridos", "etapas_concluidas", "resultado"})
            self.assertIsNone(linhas[0]["login_necessario"])
            self.assertGreaterEqual(linhas[0]["duracao_segundos"], 0)

    def test_resultado_nao_aceita_texto_livre(self):
        metricas = MetricasExecucao()
        metricas.finalizar("mensagem sensível do servidor")
        self.assertEqual(metricas.resultado, "erro_interno")

    def test_falha_de_inicializacao_tambem_gera_metrica(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "execucoes.jsonl"
            with patch('robo_cilia.consultar_nota_terminal', return_value=DadosNotaFiscal(numero='1', placa='ABC1D23')), patch('sys.argv', ['robo_cilia.py', '--persistente']), patch("robo_cilia.sync_playwright"), patch("robo_cilia.iniciar_navegador", side_effect=Error("texto-sensivel")), patch("metricas.ARQUIVO_METRICAS", arquivo), contextlib.redirect_stdout(io.StringIO()) as saida:
                self.assertEqual(main(), 1)
            dados = json.loads(arquivo.read_text(encoding="utf-8"))
            self.assertEqual(dados["resultado"], "erro_browser")
            self.assertEqual(dados["tentativas_login"], 0)
            self.assertNotIn("texto-sensivel", saida.getvalue())


if __name__ == "__main__":
    unittest.main()
