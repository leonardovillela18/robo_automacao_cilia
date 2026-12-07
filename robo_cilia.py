"""Conferência semiautomática em leitura, com NF e placa informadas no terminal."""
import os
import getpass
import json
import re
import signal
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError, sync_playwright
from chrome_pessoal import conectar_chrome_pessoal, preparar_conexao
from fluxo_pecas import FalhaEtapa, acessar_conference, pesquisar_placa
from frete_conference import processar_frete
from interacoes import pausar
from progresso import acompanhar_etapa
from metricas import MetricasExecucao
from cilia_consulta import NotaComStatusImpeditivo, SeletoresCilia, etapa_do_fluxo, normalizar_placa
from conferencia_cilia import (
    APTA, FALHA, conferir_pedido, validar_finalizacao_bloqueada,
)
from conference_api import ConferenceAPI, ErroConference, ErroConfiguracao
from documentos_conference import limpar_documentos_ao_encerrar, obter_documentos
from entrada_semiautomatica import solicitar_nota, validar_correspondencia
from selecao_pecas_cilia import selecionar_conferidas
from notas_conference import (
    MapeamentoFretes, NotasAmbiguas, documento_canonico, localizar_nota,
    filtros_manuais_do_ambiente, modo_selecao, numero_canonico, selecionar_candidata,
    normalizar_nome,
    empresa_manual_do_ambiente,
)

PORTAL = "https://sistema.cilia.com.br/users/sign_in"
PROFILE_DIR = Path(__file__).resolve().parent / "chrome_profile"
CAMOUFOX_PROFILE_DIR = Path(__file__).resolve().parent / "camoufox_profile"
TIMEOUT_MS = 30000
TIMEOUT_CAPTCHA = 120
CONTAS = "#account_results a.select_account_id"


class FalhaFluxo(RuntimeError):
    """Mensagem operacional sem conteúdo sensível da página ou da requisição."""

    def __init__(self, mensagem, codigo="erro_fluxo"):
        super().__init__(mensagem)
        self.codigo = codigo


def iniciar_navegador(p, *, profile_dir=None, headless=False, anonimo=False):
    if anonimo:
        print("[BROWSER] Iniciando Chrome anônimo, sem reutilizar chrome_profile", flush=True)
        browser = p.chromium.launch(
            channel="chrome", headless=headless, chromium_sandbox=True,
            args=["--incognito"],
        )
        try:
            context = browser.new_context(no_viewport=True)
            context.set_default_timeout(TIMEOUT_MS)
            context.set_default_navigation_timeout(TIMEOUT_MS)
            return context, context.new_page()
        except Error:
            browser.close()
            raise
    perfil = Path(profile_dir) if profile_dir is not None else PROFILE_DIR
    perfil.mkdir(parents=True, exist_ok=True)
    print("[BROWSER] Iniciando perfil persistente", flush=True)
    print(f"[BROWSER] Perfil: {perfil.resolve()}", flush=True)
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(perfil.resolve()), channel="chrome",
        headless=headless, no_viewport=True, chromium_sandbox=True,
    )
    try:
        context.set_default_timeout(TIMEOUT_MS)
        context.set_default_navigation_timeout(TIMEOUT_MS)
        page = context.pages[0] if context.pages else context.new_page()
    except Error:
        context.close()
        raise
    return context, page


def selecionar_modo(argv):
    if "--pessoal" in argv and "--camoufox" in argv:
        raise ValueError("--pessoal e --camoufox não podem ser usados juntos.")
    if "--anonimo" in argv and ("--pessoal" in argv or "--camoufox" in argv):
        raise ValueError("--anonimo só pode ser usado com o navegador padrão.")
    if ('--chrome' in argv or '--persistente' in argv) and ('--pessoal' in argv or '--camoufox' in argv):
        raise ValueError('Os modos Chrome, pessoal e Camoufox não podem ser usados juntos.')
    if "--camoufox" in argv:
        return "camoufox"
    if "--pessoal" in argv:
        return "chrome_pessoal"
    if any(flag in argv for flag in ('--chrome', '--persistente', '--anonimo')):
        return 'padrao'
    return 'camoufox'


def iniciar_camoufox(pilha, *, profile_dir=None):
    from camoufox import DefaultAddons
    from camoufox.sync_api import Camoufox

    perfil = Path(profile_dir) if profile_dir is not None else CAMOUFOX_PROFILE_DIR
    perfil.mkdir(parents=True, exist_ok=True)
    inicio = time.monotonic()
    print("[BROWSER] Iniciando Camoufox", flush=True)
    context = pilha.enter_context(Camoufox(
        headless=False, persistent_context=True, user_data_dir=str(perfil.resolve()),
        locale="pt-BR", exclude_addons=list(DefaultAddons),
    ))
    context.set_default_timeout(TIMEOUT_MS)
    context.set_default_navigation_timeout(TIMEOUT_MS)
    print(f"[BROWSER] Camoufox pronto em {time.monotonic() - inicio:.1f}s", flush=True)
    return context, context.pages[0] if context.pages else context.new_page()


