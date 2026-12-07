"""Consulta de pedidos no Cilia. Não contém ações de checklist ou baixa.

Os XPaths vêm do usuário. Seletores adicionais exigem confirmação no DOM;
convenções ARIA só são usadas quando explicitamente presentes na página.
"""
import json
import os
import re
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit
from dataclasses import dataclass, field, fields

from playwright.sync_api import Error as PlaywrightError, TimeoutError
from interacoes import preencher
from notas_conference import documento_canonico, normalizar_nome, numero_canonico

PESQUISAR = 'xpath=/html/body/div[4]/div/div[1]/div[1]/div[2]/button'
PLACA = 'xpath=/html/body/div[4]/div/div[1]/div/div/div/form/div[4]/div/div/div/input'
BUSCAR = 'xpath=/html/body/div[4]/div/div[1]/div/div/div/form/button[1]'
RESULTADO = 'xpath=/html/body/div[4]/div/div[2]/a/div/div/div/div[3]/div[3]/a/div/button'
TABELA_PECAS = 'xpath=/html/body/div[4]/div/div[4]/div/div/div/div[3]/form/div/div[1]/div[3]/div/div[1]/div/table'
CONTEINER_PECAS = 'xpath=/html/body/div[4]/div/div[4]/div/div/div'
CAMPOS_RESULTADO = {'placa', 'identificador_processo', 'identificador_pedido',
                    'identificador_sinistro', 'identificador_orcamento',
                    'seguradora', 'cpf_cnpj_cliente', 'cliente', 'data_pedido'}


class FalhaEtapa(RuntimeError):
    codigo = 'erro_fluxo'

    def __init__(self, mensagem, *, etapa=None):
        super().__init__(mensagem)
        if etapa:
            self.etapa = etapa


@contextmanager
def etapa_do_fluxo(etapa):
    try:
        yield
    except (PlaywrightError, RuntimeError, OSError) as erro:
        if not getattr(erro, 'etapa', None):
            erro.etapa = etapa
        raise


class NotaComStatusImpeditivo(FalhaEtapa):
    codigo = 'status_impeditivo'

    def __init__(self, numero, status):
        super().__init__(f'Não foi possível terminar a nota fiscal {numero}. Status encontrado: {status}.',
                         etapa='conferir status da peça')


STATUS_IMPEDITIVOS = {
    'Aguardando aprovação': r'(?:Aguardando|Ag\.?)\s+Aprovação',
    'Entregue na oficina': r'Entregue\s+(?:na|à|a)\s+oficina',
}


@dataclass
class SeletoresCilia:
    pesquisar: str = PESQUISAR
    placa: str = PLACA
    buscar: str = BUSCAR
    lista_resultados: str = 'xpath=/html/body/div[4]/div/div[2]'
    cartao: str = 'xpath=./a'
    abrir_resultado: str = 'xpath=./div/div/div/div[2]/div/div[1]/span[1]'
    abrir_resultado_nf_anexada: str = 'xpath=./div/div/div/div[3]/div[4]/a/div/button'
    popup: str = '[role="dialog"], [aria-modal="true"], .modal.show, .modal.in'
    tabela: str = 'table'
    tabela_pecas: str = TABELA_PECAS
    conteiner_pecas: str = CONTEINER_PECAS
    tabela_pecas_alternativa: str = TABELA_PECAS.replace('/div[4]', '/div[5]', 1)
    conteiner_pecas_alternativo: str = CONTEINER_PECAS.replace('/div[4]', '/div[5]', 1)
    resultados_prontos: str | None = None
    sem_resultados: str | None = None
    conta_atual_cnpj: str | None = None
    conta_atual_nome: str | None = None
    conta_atual_id: str | None = None
    campos_resultado: dict = field(default_factory=dict)
    timeout_resultados_ms: int = 30000
    timeout_popup_ms: int = 15000
    estabilidade_resultados_ms: int = 0
    timeout_controles_ms: int = 30000

    def __post_init__(self):
        opcionais = {'resultados_prontos', 'sem_resultados', 'conta_atual_cnpj',
                     'conta_atual_nome', 'conta_atual_id'}
        for f in fields(self):
            valor = getattr(self, f.name)
            if f.name.startswith(('timeout_', 'estabilidade_')):
                minimo = 1 if f.name.startswith('timeout_') else 0
                if type(valor) is not int or not minimo <= valor <= 300000:
                    raise FalhaEtapa('Timeout do Cilia deve ser inteiro entre 1 e 300000 ms.')
            elif f.name == 'campos_resultado':
                if (not isinstance(valor, dict) or set(valor) - CAMPOS_RESULTADO
                        or any(not isinstance(s, str) or not s.strip() for s in valor.values())):
                    raise FalhaEtapa('Mapeamento de campos dos cartões do Cilia inválido.')
            elif valor is None and f.name in opcionais:
                continue
            elif not isinstance(valor, str) or not valor.strip():
                raise FalhaEtapa('Seletor do Cilia ausente ou inválido.')

    @classmethod
    def do_ambiente(cls):
        try:
            configuracao = json.loads(os.getenv('CILIA_SELETORES', '{}'))
            if not isinstance(configuracao, dict):
                raise ValueError()
            configuracao.pop('espera_tabela_ms', None)  # A opção antiga só acrescentava uma pausa fixa.
            return cls(**configuracao)
        except (ValueError, TypeError):
            raise FalhaEtapa('CILIA_SELETORES deve conter um objeto JSON com opções conhecidas.') from None


def normalizar_placa(placa):
    if (not isinstance(placa, str) or not placa.isascii()
            or not re.fullmatch(r'[A-Z]{3}-?[0-9][A-Z0-9][0-9]{2}', placa.strip().upper(), re.ASCII)):
        raise FalhaEtapa('Placa ausente ou inválida; informe dados da API compatíveis com placa brasileira.')
    return placa.strip().upper().replace('-', '')


def _visiveis(locator):
    return [locator.nth(i) for i in range(locator.count()) if locator.nth(i).is_visible()]


def _unico(locator, descricao, timeout=5000):
    try:
        locator.first.wait_for(state='visible', timeout=timeout)
    except TimeoutError:
        raise FalhaEtapa(f'{descricao} não ficou visível; confira os seletores do Cilia.') from None
    visiveis = _visiveis(locator)
    if len(visiveis) != 1:
        raise FalhaEtapa(f'{descricao} não corresponde a um único elemento visível.')
    return visiveis[0]