# Inspeção somente de leitura. Não lê cookies nem tokens do CAPTCHA.
# O link/formulário de saída pode estar em um menu recolhido da aplicação.
ESTADO_PAGINA_JS = """() => {
    const visivel = e => !!e && e.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
    if (location.origin !== 'https://sistema.cilia.com.br') return 'desconhecido';
    if ([...document.querySelectorAll('#account_results a.select_account_id')].some(visivel))
        return 'empresas';
    const formulario = document.querySelector('#loginform');
    const sair = [...document.querySelectorAll('a[href], form[action]')].some(e => {
        const url = new URL(e.getAttribute('href') || e.getAttribute('action'), location.href);
        return url.origin === location.origin && url.pathname === '/users/sign_out';
    });
    if (sair && !visivel(formulario) && location.pathname !== '/users/ask') return 'autenticada';
    const mensagem = document.querySelector('#login .messages');
    if (visivel(mensagem) && mensagem.textContent.trim()) {
        const texto = mensagem.textContent.normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').toLowerCase();
        if (/(cpf|senha|credencia|usuario)/.test(texto) && /(invalid|incorret)/.test(texto))
            return 'credenciais_invalidas';
        return 'erro';
    }
    const desafio = [...document.querySelectorAll('iframe[src*="recaptcha"]')].some(e => {
        const src = new URL(e.getAttribute('src'), location.href);
        return visivel(e) && !e.closest('.grecaptcha-badge') &&
            src.searchParams.get('size') !== 'invisible' && /\\/(anchor|bframe)$/.test(src.pathname);
    });
    if (desafio) return 'captcha';
    if (location.pathname === '/users/ask') return 'confirmar_sessao';
    if (location.pathname === '/base' && location.hash.startsWith('#/orders') &&
        !visivel(document.querySelector('#user_password')) && document.readyState !== 'loading')
        return 'autenticada';
    if (visivel(document.querySelector('#user_cpf')) &&
        visivel(document.querySelector('#user_password')) &&
        visivel(document.querySelector('#btn_login_user'))) return 'login';
    return 'desconhecido';
}"""


def detectar_estado(page, falhas=None):
    if falhas and falhas.get("estado"):
        return falhas["estado"]
    return page.evaluate(ESTADO_PAGINA_JS)


def sessao_esta_autenticada(page):
    return detectar_estado(page) == "autenticada"


def classificar_http(status):
    if status == 401:
        return "credenciais_invalidas"
    if status == 403:
        return "acesso_negado"
    if status == 429:
        return "limite_requisicoes"
    if status >= 500:
        return "erro_servidor"
    return "erro_login"


@contextmanager
def monitorar_login(page):
    falhas = {}

    def requisicao_login(request):
        url = urlsplit(request.url)
        return request.method == "POST" and url.netloc == "sistema.cilia.com.br" and url.path in (
            "/api/users/sign_in", "/users/sign_in",
        )

    def resposta(response):
        # O Cilia usa 406 para solicitar verificação adicional; não reenviamos.
        if requisicao_login(response.request) and response.status >= 400 and response.status != 406:
            falhas["estado"] = classificar_http(response.status)
            falhas["erro"] = f"[LOGIN] Portal retornou HTTP {response.status}. Nenhuma nova tentativa automática."

    def falhou(request):
        if requisicao_login(request):
            falhas["estado"] = "erro_rede"
            falhas["erro"] = "[LOGIN] Falha de rede ao enviar o formulário. Nenhuma nova tentativa automática."

    page.on("response", resposta)
    page.on("requestfailed", falhou)
    try:
        yield falhas
    finally:
        page.remove_listener("response", resposta)
        page.remove_listener("requestfailed", falhou)


def esperar_estado(page, aceitos, *, timeout=30, falhas=None):
    """Espera limitada; consulta estado sem cliques, requisições ou reloads."""
    limite = time.monotonic() + timeout
    aceitos = set(aceitos) | {"erro", "credenciais_invalidas"}
    predicado = "aceitos => { const estado = (" + ESTADO_PAGINA_JS + ")(); return aceitos.includes(estado) ? estado : false; }"
    while time.monotonic() < limite:
        if falhas and falhas.get("erro"):
            raise FalhaFluxo(falhas["erro"], falhas.get("estado", "erro_fluxo"))
        restante = max(1, int((limite - time.monotonic()) * 1000))
        try:
            # Fatias de até 1s permitem observar erros de rede sem esperar o prazo total.
            resultado = page.wait_for_function(predicado, arg=list(aceitos), timeout=min(1000, restante), polling=250)
        except TimeoutError:
            continue
        estado = resultado.json_value()
        resultado.dispose()
        if falhas and falhas.get("erro"):
            raise FalhaFluxo(falhas["erro"], falhas.get("estado", "erro_fluxo"))
        if estado == "credenciais_invalidas":
            raise FalhaFluxo("[LOGIN] O portal informou credenciais inválidas. Nenhuma nova tentativa automática.", "credenciais_invalidas")
        if estado == "erro":
            raise FalhaFluxo("[LOGIN] O portal exibiu uma mensagem de erro. Confira o navegador; o formulário não será reenviado.", "erro_login")
        return estado
    if falhas and falhas.get("erro"):
        raise FalhaFluxo(falhas["erro"], falhas.get("estado", "erro_fluxo"))
    raise FalhaFluxo("[NAVIGATION] Tempo esgotado aguardando o estado esperado. A página não será recarregada nem o login repetido.", "timeout")


def obter_credenciais():
    from credenciais_cilia import obter

    armazenadas = obter()
    if armazenadas is not None:
        login, senha = armazenadas
        print("[LOGIN] Usando credenciais locais protegidas", flush=True)
    else:
        login = os.getenv("CILIA_LOGIN") or input("CPF: ")
        senha = os.getenv("CILIA_SENHA") or getpass.getpass("Senha (não aparece ao digitar): ")
    login = re.sub(r"\D", "", login)
    if len(login) != 11:
        raise FalhaFluxo("Informe um CPF com 11 dígitos.")
    if not senha:
        raise FalhaFluxo("A senha não pode ficar vazia.")
    return login, senha


def garantir_sessao(page, *, timeout=30, timeout_acesso=TIMEOUT_CAPTCHA, metricas=None, credenciais_cache=None):
    print("[NAVIGATION] Abrindo sistema", flush=True)
    with monitorar_login(page) as falhas:
        if getattr(page, "_chrome_pessoal", False):
            estado = esperar_estado(page, {"autenticada", "empresas", "login", "captcha", "erro", "confirmar_sessao"}, timeout=timeout, falhas=falhas)
        else:
            try:
                resposta = page.goto(PORTAL, wait_until="domcontentloaded")
            except TimeoutError as erro:
                raise FalhaFluxo("[NAVIGATION] Tempo esgotado ao abrir o sistema. Sem nova tentativa automática.", "timeout") from erro
            except Error as erro:
                raise FalhaFluxo("[NAVIGATION] Falha de rede ao abrir o sistema. Sem nova tentativa automática.", "erro_rede") from erro
            if resposta is not None and resposta.status >= 400:
                raise FalhaFluxo(f"[NAVIGATION] Portal retornou HTTP {resposta.status}. Nenhuma repetição automática.", classificar_http(resposta.status))
            estado = esperar_estado(page, {"autenticada", "empresas", "login", "captcha", "erro", "confirmar_sessao"}, timeout=timeout, falhas=falhas)
        print("[SESSION] Verificando autenticação", flush=True)
        if estado == "confirmar_sessao":
            return confirmar_sessao(page, metricas=metricas)
        verificacao_inicial = estado == "captcha"
        if verificacao_inicial:
            # Nenhum preenchimento é iniciado enquanto um desafio bloqueia a página.
            estado = tratar_captcha(page, timeout=timeout_acesso, falhas=falhas, metricas=metricas, permitir_login=True)
        if estado == "confirmar_sessao":
            return confirmar_sessao(page, metricas=metricas)
        if estado == "autenticada":
            if metricas is not None:
                metricas.sessao_reaproveitada = None if verificacao_inicial else True
                metricas.login_necessario = None if verificacao_inicial else False
            print("[SESSION] Sessão existente encontrada; login automático não necessário", flush=True)
            return estado
        if estado == "empresas":
            if metricas is not None:
                metricas.sessao_reaproveitada = None if verificacao_inicial else True
                metricas.login_necessario = None if verificacao_inicial else False
            print("[SESSION] Seleção de empresa disponível; login não necessário", flush=True)
            return estado
        if estado != "login":
            raise FalhaFluxo("[SESSION] Estado não reconhecido; nenhuma ação de login será executada.")
        if metricas is not None:
            metricas.sessao_reaproveitada = False
            metricas.login_necessario = True
        print("[SESSION] Autenticação necessária", flush=True)
        login, senha = obter_credenciais()
        if credenciais_cache is not None:
            credenciais_cache["senha"] = senha
        fazer_login(page, login, senha, metricas=metricas)
        print("[LOGIN] Aguardando resposta", flush=True)
        estado = aguardar_acesso(page, timeout=timeout_acesso, falhas=falhas, metricas=metricas)
        if estado == "confirmar_sessao":
            estado = confirmar_sessao(page, senha=senha, metricas=metricas)
        del login, senha
        print("[LOGIN] Autenticação concluída" if estado == "autenticada" else "[LOGIN] Credenciais aceitas; seleção de empresa disponível", flush=True)
        return estado


@dataclass(frozen=True)
class Empresa:
    identificador: str
    nome: str
    documento: str


def clicar(page, elemento):
    pausar(page)
    elemento.wait_for(state="visible")
    elemento.scroll_into_view_if_needed()
    elemento.click()


def fazer_login(page, login, senha, *, metricas=None):
    print("[LOGIN] Preenchendo formulário", flush=True)
    cpf = page.locator("#user_cpf")
    cpf.wait_for(state="visible")
    cpf.fill(login)
    campo_senha = page.locator("#user_password")
    campo_senha.fill(senha)
    print("[LOGIN] Enviando formulário", flush=True)
    if metricas is not None:
        metricas.tentativas_login += 1
    clicar(page, page.locator("#btn_login_user"))
    print("[LOGIN] Formulário enviado", flush=True)


def tratar_captcha(page, *, timeout=TIMEOUT_CAPTCHA, falhas=None, metricas=None, permitir_login=False):
    if metricas is not None:
        metricas.captcha_apareceu = True
    print("[CAPTCHA] Verificação adicional solicitada pelo portal", flush=True)
    print("[CAPTCHA] Aguardando intervenção manual no navegador", flush=True)
    print("Resolva a verificação e, se o portal exigir, clique em Entrar. O robô continuará automaticamente.", flush=True)
    aceitos = {"autenticada", "empresas", "erro", "confirmar_sessao"}
    if permitir_login:
        aceitos.add("login")
    estado = esperar_estado(page, aceitos, timeout=timeout, falhas=falhas)
    print("[CAPTCHA] Página liberada; continuando", flush=True)
    return estado


def aguardar_acesso(page, *, timeout=TIMEOUT_CAPTCHA, falhas=None, metricas=None):
    limite = time.monotonic() + timeout
    estado = esperar_estado(page, {"autenticada", "empresas", "captcha", "erro", "confirmar_sessao"}, timeout=timeout, falhas=falhas)
    if estado == "captcha":
        return tratar_captcha(page, timeout=max(0, limite - time.monotonic()), falhas=falhas, metricas=metricas)
    return estado