def _abrir_pesquisa(page, seletores, clicar):
    """Aguarda a conta renderizar e usa o ícone confirmado pelo usuário."""
    limite = time.monotonic() + seletores.timeout_controles_ms / 1000
    ultimo_total = 0
    por_icone = False
    while time.monotonic() < limite:
        explicitos = _visiveis(page.locator(seletores.pesquisar))
        if len(explicitos) > 1:
            raise FalhaEtapa('Botão de pesquisa configurado não é único; nenhum clique realizado.')
        reconhecido = (explicitos and explicitos[0].evaluate('''e=>!!e.querySelector('i[data-name="search"]') ||
            ['pesquisar','buscar','abrir pesquisa','abrir busca'].includes(
                (e.getAttribute('aria-label')||e.getAttribute('title')||e.textContent||'').trim().toLowerCase())'''))
        if reconhecido and explicitos[0].is_enabled():
            botao = explicitos[0]
            break
        # HTML real informado: <i ... data-name="search" ...>. Sem coordenadas.
        candidatos = _visiveis(page.locator('button').filter(has=page.locator('i[data-name="search"]')))
        ultimo_total = len(candidatos)
        if len(candidatos) == 1 and candidatos[0].is_enabled():
            botao = candidatos[0]
            por_icone = True
            break
        page.wait_for_timeout(100)
    else:
        raise FalhaEtapa('Botão de pesquisa não ficou visível/único após aguardar a conta. '
                         f'Botões com ícone search visíveis: {ultimo_total}. Nenhum clique realizado.')
    fixo = botao.element_handle()

    def verificar():
        if fixo is None or not fixo.evaluate('e=>e.isConnected') or not fixo.is_visible() or not fixo.is_enabled():
            raise FalhaEtapa('Botão de pesquisa mudou antes do clique; nenhuma repetição automática.')
        if botao.count() != 1 or not botao.evaluate('(e,fixo)=>e===fixo', fixo):
            raise FalhaEtapa('Botão de pesquisa foi substituído; nenhum outro botão será usado.')
        if not fixo.evaluate('''e=>!!e.querySelector('i[data-name="search"]') ||
            ['pesquisar','buscar','abrir pesquisa','abrir busca'].includes(
                (e.getAttribute('aria-label')||e.getAttribute('title')||e.textContent||'').trim().toLowerCase())'''):
            raise FalhaEtapa('Botão deixou de indicar pesquisa; clique bloqueado.')
        if por_icone and not fixo.evaluate('e=>!!e.querySelector(\'i[data-name="search"]\')'):
            raise FalhaEtapa('Ícone do botão mudou; clique bloqueado.')
    print('[CILIA] Abrindo pesquisa pelo botão confirmado.', flush=True)
    clicar(page, _BotaoVerificado(botao, verificar))


def _candidatos_placa(page, seletores):
    caminhos=[seletores.placa]
    if seletores.placa==PLACA:
        caminhos.append(PLACA.replace('/div[4]','/div[5]',1))
    # Só usa rótulos explícitos da própria página, nunca posição/coordenadas.
    rotulo=re.compile(r'^placa(?: do ve[íi]culo)?$',re.I)
    locators=[page.locator(c) for c in caminhos]
    locators.extend((page.get_by_role('textbox',name=rotulo),page.get_by_placeholder(rotulo)))
    candidatos=[]
    for locator in locators:
        for campo in _visiveis(locator):
            if not campo.evaluate("e=>e.tagName==='INPUT' && ['text','search','tel'].includes(e.type)"):
                continue
            if not any(campo.evaluate('(e,a)=>e===a',c.element_handle()) for c in candidatos):
                candidatos.append(campo)
    return candidatos


def _aguardar_campo_placa(page,seletores):
    limite=time.monotonic()+seletores.timeout_controles_ms/1000
    while time.monotonic()<limite:
        candidatos=_candidatos_placa(page,seletores)
        if len(candidatos)>1:
            raise FalhaEtapa('Mais de um campo de placa visível; nenhum campo preenchido.')
        if candidatos and candidatos[0].is_enabled() and candidatos[0].is_editable():
            return candidatos[0]
        page.wait_for_timeout(100)
    localizados=page.locator(seletores.placa)
    raise FalhaEtapa('Campo de placa não ficou visível/editável após abrir a pesquisa. '
                     f'XPath configurado: {localizados.count()} elemento(s), '
                     f'{len(_visiveis(localizados))} visível(is). '
                     'Nenhum campo preenchido ou busca enviada. Envie o outerHTML do campo de placa e do botão Buscar.')


def _aguardar_buscar(page,seletores,campo):
    limite=time.monotonic()+seletores.timeout_controles_ms/1000
    while time.monotonic()<limite:
        explicitos=_visiveis(page.locator(seletores.buscar))
        if len(explicitos)>1:
            raise FalhaEtapa('Botão Buscar não corresponde a um único elemento visível.')
        if explicitos:
            return explicitos[0]  # A propriedade form é revalidada antes do clique.
        alternativas=[]
        if seletores.buscar==BUSCAR:
            alternativas=_visiveis(page.locator(BUSCAR.replace('/div[4]','/div[5]',1)))
        if not alternativas:
            formulario=campo.locator('xpath=ancestor::form[1]')
            if formulario.count()==1:
                alternativas=_visiveis(formulario.get_by_role('button',name='Buscar',exact=True))
                if not alternativas:
                    alternativas=_visiveis(formulario.locator('button').filter(
                        has=page.locator('i[data-name="search"]')))
        if len(alternativas)>1:
            raise FalhaEtapa('Mais de um botão Buscar no formulário; envio bloqueado.')
        if alternativas:
            return alternativas[0]
        page.wait_for_timeout(100)
    raise FalhaEtapa('Botão Buscar não ficou visível no formulário da placa; nenhuma busca enviada.')


def _conteineres_pecas(popup, seletores):
    encontrados=[]
    for seletor in (seletores.conteiner_pecas,seletores.conteiner_pecas_alternativo):
        for c in _visiveis(popup.page.locator(seletor)):
            if (popup.evaluate('(p,c)=>p.contains(c)||p===c',c.element_handle())
                    and not any(c.evaluate('(a,b)=>a===b',anterior.element_handle()) for anterior in encontrados)):
                encontrados.append(c)
    return encontrados


def _tabelas_pecas(popup, seletores):
    """Prefere o XPath confirmado, validando que pertence a este pop-up."""
    pertencentes=[]
    for seletor in (seletores.tabela_pecas,seletores.tabela_pecas_alternativa):
        raiz=popup.page if seletor.startswith('xpath=/') else popup
        for t in _visiveis(raiz.locator(seletor)):
            if (popup.evaluate('(p,t)=>p.contains(t)',t.element_handle())
                    and not any(t.evaluate('(a,b)=>a===b',anterior.element_handle()) for anterior in pertencentes)):
                pertencentes.append(t)
    conteineres = _conteineres_pecas(popup,seletores)
    if len(conteineres) > 1:
        return []
    todas = _visiveis(popup.locator(seletores.tabela))
    # Element Plus usa uma tabela para o cabeçalho e outra para as linhas.
    # Só descarte o cabeçalho se houver um corpo no mesmo componente.
    def tem_corpo_separado(tabela):
        return tabela.evaluate('''t => {
            if (!t.matches('table.el-table__header') || t.tBodies.length) return false;
            const componente = t.closest('.el-table');
            return componente && [...componente.querySelectorAll('table.el-table__body')]
                .some(corpo => corpo.closest('.el-table') === componente && corpo.tBodies.length);
        }''')

    candidatas = ([t for t in pertencentes if not tem_corpo_separado(t)]
                  or [t for t in todas if not tem_corpo_separado(t)])
    if conteineres:
        candidatas = [t for t in candidatas if conteineres[0].evaluate('(c,t)=>c.contains(t)',t.element_handle())]
    return candidatas