def ler_empresas(page):
    # textContent inclui também as empresas fora da área visível da rolagem.
    dados = page.locator(CONTAS).evaluate_all("""els => els.map(e => ({
        identificador: e.getAttribute('data-id'),
        nome: e.querySelector('b')?.textContent.trim(),
        documento: e.querySelector('small')?.textContent.trim() || ''
    }))""")
    empresas = []
    ids = set()
    for dado in dados:
        if not dado["identificador"] or not dado["nome"]:
            raise FalhaFluxo("A estrutura da lista de empresas mudou. Nenhuma empresa foi selecionada.")
        if dado["identificador"] in ids:
            raise FalhaFluxo("A lista contém identificadores repetidos. Nenhuma empresa foi selecionada.")
        ids.add(dado["identificador"])
        empresas.append(Empresa(**dado))
    return empresas


def aguardar_empresas(page, *, timeout=TIMEOUT_CAPTCHA, estado=None, metricas=None):
    print("[EMPRESA] Aguardando lista", flush=True)
    if estado is None:
        estado = aguardar_acesso(page, timeout=timeout, metricas=metricas)
    if estado == "autenticada":
        print("[SESSION] Portal já aberto em uma conta. Confira a empresa no navegador.", flush=True)
        return []
    if estado != "empresas":
        raise FalhaFluxo("[EMPRESA] Lista não confirmada; nenhuma empresa será selecionada.")
    return ler_empresas(page)


def escolher_empresa(empresas):
    print(f"\nEMPRESAS DISPONÍVEIS ({len(empresas)})\n")
    for numero, empresa in enumerate(empresas, 1):
        print(f"{numero:>3} - {empresa.nome} | {empresa.documento}")
    print("  0 - Sair")
    while True:
        escolha = input("\nDigite o número da empresa: ").strip()
        if escolha == "0":
            return None
        if escolha.isascii() and escolha.isdecimal() and 1 <= int(escolha) <= len(empresas):
            return empresas[int(escolha) - 1]
        print(f"Opção inválida. Digite um número entre 0 e {len(empresas)}.")


def confirmar_sessao(page, *, senha=None, metricas=None):
    """Confirma uma única vez o aviso de sessão em outro local."""
    senha = senha or os.getenv("CILIA_SENHA") or getpass.getpass("Confirme a senha do Cilia (não aparece ao digitar): ")
    if not senha:
        raise FalhaFluxo("A senha de confirmação não pode ficar vazia.")
    print("[SESSION] Confirmando acesso solicitado pelo portal", flush=True)
    campo = page.locator("xpath=/html/body/div[2]/div/form/main/div/div[4]/input")
    botao = page.locator("xpath=/html/body/div[2]/div/form/main/div/div[5]/input")
    campo.fill(senha)
    del senha
    with monitorar_login(page) as falhas:
        clicar(page, botao)
        # A rota de confirmação não é sucesso. Não reenviar se permanecer nela.
        estado = esperar_estado(page, {"autenticada", "empresas", "captcha", "login"}, timeout=TIMEOUT_CAPTCHA, falhas=falhas)
        if estado == "captcha":
            estado = tratar_captcha(page, metricas=metricas, falhas=falhas)
        if estado not in {"autenticada", "empresas"}:
            raise FalhaFluxo("[SESSION] A confirmação não liberou o acesso. Nenhum reenvio automático.")
        return estado


def selecionar_empresa(page, empresa, *, metricas=None, senha=None):
    # Reencontra pelo ID, nunca pela posição, para evitar trocar de empresa.
    alvo = page.locator(CONTAS)
    encontrados = [alvo.nth(i) for i in range(alvo.count())
                   if alvo.nth(i).get_attribute("data-id") == empresa.identificador]
    if len(encontrados) != 1:
        raise FalhaFluxo("A lista de empresas mudou. Reinicie para escolher novamente.")
    print(f"[EMPRESA] Selecionando empresa: {empresa.nome}", flush=True)
    with monitorar_login(page) as falhas:
        clicar(page, encontrados[0])
        estado = esperar_estado(page, {"autenticada", "captcha", "login", "erro", "confirmar_sessao"}, falhas=falhas)
        if estado == "captcha":
            estado = tratar_captcha(page, falhas=falhas, metricas=metricas)
        if estado == "confirmar_sessao":
            estado = confirmar_sessao(page, senha=senha, metricas=metricas)
        if estado != "autenticada":
            raise FalhaFluxo("[SESSION] O portal não confirmou o acesso à empresa. Nenhuma seleção será repetida automaticamente.")
    print(f"[EMPRESA] Empresa selecionada: {empresa.nome}. Confira a conta no Chrome.", flush=True)


def validar_precondicoes_somente_api():
    """Verifica contrato corrigido e escopo explícito, sem executar rede."""
    ausentes = [nome for nome in ('CONFERENCE_API_TOKEN', 'CONFERENCE_NBS_TOKEN')
                if not os.getenv(nome, '').strip()]
    if ausentes:
        raise ErroConfiguracao('Validação real bloqueada: variáveis ausentes: ' + ', '.join(ausentes) + '.')
    modo_selecao()
    filtros = filtros_manuais_do_ambiente()
    esperados = {'situacao': '1', 'checadas': '0', 'baixadas': '1', 'segmento': 'S',
                 'seguradora': '0', 'data_inicial_minuta': '', 'data_final_minuta': ''}
    if any(filtros.get(k) != v for k, v in esperados.items()) or set(filtros) != set(esperados) | {'data_inicial', 'data_final'}:
        raise ErroConfiguracao('Filtros diferentes do escopo manual autorizado: entregues, segmento S, seguradora 0, checadas 0, baixadas 1 e minuta vazia. Revise CONFERENCE_FILTROS_MANUAIS.')
    from datetime import datetime
    try:
        inicio, fim = [datetime.strptime(filtros[k], '%d/%m/%Y').date() for k in ('data_inicial', 'data_final')]
        if inicio > fim:
            raise ValueError()
        if any(d.strftime('%d/%m/%Y') != filtros[k] for d, k in ((inicio, 'data_inicial'), (fim, 'data_final'))):
            raise ValueError()
    except (ValueError, TypeError):
        raise ErroConfiguracao('Período autorizado inválido; use DD/MM/AAAA, com início até o fim.') from None
    MapeamentoFretes.do_ambiente()


def consultar_nota_terminal():
    modo_selecao()
    if '--via-fretes' not in sys.argv[1:]:
        from nbs_direto import consultar_terminal
        from entrega_cilia import habilitada as entrega_habilitada
        if entrega_habilitada() and '--verificar-nota' in sys.argv[1:]:
            return consultar_terminal(input, pedir_codigo_conference=True)
        return consultar_terminal(input)
    entrada = solicitar_nota(input)
    try:
        return _consultar_nota_manual(entrada)
    except (ErroConference, FalhaEtapa, FalhaFluxo) as erro:
        if not hasattr(erro, 'nota_parcial'):
            erro.nota_parcial = entrada
        if not hasattr(erro, 'etapa'):
            erro.etapa = 'consulta Conference / validação do contrato e escopo'
        raise


def _consultar_nota_manual(entrada):
    numero = entrada.numero
    # O fluxo Cilia também respeita as pendências de escopo/contrato da API.
    validar_precondicoes_somente_api()
    mapeamento = MapeamentoFretes.do_ambiente()
    api = ConferenceAPI()
    print('[API] Consultando Conference e documentos antes de abrir o navegador.', flush=True)
    filtros = filtros_manuais_do_ambiente()
    print('[API] Localizando NF e placa nas empresas retornadas pelo cadastro; '
          f"período {filtros.get('data_inicial', 'não definido')} a {filtros.get('data_final', 'não definido')}. "
          'Empresa e seguradora serão identificadas pelo resultado.', flush=True)
    try:
        nota = localizar_nota(api, numero, mapeamento, filtros=filtros,
                             placa=entrada.origens.get('placa_informada'))
    except NotasAmbiguas as erro:
        nota = selecionar_candidata(erro.candidatas, entrada=input)
        if nota is None:
            return None
        nota.origens['numero_informado'] = numero
        nota.origens['desambiguacao'] = 'registro confirmado pelo usuário no terminal'
        nota.origens['escopo_consulta'] = {'filtros': filtros,
                                          'empresa_nome': None,
                                          'limite': 'retorno completo sem paginação, conforme confirmação do usuário'}
    nota.origens.update(entrada.origens)
    nota.origens['numero_api'] = nota.numero
    nota.origens['placa_api'] = nota.placa
    etapa = 'validação NF/veículo'
    try:
        validar_correspondencia(nota)
        # Preserva a representação manual, inclusive zeros à esquerda.
        nota.numero = numero
        etapa = 'obtenção dos documentos no Conference'
        nota = obter_documentos(api, nota, caminho_comprovante=os.getenv('CONFERENCE_CAMINHO_COMPROVANTE', ''))
    except (ErroConference, FalhaEtapa, FalhaFluxo) as erro:
        erro.nota_parcial = nota
        erro.etapa = etapa
        raise
    print('[API] Nota fiscal localizada', flush=True)
    if nota.codigo_empresa_conference and nota.empresa_conference:
        print('[API] Empresa identificada', flush=True)
    print(f'[CONFERENCE] NF {nota.numero}: {nota.status_consulta}', flush=True)
    for pendencia in nota.pendencias:
        print(f'[PENDENCIA] {pendencia}', flush=True)
    return nota


def _mapeamentos_empresas():
    try:
        mapa = json.loads(os.getenv('CILIA_MAPEAMENTO_EMPRESAS', '{}'))
        if not isinstance(mapa, dict):
            raise ValueError()
        for codigo, item in mapa.items():
            if (not isinstance(codigo, str) or not isinstance(item, dict)
                    or set(item) != {'id_cilia', 'origem'}
                    or any(not isinstance(item[k], str) or not item[k].strip() for k in item)):
                raise ValueError()
        return mapa
    except (ValueError, TypeError):
        raise FalhaFluxo('CILIA_MAPEAMENTO_EMPRESAS exige código Conference, id_cilia e origem comprovada.') from None


def identificar_empresa_nota(empresas, nota, *, mapeamentos=None, permitir_nome=True):
    cnpj = documento_canonico(nota.cnpj_empresa)
    if nota.cnpj_empresa and len(cnpj) != 14:
        raise FalhaFluxo('CNPJ da empresa da NF inválido; seleção bloqueada.')
    mapeamentos = _mapeamentos_empresas() if mapeamentos is None else mapeamentos
    correspondentes = [e for e in empresas if cnpj and documento_canonico(e.documento) == cnpj]
    criterio = 'cnpj'
    if not correspondentes:
        mapeada = mapeamentos.get(nota.codigo_empresa_conference)
        if mapeada:
            correspondentes = [e for e in empresas if e.identificador == mapeada['id_cilia']]
            criterio = 'mapeamento_comprovado'
        elif permitir_nome and nota.empresa_conference:
            correspondentes = [e for e in empresas if normalizar_nome(e.nome) == normalizar_nome(nota.empresa_conference)]
            criterio = 'nome_completo_normalizado'
    if len(correspondentes) != 1:
        if correspondentes:
            print('[CILIA] Empresas candidatas: ' + '; '.join(f'{e.nome} (id={e.identificador})' for e in correspondentes), flush=True)
        raise FalhaFluxo('Empresa da NF não corresponde a uma única empresa do Cilia. Nenhuma seleção realizada.')
    empresa = correspondentes[0]
    if cnpj and empresa.documento and documento_canonico(empresa.documento) != cnpj:
        raise FalhaFluxo('Nome ou mapeamento empresarial contradiz o CNPJ da NF; seleção bloqueada.')
    nota.origens['empresa_cilia'] = {'criterio': criterio, 'id_cilia': empresa.identificador}
    return empresa