def _popup_com_tabela(page, seletores):
    return [p for p in _visiveis(page.locator(seletores.popup))
            if _tabelas_pecas(p, seletores) and p.get_attribute('aria-busy') != 'true']


def _pronto(page, lista, seletores):
    sinal = (_visiveis(page.locator(seletores.resultados_prontos))
             if seletores.resultados_prontos else [])
    if len(sinal) > 1:
        raise FalhaEtapa('Sinal de resultados prontos não é único; confira resultados_prontos.')
    if seletores.resultados_prontos:
        return bool(sinal)
    if lista.get_attribute('aria-busy') is not None:
        return lista.get_attribute('aria-busy') == 'false'
    confirmado = getattr(page, '_resultados_cilia_estaveis', None)
    return (isinstance(confirmado, tuple)
            and lista.evaluate('(e,anterior)=>e===anterior', confirmado[0])
            and tuple(c.inner_text() for c in _visiveis(lista.locator(seletores.cartao))) == confirmado[1])


@contextmanager
def _monitorar_busca(page):
    estado = {'pendentes': set(), 'concluida': False}

    def iniciou(req):
        if req.resource_type in {'xhr', 'fetch'} and urlsplit(req.url).hostname == 'sistema.cilia.com.br':
            estado['pendentes'].add(req)

    def concluiu(req):
        if req in estado['pendentes']:
            estado['pendentes'].remove(req)
            estado['concluida'] = True

    def falhou(req):
        estado['pendentes'].discard(req)

    eventos = [('request', iniciou), ('requestfinished', concluiu), ('requestfailed', falhou)]
    for evento, funcao in eventos:
        page.on(evento, funcao)
    try:
        yield estado
    finally:
        for evento, funcao in eventos:
            page.remove_listener(evento, funcao)


def _listas_resultados(page,seletores,*,visiveis=True):
    caminhos=[seletores.lista_resultados]
    if seletores.lista_resultados=='xpath=/html/body/div[4]/div/div[2]':
        caminhos.append('xpath=/html/body/div[5]/div/div[2]')
    listas=[]
    for caminho in caminhos:
        locator=page.locator(caminho)
        for lista in (_visiveis(locator) if visiveis else locator.all()):
            if not any(lista.evaluate('(e,a)=>e===a',a.element_handle()) for a in listas):
                listas.append(lista)
    return listas


def _esperar_resultados(page, seletores, *, anteriores=None, dados_nota=None, rede=None):
    inicio = time.monotonic()
    limite = inicio + seletores.timeout_resultados_ms / 1000
    observou_carregamento = False
    assinatura_estavel, desde = None, inicio
    while time.monotonic() < limite:
        listas = _listas_resultados(page,seletores)
        if len(listas) > 1:
            raise FalhaEtapa('Mais de uma lista de resultados visível; consulta interrompida.')
        if listas:
            lista = listas[0]
            # Um cartão visível sozinho não demonstra conclusão do carregamento.
            pronto = _pronto(page, lista, seletores)
            if (not pronto and lista.get_attribute('aria-busy') is None
                    and not seletores.resultados_prontos and dados_nota is not None):
                cartoes = _visiveis(lista.locator(seletores.cartao))
                assinatura = tuple(c.inner_text() for c in cartoes)
                if assinatura != assinatura_estavel or (rede and rede['pendentes']):
                    assinatura_estavel, desde = assinatura, time.monotonic()
                forte = any(getattr(dados_nota, k, None) for k in (
                    'identificador_processo', 'identificador_pedido', 'identificador_sinistro', 'identificador_orcamento'))
                if dados_nota.origens.get('nbs_documento_validado') and dados_nota.origens.get('nbs_direto'):
                    forte = True
                nova = anteriores is not None and assinatura != tuple(anteriores)
                terminou = rede and rede['concluida'] and not rede['pendentes']
                if (cartoes and forte and (nova or terminou) and not (rede and rede['pendentes'])
                        and (time.monotonic() - desde) * 1000 >= seletores.estabilidade_resultados_ms):
                    _resultados_para_inspecao([ler_cartao(c, seletores) for c in cartoes], dados_nota.placa, dados_nota)
                    page._resultados_cilia_estaveis = (lista.element_handle(), assinatura)
                    print('[CILIA] Lista estável e placa/identificadores confirmados; abrindo peças.', flush=True)
                    pronto = True
            carregando = lista.get_attribute('aria-busy') == 'true' or (rede and rede['pendentes'])
            if not pronto or carregando:
                observou_carregamento = True
            if pronto and not carregando:
                cartoes = _visiveis(lista.locator(seletores.cartao))
                if anteriores and not observou_carregamento:
                    atuais = [c.inner_text() for c in cartoes]
                    if atuais == anteriores:
                        page.wait_for_timeout(min(100, max(1, int((limite - time.monotonic()) * 1000))))
                        continue  # A lista anterior não é evidência de resposta à nova pesquisa.
                vazio = seletores.sem_resultados and _visiveis(page.locator(seletores.sem_resultados))
                if vazio and cartoes:
                    raise FalhaEtapa('Página mostra simultaneamente resultados e estado vazio; nenhuma escolha.')
                if not cartoes:
                    raise FalhaEtapa('Nenhum resultado encontrado na consulta concluída do Cilia.')
                return cartoes
        restante = max(1, int((limite - time.monotonic()) * 1000))
        page.wait_for_timeout(min(100, restante))
    raise FalhaEtapa('Tempo esgotado aguardando resultados concluídos. Confirme lista_resultados '
                     'e resultados_prontos em CILIA_SELETORES; a busca não será repetida.')


ROTULOS = {'placa': 'placa', 'processo': 'identificador_processo', 'pedido': 'identificador_pedido',
           'sinistro': 'identificador_sinistro', 'orcamento': 'identificador_orcamento',
           'seguradora': 'seguradora', 'cliente': 'cliente', 'cpf cnpj': 'cpf_cnpj_cliente',
           'cpf': 'cpf_cnpj_cliente', 'cnpj': 'cpf_cnpj_cliente'}

ROTULOS_DATA_PEDIDO = {'data', 'data do pedido', 'data do processo', 'data de abertura',
                       'data de criacao', 'abertura', 'criado em'}


def _data_pedido(valor):
    texto = re.sub(r'\s+(?:às|as)\s+', ' ', valor.strip(), flags=re.I).replace('T', ' ')
    for formato in ('%d/%m/%Y', '%Y-%m-%d'):
        for hora in (' %H:%M:%S', ' %H:%M', ''):
            try:
                return datetime.strptime(texto, formato + hora)
            except ValueError:
                continue
    return None


class _BotaoVerificado:
    """Fixa o nó DOM e revalida após a pausa visual do clique."""
    def __init__(self, locator, verificar):
        self._handle = locator.element_handle()
        self._verificar = verificar
        if self._handle is None:
            raise FalhaEtapa('Botão do processo desapareceu; nenhum outro será usado.')

    def wait_for(self, *, state):
        self._handle.wait_for_element_state(state)

    def scroll_into_view_if_needed(self):
        self._handle.scroll_into_view_if_needed()

    def click(self):
        self._verificar()
        self._handle.click()


def ler_cartao(cartao, seletores):
    dados = {}
    datas_sem_rotulo = set()
    linhas_identificadores = []
    texto = cartao.inner_text()
    # Apenas linhas rotuladas completas; não procura identificadores por substring.
    for linha in texto.splitlines():
        rotulo, separador, valor = linha.partition(':')
        nome = normalizar_nome(rotulo)
        campo = ROTULOS.get(nome) if separador else None
        if separador and nome in ROTULOS_DATA_PEDIDO:
            campo = 'data_pedido'
        else:
            linhas_identificadores.append(linha)
            if re.match(r'^\s*(?:\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})', linha):
                data = _data_pedido(linha)
                if data is not None:
                    datas_sem_rotulo.add(data)
        varios = re.search(r'(?i)\b(?:sinistro|orçamento|orcamento|pedido|processo)\s*:', valor)
        if campo and valor.strip() and not varios:
            if campo in dados and dados[campo] != valor.strip():
                raise FalhaEtapa('Cartão com identificadores contraditórios; leitura não confirmada.')
            dados[campo] = valor.strip()
    for rotulo, valor in re.findall(r'(?i)\b(sinistro|orçamento|orcamento|pedido|processo)\s*:\s*([0-9]+)(?![0-9A-Za-z])',
                                    '\n'.join(linhas_identificadores)):
        campo = ROTULOS[normalizar_nome(rotulo)]
        if campo in dados and dados[campo] != valor:
            raise FalhaEtapa('Identificadores contraditórios no cartão; nenhuma escolha.')
        dados[campo] = valor
    placas = {normalizar_placa(linha.strip()) for linha in texto.splitlines()
              if re.fullmatch(r'[A-Za-z]{3}-?[0-9][A-Za-z0-9][0-9]{2}', linha.strip(), re.ASCII)}
    if len(placas) == 1 and 'placa' not in dados:
        dados['placa'] = placas.pop()
    for campo, seletor in seletores.campos_resultado.items():
        elementos = _visiveis(cartao.locator(seletor))
        if len(elementos) > 1:
            raise FalhaEtapa('Campo do cartão não é único; confira campos_resultado.')
        if elementos:
            valor = elementos[0].inner_text().strip()
            if not valor:
                raise FalhaEtapa('Campo do cartão configurado está vazio.')
            if campo in dados and dados[campo] != valor and not (
                    campo == 'data_pedido' and _data_pedido(valor) is not None
                    and _data_pedido(dados[campo]) == _data_pedido(valor)):
                raise FalhaEtapa('Seletor e rótulo do cartão discordam; nenhuma escolha.')
            dados[campo] = valor
    if 'data_pedido' not in dados and len(datas_sem_rotulo) == 1:
        dados['data_pedido'] = next(iter(datas_sem_rotulo)).isoformat()
    return dados


def _comparavel(campo, valor):
    if campo == 'placa':
        return normalizar_placa(valor)
    if campo == 'cpf_cnpj_cliente':
        return documento_canonico(valor)
    if campo in {'seguradora', 'cliente'}:
        return normalizar_nome(valor)
    return str(valor).strip().upper()


def _resultados_compativeis(registros, placa, dados_nota, *, inspecao_nbs=False):
    alvo = normalizar_placa(placa)
    veiculo = []
    for indice, dados in enumerate(registros):
        if not dados.get('placa'):
            raise FalhaEtapa('Não foi possível verificar a placa de todos os resultados; configure campos_resultado.')
        if normalizar_placa(dados['placa']) == alvo:
            veiculo.append((indice, dados))
    if not veiculo:
        raise FalhaEtapa('Nenhum resultado corresponde à placa exata da NF.')
    fortes = ('identificador_processo', 'identificador_pedido', 'identificador_sinistro', 'identificador_orcamento')
    secundarios = ('seguradora', 'cpf_cnpj_cliente', 'cliente')
    esperados = {campo: getattr(dados_nota, campo, None) for campo in fortes + secundarios}
    esperados = {campo: valor for campo, valor in esperados.items() if valor}
    compativeis, incompletos = [], []
    for indice, dados in veiculo:
        divergente = any(dados.get(campo) and _comparavel(campo, dados[campo]) != _comparavel(campo, valor)
                         for campo, valor in esperados.items())
        if divergente:
            continue
        faltantes = [campo for campo in esperados if not dados.get(campo)
                     and (campo in fortes or (len(veiculo) > 1 and not inspecao_nbs))]
        if faltantes:
            incompletos.append(indice)
        else:
            compativeis.append(indice)
    if incompletos:
        raise FalhaEtapa('Resultados sem identificadores suficientes para confirmar o processo da NF.')
    return compativeis


def identificar_resultado(registros, placa, dados_nota=None):
    compativeis = _resultados_compativeis(registros, placa, dados_nota)
    if len(compativeis) != 1:
        raise FalhaEtapa(f'Processo não identificado de forma única: {len(compativeis)} candidatos compatíveis. '
                         'Nenhum resultado será escolhido por posição.')
    return compativeis[0]


def _resultados_para_inspecao(registros, placa, dados_nota):
    if dados_nota is not None and dados_nota.origens.get('nbs_direto') and dados_nota.origens.get('nbs_documento_validado'):
        indices = _resultados_compativeis(registros, placa, dados_nota, inspecao_nbs=True)
        if not indices:
            raise FalhaEtapa('Nenhum pedido compatível com os dados da NF foi encontrado.')
        if len(indices) == 1:
            return indices
        datas = {i: _data_pedido(registros[i].get('data_pedido', '')) for i in indices}
        if any(data is None for data in datas.values()):
            raise FalhaEtapa('Não foi possível confirmar a data de todos os pedidos compatíveis. '
                             'Confira o campo data_pedido em CILIA_SELETORES.')
        return sorted(indices, key=datas.__getitem__, reverse=True)
    return [identificar_resultado(registros, placa, dados_nota)]