def ler_empresa_atual(page, seletores):
    valores = {}
    for campo, seletor in (('documento', seletores.conta_atual_cnpj), ('nome', seletores.conta_atual_nome),
                           ('identificador', seletores.conta_atual_id)):
        if not seletor:
            continue
        elementos = page.locator(seletor)
        visiveis = [elementos.nth(i) for i in range(elementos.count()) if elementos.nth(i).is_visible()]
        if len(visiveis) != 1:
            raise FalhaFluxo('Identidade da conta atual não está visível de forma única; pesquisa bloqueada.')
        valores[campo] = visiveis[0].inner_text().strip()
    if not valores.get('documento') and not valores.get('identificador'):
        raise FalhaFluxo('Conta já aberta sem CNPJ ou ID verificável. Configure os seletores da conta atual '
                         'após confirmar o DOM, ou abra a seleção de empresas antes de executar.')
    return Empresa(valores.get('identificador', ''), valores.get('nome', ''), valores.get('documento', ''))


def preparar_empresa_nota(page, empresas, nota, *, metricas=None, senha=None):
    if empresas:
        empresa = identificar_empresa_nota(empresas, nota)
        selecionar_empresa(page, empresa, metricas=metricas, senha=senha)
    else:
        atual = ler_empresa_atual(page, SeletoresCilia.do_ambiente())
        try:
            empresa = identificar_empresa_nota([atual], nota, permitir_nome=False)
        except FalhaFluxo:
            raise FalhaFluxo('A empresa da sessão não corresponde à NF ou não pôde ser confirmada. '
                             'Não existe troca de conta validada neste projeto; abra a seleção de empresas '
                             'pelo portal e execute novamente. Nenhum pedido será pesquisado.') from None
    print('[CILIA] Empresa selecionada', flush=True)
    return empresa


def verificar_nota(nota):
    try:
        ConferenceAPI().verificar_nota(nota.origens['codigo_interno_conference'])
    except ErroConference as erro:
        falha = FalhaEtapa(f'Checagem no Conference sem confirmação. {erro}')
        falha.etapa = 'checagem da nota no Conference'
        raise falha from None
    print('[CONFERENCE] Checagem da nota confirmada pela API.', flush=True)


def executar_fluxo_completo(context, page, *, dados_nota, metricas=None):
    """Abre o pedido, confere os itens e executa a entrega quando habilitada."""
    from entrega_cilia import habilitada as entrega_habilitada, executar as executar_entrega
    permitir_entrega=entrega_habilitada() and bool(dados_nota.origens.get('nbs_direto'))
    checar_conference = permitir_entrega and '--verificar-nota' in sys.argv[1:]
    if checar_conference and not dados_nota.origens.get('codigo_interno_conference'):
        raise FalhaEtapa('Código interno da NF no Conference ausente na entrada inicial.')
    validar_finalizacao_bloqueada(permitir_entrega=permitir_entrega)
    validar_correspondencia(dados_nota)
    if not dados_nota.placa:
        raise FalhaFluxo('A API não disponibilizou a placa da NF; pesquisa no Cilia interrompida.')
    page._dados_nota_cilia = dados_nota
    page._interacoes_visiveis = True
    opcoes_pesquisa = {}
    if permitir_entrega and dados_nota.origens.get('nbs_documento_validado'):
        from entrega_cilia import iniciar_entrega
        from selecao_valores_pdf import comparar_e_selecionar_valores

        def preparar_pedido(aba):
            grupo = vars(aba).get('_pecas_do_status')
            relatorio = comparar_e_selecionar_valores(
                aba, dados_nota, permitir_entrega=True, iniciar_entrega=True,
                exigir_nf_completa=grupo is not None, chaves_alvo=grupo)
            with etapa_do_fluxo('iniciar entrega das peças em NF Anexada'):
                iniciou = iniciar_entrega(aba, relatorio)
            if iniciou and metricas is not None:
                metricas.etapas_concluidas.append('Início da entrega no Cilia')
            return iniciou

        def aceitar_pedido(aba):
            relatorio = comparar_e_selecionar_valores(
                aba, dados_nota, permitir_entrega=True, exigir_nf_completa=True,
                chaves_alvo=vars(aba).get('_pecas_do_status'))
            if vars(aba).get('_pecas_do_status') and relatorio.pendencias:
                raise FalhaEtapa(relatorio.pendencias[0], etapa='conferir e marcar peças em Em transporte')
            return relatorio.nf_completa is not False

        opcoes_pesquisa['aceitar_pedido'] = aceitar_pedido
        opcoes_pesquisa['preparar_pedido'] = preparar_pedido
    try:
        pesquisar_placa(page, clicar, metricas=metricas, placa=dados_nota.placa, dados_nota=dados_nota,
                        **opcoes_pesquisa)
    except (FalhaEtapa, Error) as erro:
        erro.etapa = getattr(erro, 'etapa', None) or 'pesquisar placa e localizar o processo'
        raise
    page = vars(page).get('_aba_processo_cilia', page)
    registro = getattr(page, '_processo_cilia_confirmado', None)
    if isinstance(registro, dict):
        dados_nota.origens['processo_cilia_confirmado'] = dict(registro)
    resultado_status = vars(page).get('_resultado_status_pecas')
    if resultado_status:
        return resultado_status, page
    if dados_nota.origens.get('nbs_direto'):
        from selecao_valores_pdf import comparar_e_selecionar_valores
        if opcoes_pesquisa:
            relatorio = page._relatorio_conferencia
        elif permitir_entrega:
            relatorio = comparar_e_selecionar_valores(page, dados_nota, permitir_entrega=True)
        else:
            relatorio = comparar_e_selecionar_valores(page, dados_nota)
        if metricas is not None and relatorio.leitura_completa and not relatorio.pendencias:
            metricas.etapas_concluidas.append('Conferência das peças')
        if permitir_entrega:
            try:
                resultado = executar_entrega(page, dados_nota, relatorio)
            except (FalhaEtapa, Error) as erro:
                erro.etapa = getattr(erro, 'etapa', None) or 'preparar e confirmar entrega no Cilia'
                raise
            if resultado == 'entrega_enviada' and dados_nota.origens.get('pecas_pendentes_cilia'):
                resultado = 'entrega_parcial'
            return resultado, page
        return 'conferencia_pendencias', page
    try:
        relatorio = conferir_pedido(page, dados_nota, imprimir=False)
    except (FalhaEtapa, Error) as erro:
        erro.etapa = 'leitura e conferência das peças'
        raise
    page._relatorio_conferencia = relatorio
    selecionar_conferidas(page, dados_nota, relatorio)
    codigo = ('conferencia_apta' if relatorio.status == APTA
              else 'falha_conferencia' if relatorio.status == FALHA else 'conferencia_pendencias')
    return codigo, page