def _tabela_resumo(detalhes, seletores, *, aceitar_vazia=False):
    tabela = detalhes.locator('[data-testid="orders-order-table-pieces"]')
    try:
        tabela.first.wait_for(state='visible', timeout=seletores.timeout_popup_ms)
    except TimeoutError:
        raise FalhaEtapa('A tabela de resumo das peças não carregou na nova aba.') from None
    tabelas = _visiveis(tabela)
    if len(tabelas) != 1:
        raise FalhaEtapa('Tabela de resumo das peças não identificada de forma única.')
    tabela = tabelas[0]
    status = tabela.locator('tbody tr td:first-child .orders-order-table-pieces__status')
    pronto = status.locator('.el-tag__content')
    if aceitar_vazia:
        pronto = pronto.or_(tabela.locator('.el-table__empty-block'))
    try:
        pronto.filter(visible=True).first.wait_for(state='visible', timeout=seletores.timeout_popup_ms)
    except TimeoutError:
        raise FalhaEtapa('Os status das peças não carregaram na tabela de resumo.') from None
    return tabela


def _status_para_abrir(detalhes, seletores, prioridade):
    tabela = _tabela_resumo(detalhes, seletores)
    status = tabela.locator('tbody tr td:first-child .orders-order-table-pieces__status')
    for texto in prioridade:
        rotulo = STATUS_IMPEDITIVOS.get(texto, re.escape(texto))
        candidatos = _visiveis(status.filter(has=detalhes.locator(
            '.el-tag__content', has_text=re.compile(r'^\s*'+rotulo+r'\s*$', re.I))))
        if candidatos:
            return texto, candidatos[0]
    if prioridade == ('Em transporte',):
        em_transporte=status.filter(has=detalhes.locator(
            '.el-tag__content', has_text=re.compile(r'^\s*Em transporte\s*$', re.I))).filter(visible=True)
        try:
            em_transporte.first.wait_for(state='visible', timeout=seletores.timeout_popup_ms)
        except TimeoutError:
            return None
        return 'Em transporte', em_transporte.first
    return None


def _chaves_pecas_da_nota(nota):
    from conferencia_cilia import RelatorioConferencia, _produtos_do_xml
    from selecao_valores_pdf import extrair_valores_pdf

    relatorio = RelatorioConferencia()
    produtos = _produtos_do_xml(nota, relatorio)
    if produtos is None:
        raise FalhaEtapa(relatorio.pendencias[0])
    try:
        valores = extrair_valores_pdf(nota, produtos)
    except FalhaEtapa:
        raise
    except Exception as erro:
        raise FalhaEtapa('Não foi possível confirmar os códigos e valores líquidos do PDF da NF.') from erro
    chaves = {(item.codigo, item.liquido) for item in valores}
    if len(chaves) != len(valores):
        raise FalhaEtapa('A NF contém peças repetidas com o mesmo código e valor líquido.')
    return chaves


def _status_das_pecas(detalhes, seletores, chaves, *, anunciar=True, grupos=None):
    from selecao_valores_pdf import _moeda, normalizar_codigo

    with etapa_do_fluxo('carregar tabela geral e localizar peças por código e valor'):
        resumo = _tabela_resumo(detalhes, seletores, aceitar_vazia=True)
    encontrados = {}
    rotulos = {**STATUS_IMPEDITIVOS, 'Aguardando NF': r'(?:Aguardando|Ag\.?)\s+(?:NF|Nota Fiscal)',
               'NF Anexada': r'(?:NF|Nota Fiscal) Anexada',
               'NF Enviada': r'(?:NF|Nota Fiscal) Enviada', 'Em transporte': r'Em transporte',
               'Cancelado': r'Cancelad[oa]'}
    # Na tabela geral, o código é a terceira coluna e o preço é a sexta.
    for linha in _visiveis(resumo.locator('tbody > tr')):
        celulas = linha.locator(':scope > td')
        if celulas.count() < 6:
            continue
        celula_codigo = celulas.nth(2)
        texto_codigo = celula_codigo.inner_text().strip()
        if texto_codigo.endswith(('...', '…')):
            titulos = celula_codigo.locator('[title]').all()
            texto_codigo = celula_codigo.get_attribute('title') or (
                titulos[0].get_attribute('title') if len(titulos) == 1 else '')
        codigo = normalizar_codigo(texto_codigo)
        try:
            chave = codigo, _moeda(celulas.nth(5).inner_text().strip())
        except (ValueError, ArithmeticError):
            continue
        if chave not in chaves:
            continue
        controle = celulas.first.locator('.orders-order-table-pieces__status')
        if controle.count() != 1:
            raise FalhaEtapa(f'Peça {codigo} encontrada, mas o controle de status não é único.',
                             etapa='identificar status na tabela geral')
        etiqueta = controle.locator('.el-tag__content')
        if etiqueta.count() != 1:
            raise FalhaEtapa(f'Peça {codigo} encontrada, mas o status não pôde ser confirmado.',
                             etapa='identificar status na tabela geral')
        texto = etiqueta.inner_text().strip()
        status = next((nome for nome, padrao in rotulos.items() if re.fullmatch(padrao, texto, re.I)), texto)
        encontrados.setdefault(status, controle)
        if grupos is not None:
            grupos.setdefault(status, []).append(chave)
        if anunciar:
            print(f'[CILIA] Peça {codigo} e valor líquido encontrados na tabela geral. Status: {status}.', flush=True)
    return encontrados


def _pecas_entregues(page, nota, seletores, esperadas):
    from selecao_codigos_pdf import CODIGO
    from selecao_valores_pdf import _moeda, coluna_preco, normalizar_codigo
    from tooltip_nota_cilia import ler_nota_da_linha

    popups = _popup_com_tabela(page, seletores)
    tabelas = _tabelas_pecas(popups[0], seletores) if len(popups) == 1 else []
    if len(tabelas) != 1 or not tabelas[0].evaluate('(t,fixa)=>t===fixa', page._tabela_pecas_elemento):
        raise FalhaEtapa('Tabela das peças entregues não confirmada.')
    coluna = coluna_preco(tabelas[0], popups[0])
    confirmadas = set()
    for linha in tabelas[0].locator(':scope > tbody > tr').all():
        codigo, preco = linha.locator(CODIGO), linha.locator(coluna)
        if codigo.count() != 1 or preco.count() != 1:
            continue
        try:
            chave = normalizar_codigo(codigo.inner_text()), _moeda(preco.inner_text())
            if chave in esperadas and ler_nota_da_linha(page, linha).numero == numero_canonico(nota.numero):
                confirmadas.add(chave)
        except (FalhaEtapa, ValueError, ArithmeticError, PlaywrightError):
            continue
    return confirmadas


def _executar_status_por_peca(page, abrir, indices, registros, clicar, nota, seletores,
                              chaves, preparar_pedido, aceitar_pedido):
    for indice in indices:
        aba = abrir(indice)
        grupos = {}
        controles = _status_das_pecas(aba, seletores, chaves, grupos=grupos)
        if Counter(chave for grupo in grupos.values() for chave in grupo) == Counter(chaves):
            break
        aba.close()
        del page._aba_processo_cilia
        print('[CILIA] Peças da NF incompletas ou ambíguas neste processo. Buscando no próximo.',
              flush=True)
    else:
        codigos = ', '.join(sorted({codigo for codigo, _ in chaves}))
        raise FalhaEtapa(f'Nenhum processo compatível contém todas as peças da NF com código e valor '
                         f'confirmados de forma única. Códigos buscados: {codigos}.',
                         etapa='localizar peças da NF nos processos do Cilia')

    registro = registros[indice]
    pendentes = nota.origens['pecas_pendentes_cilia'] = {}
    for status, grupo in grupos.items():
        if status in {'Aguardando NF', 'NF Enviada', 'NF Anexada', 'Em transporte', 'Entregue na oficina'}:
            continue
        for codigo, _ in grupo:
            pendentes.setdefault(codigo, status)
    grupos = {status: {chave for chave in grupo if chave[0] not in pendentes}
              for status, grupo in grupos.items()}
    aguardando = grupos.get('Aguardando NF', set())
    if aguardando:
        from anexo_nf_cilia import anexar_nota_fiscal

        with etapa_do_fluxo('anexar XML da nota fiscal em Aguardando NF'):
            anexar_nota_fiscal(aba, clicar, controles['Aguardando NF'], nota, registro, aguardando)
        metricas = vars(aba).get('_metricas_cilia')
        if metricas is not None:
            metricas.status_percorridos.append('Aguardando NF')
            metricas.etapas_concluidas.append('Anexo do XML da nota fiscal no Cilia')
        aba.close()
        aba = abrir(indice, reabertura=True)
        limite = time.monotonic() + seletores.timeout_popup_ms / 1000
        while True:
            atuais = {}
            controles = _status_das_pecas(aba, seletores, chaves, grupos=atuais, anunciar=False)
            avancadas = Counter(chave for status in ('NF Enviada', 'NF Anexada', 'Em transporte',
                                                      'Entregue na oficina') for chave in atuais.get(status, []))
            ocorrencias = Counter(chave for grupo in atuais.values() for chave in grupo)
            if all(avancadas[chave] == ocorrencias[chave] == 1 for chave in aguardando):
                for codigo, valor in chaves:
                    chave = codigo, valor
                    if ocorrencias[chave] != 1:
                        pendentes[codigo] = 'Peça ausente ou ambígua após o envio da NF'
                    elif avancadas[chave] != 1:
                        pendentes.setdefault(codigo, 'Status sem fluxo de entrega após o envio da NF')
                grupos = {status: {chave for chave in grupo if chave in chaves and chave[0] not in pendentes}
                          for status, grupo in atuais.items()}
                break
            if time.monotonic() >= limite:
                raise FalhaEtapa('O Cilia não confirmou a mudança de status das peças após o envio do XML.',
                                 etapa='confirmar envio da nota fiscal')
            aba.wait_for_timeout(100)
    transporte = grupos.get('Em transporte', set())
    oficina = grupos.get('Entregue na oficina', set())
    iniciou_grupo = False
    for status in ('NF Enviada', 'NF Anexada'):
        anexadas = grupos.get(status, set())
        if not anexadas:
            continue
        if iniciou_grupo:
            controles = _status_das_pecas(aba, seletores, anexadas, anunciar=False)
        if status not in controles:
            raise FalhaEtapa(f'Peças esperadas não encontradas em {status} após reabrir o processo.')
        _abrir_tabela_status(aba, clicar, (status, controles[status]), registro, seletores)
        aba._pecas_do_status = anexadas
        if preparar_pedido(aba):
            transporte |= anexadas
        else:
            pendentes.update({codigo: f'{status} — início da entrega não confirmado' for codigo, _ in anexadas})
        aba.close()
        aba = abrir(indice, reabertura=True)
        iniciou_grupo = True
    if transporte:
        limite = time.monotonic() + seletores.timeout_popup_ms / 1000
        controle = None
        while time.monotonic() < limite:
            atuais = {}
            botoes = _status_das_pecas(aba, seletores, transporte, grupos=atuais, anunciar=False)
            if Counter(atuais.get('Em transporte', [])) == Counter(transporte):
                controle = botoes['Em transporte']
                break
            aba.wait_for_timeout(100)
        if controle is None:
            raise FalhaEtapa('As peças esperadas não chegaram juntas ao status Em transporte.',
                             etapa='aguardar transição para Em transporte')
        _abrir_tabela_status(aba, clicar, ('Em transporte', controle), registro, seletores)
        aba._pecas_do_status = transporte
        if not aceitar_pedido(aba):
            raise FalhaEtapa('Não foi possível confirmar todas as peças do grupo Em transporte.',
                             etapa='conferir e marcar peças em Em transporte')
    if oficina:
        aba_oficina = abrir(indice, reabertura=True) if transporte else aba
        try:
            botoes = _status_das_pecas(aba_oficina, seletores, oficina, anunciar=False)
            confirmadas = set()
            if 'Entregue na oficina' in botoes:
                _abrir_tabela_status(aba_oficina, clicar, ('Entregue na oficina', botoes['Entregue na oficina']),
                                     registro, seletores)
                confirmadas = _pecas_entregues(aba_oficina, nota, seletores, oficina)
            for codigo, _ in oficina - confirmadas:
                pendentes[codigo] = 'Entregue na oficina — NF da peça não confirmada'
        finally:
            if aba_oficina is not aba:
                aba_oficina.close()
                page._aba_processo_cilia = aba
                aba.bring_to_front()
    if not transporte:
        aba._resultado_status_pecas = 'pecas_pendentes' if pendentes else 'entrega_ja_realizada'
    return registro


def _status_tem_nota(page, nota, seletores):
    from tooltip_nota_cilia import GATILHO_NF_VENDA, TEXTO_SELO_NF, ler_nota_da_linha

    alvo = numero_canonico(nota.numero)
    popups = _popup_com_tabela(page, seletores)
    tabelas = _tabelas_pecas(popups[0], seletores) if len(popups) == 1 else []
    if len(tabelas) != 1 or not tabelas[0].evaluate(
            '(t,esperada)=>t===esperada', page._tabela_pecas_elemento):
        raise FalhaEtapa('A tabela mudou durante a conferência do status da NF.')
    for linha in tabelas[0].locator(':scope > tbody > tr').all():
        selos = linha.locator(GATILHO_NF_VENDA).or_(linha.get_by_text(TEXTO_SELO_NF))
        if not _visiveis(selos):
            continue
        try:
            leitura = ler_nota_da_linha(page, linha)
        except FalhaEtapa as erro:
            print(f'[CILIA] NF do selo não confirmada neste status. {erro}', flush=True)
            continue
        if leitura.numero == alvo:
            return True
    return False