def manter_tela_aberta(page, *, concluido=True):
    """Mantém a tela final disponível até o usuário fechar a aba ou interromper."""
    if page is None or page.is_closed():
        return
    mensagem = 'Tabela preservada' if concluido else 'Automação interrompida; sessão preservada para conferência'
    print(f'[FLOW] {mensagem}. Feche a aba para encerrar o robô.', flush=True)
    interrompida = False

    def solicitar_interrupcao(*_):
        nonlocal interrompida
        interrompida = True

    sinal_anterior = signal.signal(signal.SIGINT, solicitar_interrupcao)
    try:
        while not interrompida and not page.is_closed():
            try:
                page.wait_for_timeout(200)
            except Error:
                if not page.is_closed():
                    raise
    finally:
        signal.signal(signal.SIGINT, sinal_anterior)
    if interrompida:
        raise KeyboardInterrupt


def informar_erro(erro, etapa, *, mensagem=None):
    etapa = getattr(erro, 'etapa', None) or etapa
    if mensagem is None:
        if isinstance(erro, (ErroConference, FalhaEtapa, FalhaFluxo)):
            mensagem = str(erro)
        elif isinstance(erro, TimeoutError):
            mensagem = 'O Cilia não respondeu ou o elemento esperado não ficou disponível dentro do prazo.'
        elif type(erro).__name__ == 'TargetClosedError':
            mensagem = 'A aba ou o navegador fechou durante a operação.'
        elif isinstance(erro, Error) and (rede := re.search(r'\b(?:ERR_[A-Z_]+|NS_ERROR_[A-Z_]+)\b', str(erro))):
            mensagem = f'O navegador não conseguiu acessar a página ({rede.group()}).'
        else:
            mensagem = f'Falha durante a operação ({type(erro).__name__}).'
    print(f'[ERRO] Etapa: {etapa} | Motivo: {mensagem}', flush=True)