def _verificar_status_impeditivos(abrir_detalhes, indices, registros, clicar, nota, seletores):
    aprovacao, oficina = STATUS_IMPEDITIVOS
    pedidos_oficina = []
    for indice in indices:
        detalhes = abrir_detalhes(indice)
        try:
            status = _status_para_abrir(detalhes, seletores, (aprovacao,))
            if _status_para_abrir(detalhes, seletores, (oficina,)) is not None:
                pedidos_oficina.append(indice)
            if status is not None:
                _abrir_tabela_status(detalhes, clicar, status, registros[indice], seletores)
                if _status_tem_nota(detalhes, nota, seletores):
                    raise NotaComStatusImpeditivo(nota.numero, aprovacao)
        finally:
            detalhes.close()
    for indice in pedidos_oficina:
        detalhes = abrir_detalhes(indice)
        try:
            status = _status_para_abrir(detalhes, seletores, (oficina,))
            if status is not None:
                _abrir_tabela_status(detalhes, clicar, status, registros[indice], seletores)
                if _status_tem_nota(detalhes, nota, seletores):
                    raise NotaComStatusImpeditivo(nota.numero, oficina)
        finally:
            detalhes.close()


def pesquisar_placa(page, clicar, *, metricas=None, placa=None, dados_nota=None, seletores=None,
                    aceitar_pedido=None, preparar_pedido=None):
    if dados_nota is not None:
        if placa is not None and normalizar_placa(placa) != normalizar_placa(dados_nota.placa):
            raise FalhaEtapa('Placa informada diverge da NF; consulta interrompida.')
        placa = dados_nota.placa
    normalizar_placa(placa)  # Antes de qualquer clique. Não solicita placa no terminal.
    seletores = seletores or SeletoresCilia.do_ambiente()
    page._resultados_cilia_estaveis = None
    if getattr(page, '_pesquisa_placa_enviada', False):
        raise FalhaEtapa('A pesquisa por placa já foi iniciada nesta execução.')
    if _popup_com_tabela(page, seletores):
        raise FalhaEtapa('Já existe uma tabela de peças aberta; não será confundida com o novo pedido.')
    page._pesquisa_placa_enviada = True
    if metricas is not None:
        metricas.evento('PLATE_SEARCH', etapa='PESQUISA_PLACA')
    print('[CILIA] Pesquisando placa', flush=True)
    candidatos=_candidatos_placa(page,seletores)
    # HTML real: input placeholder="Placa". Não alterna a lupa quando esse
    # formulário já está aberto (o segundo clique pode ocultá-lo).
    aberta=(len(candidatos)==1 and candidatos[0].locator('xpath=ancestor::form[1]').count()==1
            and candidatos[0].evaluate('''e=>/^(placa|placa do veículo)$/i.test(
                e.getAttribute('placeholder')||e.getAttribute('aria-label')||'')'''))
    if aberta:
        print('[CILIA] Campo Placa já visível; preservando pesquisa aberta.',flush=True)
    else:
        with etapa_do_fluxo('abrir formulário de pesquisa da placa'):
            _abrir_pesquisa(page, seletores, clicar)
    with etapa_do_fluxo('localizar e preencher campo da placa'):
        campo = _aguardar_campo_placa(page,seletores)
        clicar(page, campo)
        preencher(page, campo, placa, lambda *_: None)
    if campo.input_value() != placa:
        raise FalhaEtapa('O portal alterou o formato da placa; envio interrompido para conferência, sem adaptação silenciosa.')
    listas_antes = _listas_resultados(page,seletores,visiveis=False)
    anteriores = None
    if len(listas_antes) == 1:
        anteriores = [c.inner_text() for c in _visiveis(listas_antes[0].locator(seletores.cartao))]
    with _monitorar_busca(page) as rede:
        with etapa_do_fluxo('localizar o botão Buscar no formulário da placa'):
            buscar = _aguardar_buscar(page,seletores,campo)
        buscar_fixo, campo_fixo = buscar.element_handle(), campo.element_handle()
        def verificar_buscar():
            if (buscar_fixo is None or campo_fixo is None or buscar.count() != 1
                    or not buscar_fixo.evaluate('e=>e.isConnected')
                    or not buscar.evaluate('(b,fixo)=>b===fixo', buscar_fixo)):
                raise FalhaEtapa('Botão Buscar mudou antes do envio; nenhuma repetição automática.')
            if not buscar_fixo.evaluate('(b,c)=>c.isConnected && !!c.form && b.form===c.form', campo_fixo):
                raise FalhaEtapa('Botão Buscar não pertence ao formulário da placa; envio bloqueado.')
            if campo.input_value() != placa:
                raise FalhaEtapa('Placa mudou antes do envio; busca bloqueada.')
            rotulo = normalizar_nome(' '.join((buscar.inner_text(), buscar.get_attribute('title') or '',
                                               buscar.get_attribute('aria-label') or '')))
            if any(acao in rotulo for acao in ('entreg', 'finaliz', 'excluir', 'cancelar', 'baixar')):
                raise FalhaEtapa('Botão Buscar indica outra ação; envio bloqueado.')
        with etapa_do_fluxo('clicar em Buscar para pesquisar a placa'):
            clicar(page, _BotaoVerificado(buscar, verificar_buscar))
        with etapa_do_fluxo('aguardar resultados da busca pela placa'):
            cartoes = _esperar_resultados(page, seletores, anteriores=anteriores, dados_nota=dados_nota, rede=rede)
    registros = [ler_cartao(cartao, seletores) for cartao in cartoes]
    indices = _resultados_para_inspecao(registros, placa, dados_nota)
    if metricas is not None:
        metricas.etapas_concluidas.append('Pesquisa da placa')
    def verificar(*, reabertura=False):
        listas = _listas_resultados(page, seletores)
        if len(listas) != 1:
            raise FalhaEtapa('Lista de resultados mudou ou não é única após a busca.')
        lista = listas[0]
        if lista.get_attribute('aria-busy') == 'true' or (not reabertura and not _pronto(page, lista, seletores)):
            raise FalhaEtapa('Resultados voltaram a carregar; nenhum pedido será aberto.')
        novos = _visiveis(lista.locator(seletores.cartao))
        if [ler_cartao(c, seletores) for c in novos] != registros:
            raise FalhaEtapa('Resultados mudaram antes do clique; nenhum pedido será aberto.')
        return novos

    def abrir_detalhes(indice, *, reabertura=False):
        with etapa_do_fluxo('abrir a página do processo no Cilia'):
            escolhido = verificar(reabertura=reabertura)[indice]
            botao = _unico(escolhido.locator(seletores.abrir_resultado), 'Botão de abrir o processo')
            try:
                with page.expect_popup(timeout=seletores.timeout_popup_ms) as nova_aba:
                    clicar(page, _BotaoVerificado(botao, lambda: verificar(reabertura=reabertura)))
                aba = nova_aba.value
            except TimeoutError:
                raise FalhaEtapa('A nova aba do processo não abriu após o clique.') from None
        aba.bring_to_front()
        page._aba_processo_cilia = aba
        aba._dados_nota_cilia = dados_nota
        aba._interacoes_visiveis = getattr(page, '_interacoes_visiveis', False)
        aba._metricas_cilia = metricas
        return aba

    usar_resumo = (dados_nota is not None and dados_nota.origens.get('nbs_direto')
                   and dados_nota.origens.get('nbs_documento_validado'))
    with etapa_do_fluxo('conferir códigos e valores entre XML e PDF'):
        chaves = _chaves_pecas_da_nota(dados_nota) if usar_resumo else set()
    if usar_resumo and not chaves:
        raise FalhaEtapa('A NF não tem peças com código e valor líquido para pesquisar.')
    if usar_resumo and preparar_pedido is not None and aceitar_pedido is not None:
        return _executar_status_por_peca(page, abrir_detalhes, indices, registros, clicar, dados_nota,
                                         seletores, chaves, preparar_pedido, aceitar_pedido)
    if dados_nota is not None and not usar_resumo:
        _verificar_status_impeditivos(abrir_detalhes, indices, registros, clicar, dados_nota, seletores)
        del page._aba_processo_cilia
    encontrou_status = False
    for indice in indices:
        detalhes = abrir_detalhes(indice)
        prioridade = ('NF Anexada', 'Em transporte') if preparar_pedido else ('Em transporte', 'NF Anexada')
        if usar_resumo:
            grupos = {}
            encontrados = _status_das_pecas(detalhes, seletores, chaves, grupos=grupos)
            if Counter(chave for grupo in grupos.values() for chave in grupo) != Counter(chaves):
                detalhes.close()
                del page._aba_processo_cilia
                print('[CILIA] Peças da NF incompletas ou ambíguas neste processo. Buscando no próximo.',
                      flush=True)
                continue
            texto = next((nome for nome in (*STATUS_IMPEDITIVOS, *prioridade) if nome in encontrados), None)
            if texto is None:
                raise FalhaEtapa(f'Peças da NF encontradas com status sem fluxo de entrega: {", ".join(encontrados)}.')
            status = texto, encontrados[texto]
        else:
            status = _status_para_abrir(detalhes, seletores, prioridade)
        if status is None:
            detalhes.close()
            del page._aba_processo_cilia
            print('[CILIA] Pedido sem Em transporte ou NF Anexada; aba fechada.', flush=True)
            continue
        encontrou_status = True
        registro = registros[indice]
        _abrir_tabela_status(detalhes, clicar, status, registro, seletores)
        if usar_resumo and status[0] in STATUS_IMPEDITIVOS:
            if _status_tem_nota(detalhes, dados_nota, seletores):
                raise NotaComStatusImpeditivo(dados_nota.numero, status[0])
            raise FalhaEtapa(f'Peça com código e valor da NF em {status[0]}, mas o selo não confirmou '
                             'a mesma nota fiscal. A entrega foi interrompida neste processo.')
        if preparar_pedido and status[0] == 'NF Anexada':
            iniciou = preparar_pedido(detalhes)
            if usar_resumo and not iniciou:
                raise FalhaEtapa('A entrega não foi iniciada em NF Anexada. '
                                 'Confira a leitura do selo NF de Venda e a seleção das peças antes de continuar.')
            detalhes.close()
            del page._aba_processo_cilia
            detalhes = abrir_detalhes(indice, reabertura=iniciou)
            if usar_resumo:
                limite = time.monotonic() + seletores.timeout_popup_ms / 1000
                transporte = None
                while transporte is None and time.monotonic() < limite:
                    transporte = _status_das_pecas(detalhes, seletores, chaves, anunciar=False).get('Em transporte')
                    if transporte is None:
                        detalhes.wait_for_timeout(100)
                status = ('Em transporte', transporte) if transporte is not None else None
            else:
                status = _status_para_abrir(detalhes, seletores, ('Em transporte',))
            if status is None:
                if iniciou or usar_resumo:
                    raise FalhaEtapa('As peças da NF no pedido reaberto ainda não aparecem em Em transporte.')
                detalhes.close()
                del page._aba_processo_cilia
                continue
            _abrir_tabela_status(detalhes, clicar, status, registro, seletores)
        if aceitar_pedido is None or aceitar_pedido(detalhes):
            return registro
        if usar_resumo:
            raise FalhaEtapa('As peças foram localizadas na tabela geral, mas a conferência da NF '
                             'ficou incompleta no status aberto. A entrega foi interrompida neste processo.')
        detalhes.close()
        del page._aba_processo_cilia
        print('[CILIA] NF incompleta neste pedido; procurando no próximo.', flush=True)
    if encontrou_status:
        raise FalhaEtapa('Nenhum pedido compatível contém todos os itens da NF conferidos. Comprovante não consultado.')
    if usar_resumo:
        raise FalhaEtapa('Nenhum processo compatível contém todas as peças da NF com código e valor líquido confirmados.')
    raise FalhaEtapa('Nenhum pedido compatível tem peças com status Em transporte ou NF Anexada.')