@limpar_documentos_ao_encerrar()
def main():
    if '--diagnostico-api' in sys.argv[1:]:
        from diagnostico_conference import executar_terminal
        return executar_terminal(sys.argv[1:])
    try:
        modo = selecionar_modo(sys.argv[1:])
    except ValueError as erro:
        print(f"[BROWSER] {erro}", flush=True)
        return 2
    anonimo = "--anonimo" in sys.argv[1:]
    metricas = MetricasExecucao(modo_navegador=modo, anonimo=anonimo)
    credenciais_cache = {}
    codigo_saida = 0
    checar_apos_fechamento = False
    context, page, pagina_final = None, None, None
    nota = None
    etapa = 'consultar a NF e obter documentos'
    try:
        try:
            from entrega_cilia import habilitada as entrega_habilitada
            validar_finalizacao_bloqueada(permitir_entrega=entrega_habilitada())
            if '--somente-api' in sys.argv[1:] and '--via-fretes' in sys.argv[1:]:
                validar_precondicoes_somente_api()
            nota = consultar_nota_terminal()
        except (ErroConference, FalhaEtapa, FalhaFluxo) as erro:
            metricas.finalizar(erro.codigo)
            nota = getattr(erro, 'nota_parcial', nota)
            informar_erro(erro, etapa)
            return 1
        if nota is None:
            metricas.finalizar('cancelado')
            return 0
        if nota.caminho_xml and nota.caminho_pdf:
            metricas.etapas_concluidas.append('Obtenção do XML e do PDF')
        if '--somente-api' in sys.argv[1:]:
            metricas.finalizar('sucesso')
            return 0
        if not nota.placa:
            metricas.finalizar('nf_sem_placa')
            informar_erro(None, 'validar placa da NF', mensagem='A placa da nota não está disponível.')
            return 1
        try:
            validar_correspondencia(nota)
            normalizar_placa(nota.placa)
        except FalhaEtapa as erro:
            metricas.finalizar('erro_fluxo')
            informar_erro(erro, 'validar identificação da NF e da placa')
            return 1
        etapa = 'abrir navegador para acessar o Cilia'
        endereco_pessoal = preparar_conexao() if modo == "chrome_pessoal" else None
        with ExitStack() as pilha:
            try:
                if modo == "camoufox":
                    with acompanhar_etapa('abertura do Camoufox visível'):
                        context, page = iniciar_camoufox(pilha)
                else:
                    p = pilha.enter_context(sync_playwright())
                    if modo == "chrome_pessoal":
                        context, page = conectar_chrome_pessoal(p, endereco=endereco_pessoal)
                    else:
                        context, page = iniciar_navegador(p, anonimo=anonimo)
                with metricas.observar(page):
                    etapa = 'acessar o Cilia e autenticar a sessão'
                    estado = garantir_sessao(page, metricas=metricas, credenciais_cache=credenciais_cache)
                    metricas.etapas_concluidas.append('Acesso ao Cilia')
                    print('[CILIA] Login confirmado', flush=True)
                    etapa = 'carregar lista de empresas no Cilia'
                    empresas = aguardar_empresas(page, estado=estado, metricas=metricas)
                    resultado = "sucesso"
                    etapa = 'selecionar a empresa da NF no Cilia'
                    preparar_empresa_nota(page, empresas, nota, metricas=metricas,
                                          senha=credenciais_cache.get('senha'))
                    metricas.etapas_concluidas.append('Seleção da empresa')
                    if resultado == "sucesso":
                        etapa = 'conferir peças e executar entrega'
                        resultado, pagina_final = executar_fluxo_completo(
                            context, page, dados_nota=nota, metricas=metricas,
                        )
                if resultado in {'entrega_enviada', 'entrega_parcial', 'entrega_ja_realizada'}:
                    etapa_entrega = 'Conferência das peças entregues na oficina'
                    if resultado != 'entrega_ja_realizada':
                        etapa_entrega = ('Anexo do comprovante e finalização no Cilia' if nota.caminho_comprovante
                                         else 'Finalização da entrega no Cilia sem comprovante')
                    metricas.etapas_concluidas.append(etapa_entrega)
                    if modo == 'chrome_pessoal':
                        for aba in dict.fromkeys((pagina_final, page)):
                            if not aba.is_closed():
                                aba.close()
                    checar_apos_fechamento = resultado != 'entrega_parcial' and '--verificar-nota' in sys.argv[1:]
                elif resultado == 'entrega_preparada':
                    metricas.etapas_concluidas.append(
                        'Preenchimento da entrega e anexo do comprovante' if nota.caminho_comprovante
                        else 'Preenchimento da entrega sem comprovante')
                if not checar_apos_fechamento:
                    metricas.finalizar(resultado)
                if resultado in {'pecas_pendentes', 'entrega_parcial'}:
                    codigo_saida = 2
                if resultado in {'sucesso', 'conferencia_apta', 'conferencia_pendencias', 'falha_conferencia', 'entrega_preparada'}:
                    codigo_saida = 1 if resultado == 'falha_conferencia' else 2 if resultado == 'conferencia_pendencias' else 0
                    manter_tela_aberta(pagina_final)
            except NotaComStatusImpeditivo as erro:
                codigo_saida = 1
                metricas.finalizar(erro.codigo)
                informar_erro(erro, etapa)
            except (Error, RuntimeError, OSError, FalhaEtapa) as erro:
                codigo_saida = 1
                if isinstance(erro, (FalhaFluxo, FalhaEtapa)):
                    resultado, mensagem = erro.codigo, None
                elif context is None:
                    resultado = "erro_browser"
                    mensagem = "Não foi possível abrir o perfil do navegador."
                else:
                    resultado = "timeout" if isinstance(erro, TimeoutError) else "erro_browser"
                    mensagem = None
                metricas.finalizar(resultado)
                informar_erro(erro, etapa, mensagem=mensagem)
                if page is not None and not page.is_closed():
                    manter_tela_aberta(page, concluido=False)
            finally:
                credenciais_cache.clear()
                if context is not None and modo == "padrao":
                    try:
                        browser = context.browser
                        context.close()
                        if browser is not None:
                            browser.close()
                    except Error:
                        codigo_saida = 1
                        metricas.finalizar("erro_fechamento")
                        informar_erro(None, 'fechar navegador', mensagem='O contexto do navegador não pôde ser fechado.')
        if checar_apos_fechamento and codigo_saida == 0:
            try:
                verificar_nota(nota)
            except FalhaEtapa as erro:
                codigo_saida = 1
                metricas.finalizar(erro.codigo)
                informar_erro(erro, 'checar a NF no Conference')
            else:
                metricas.etapas_concluidas.append('Checagem da NF no Conference')
                metricas.finalizar(resultado)
    except (KeyboardInterrupt, EOFError):
        codigo_saida = 130
        if not metricas.finalizada:
            metricas.finalizar("interrompido")
    except (Error, OSError, RuntimeError) as erro:
        codigo_saida = 1
        metricas.finalizar("erro_browser")
        informar_erro(erro, etapa)
    finally:
        try:
            metricas.salvar()
        except OSError:
            print("[METRICS] Não foi possível salvar o registro local. Confira as permissões de logs/.", flush=True)
        if nota is not None:
            for codigo, motivo in nota.origens.get('pecas_pendentes_cilia', {}).items():
                etapa_peca = ('localizar peças da NF no processo' if motivo.startswith(('Peça ausente', 'Peça ambígua'))
                              else 'conferir status das peças no Cilia')
                informar_erro(None, etapa_peca,
                              mensagem=f'Peça {codigo} pendente — {motivo}.')
        print(f'\n{metricas.resumo(nota.numero if nota is not None else None, interrompida=codigo_saida == 130)}',
              flush=True)
    return codigo_saida


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nRobô encerrado.")