def _abrir_tabela_status(page, clicar, status, registro, seletores):
    texto, botao_status = status
    print(f'[CILIA] Abrindo peças pelo status {texto}.', flush=True)
    with etapa_do_fluxo(f'abrir tabela do status {texto}'):
        with _monitorar_busca(page) as rede:
            clicar(page, botao_status)
            _aguardar_tabela_status(page, registro, seletores, rede)
    metricas = vars(page).get('_metricas_cilia')
    if metricas is not None:
        metricas.status_percorridos.append(texto)


def _aguardar_tabela_status(page, registro, seletores, rede):
    limite = time.monotonic() + seletores.timeout_popup_ms / 1000
    ultimo_total_tabelas = 0
    while time.monotonic() < limite:
        popups = _popup_com_tabela(page, seletores)
        if len(popups) > 1:
            raise FalhaEtapa('Mais de um pop-up de peças visível; abertura não confirmada.')
        if popups and not rede['pendentes']:
            popup = popups[0]
            tabelas = _tabelas_pecas(popup, seletores)
            ultimo_total_tabelas = len(tabelas)
            if len(tabelas) == 1:
                tabela = tabelas[0]
                carregando = (tabela.get_attribute('aria-busy') == 'true'
                              or _visiveis(popup.locator('.el-loading-mask, [aria-busy="true"]')))
                linhas = tabela.locator(':scope > tbody > tr > td')
                vazio = (rede['concluida'] or tabela.get_attribute('aria-busy') == 'false') and _visiveis(
                    popup.locator('.el-table__empty-block'))
                if not carregando and (linhas.count() or vazio):
                    page._processo_cilia_confirmado = registro
                    page._tabela_pecas_aberta = True
                    page._popup_pecas_elemento = popup.element_handle()
                    page._tabela_pecas_elemento = tabela.element_handle()
                    print('[CILIA] Tabela de peças aberta; nenhuma ação de entrega executada.', flush=True)
                    return
        page.wait_for_timeout(min(100, max(1, int((limite - time.monotonic()) * 1000))))
    raise FalhaEtapa('Tabela de peças do pop-up não identificada de forma única após aguardar o carregamento '
                    f'(última contagem: {ultimo_total_tabelas}). O clique não será repetido.')
