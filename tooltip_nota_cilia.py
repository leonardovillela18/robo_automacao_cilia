"""Hover por linha e leitura de NF sem reutilizar tooltip de outra peça."""
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from html.parser import HTMLParser
from playwright.sync_api import TimeoutError

from cilia_consulta import FalhaEtapa, _visiveis
from conferencia_pecas import decimal_brasileiro
from notas_conference import numero_canonico

SELO_NF='xpath=./td[5]/div/div/div[2]/div[2]/span'
GATILHO_NF_VENDA = '.invoice-status .invoice-status__text--sale.el-tooltip__trigger'
TOOLTIPS='[role="tooltip"], .tooltip, .material-tooltip, .v-tooltip__content, .q-tooltip, [data-tippy-root]'
ROTULO_NF_VENDA = r'(?:NF|Nota Fiscal)\s+de\s+Venda'
SUFIXO_NUMERO_NF = r'\s*[:#]\s*([0-9]{1,12})'
NUMERO_NO_SELO = re.compile(ROTULO_NF_VENDA + SUFIXO_NUMERO_NF, re.I)
TEXTO_SELO_NF = re.compile(rf'^\s*{ROTULO_NF_VENDA}(?:{SUFIXO_NUMERO_NF})?\s*$', re.I)
TEXTO_NUMERO_NF = re.compile(r'^\s*N[º°o]\.?\s*:\s*[0-9]{1,12}\s*$', re.I)
TEXTO_CARTAO_NF = re.compile(
    r'^\s*N[º°o]\.?\s*:\s*[0-9]{1,12}\s*Data\s*:\s*\d{2}/\d{2}/\d{4}'
    r'(?:\s*-?\s*\d{2}:\d{2}(?::\d{2})?)?\s*Valor\s*:\s*'
    r'(?:R\$\s*)?[0-9][0-9.]*,[0-9]{2}\s*$', re.I)


@dataclass(frozen=True)
class NotaTooltip:
    numero: str
    valor: Decimal | None


class _Texto(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes=[]

    def handle_data(self,data):
        self.partes.append(data)


def interpretar_tooltip(texto, *, somente_numero=False):
    leitor=_Texto();leitor.feed(texto)
    texto=' '.join(leitor.partes)
    texto = re.sub(r'(?<=[0-9])(?=(?:Data|Valor)\s*:)', ' ', texto, flags=re.I)
    numeros=re.findall(rf'\b(?:N[º°o]\.?|N[uú]mero(?:\s+da\s+(?:NF|Nota(?:\s+Fiscal)?))?|{ROTULO_NF_VENDA}|NF|Nota(?:\s+Fiscal)?)\s*[:#]\s*([0-9]+)(?=\b|Data\s*:)',texto,re.I)
    if not numeros or any(len(n)>12 for n in numeros):
        raise FalhaEtapa('Tooltip sem número de NF identificável.')
    notas={numero_canonico(n) for n in numeros}
    if len(notas)!=1:
        raise FalhaEtapa('Tooltip com mais de uma NF; associação ambígua.')
    if somente_numero:
        return NotaTooltip(notas.pop(), None)
    valores=re.findall(r'\bValor(?:\s+l[íi]quido)?\s*:\s*(?:R\$\s*)?([0-9][0-9.]*,[0-9]{2})\b',texto,re.I)
    if not valores and re.search(r'\bValor(?:\s+l[íi]quido)?\s*:',texto,re.I):
        raise FalhaEtapa('Valor do tooltip não pôde ser lido com segurança.')
    precos={decimal_brasileiro(v,monetario=True) for v in valores}
    if len(precos)>1:
        raise FalhaEtapa('Tooltip com mais de um valor; associação ambígua.')
    return NotaTooltip(notas.pop(),precos.pop() if precos else None)


def _ativos(locator):
    return [t for t in _visiveis(locator) if t.evaluate('''e=>
        e.getAttribute('aria-hidden')!=='true' &&
        e.getAttribute('data-popper-reference-hidden')!=='true' ''')]


def _pontas(page):
    candidatos=_ativos(page.locator(TOOLTIPS))
    # Bibliotecas podem pôr role=tooltip dentro de outro wrapper de tooltip.
    return [t for t in candidatos if not any(
        t.evaluate('(a,b)=>a!==b&&a.contains(b)',outro.element_handle()) for outro in candidatos)]


def _observar_cartoes(page, selo):
    # Inspeciona o texto renderizado. Cada campo pode estar em um nó diferente,
    # inclusive em elementos cujo posicionamento pertence a um ancestral.
    return page.evaluate_handle(r'''({selo, formato}) => {
        const formatoNF = new RegExp(formato, 'i');
        const rotulo = /N\s*$|N[º°o]\.?\s*:?|^[º°]/i;
        const identidades = new WeakMap();
        let proximo = 0;
        return () => {
            const corpo = document.body;
            const textos = document.createTreeWalker(corpo, NodeFilter.SHOW_TEXT);
            const encontrados = new Map();
            for (let no; (no = textos.nextNode());) {
                if (!rotulo.test(no.nodeValue)) continue;
                for (let e = no.parentElement; e && !e.contains(selo); e = e.parentElement) {
                    const texto = e.innerText?.replace(/\s+/g, ' ').trim();
                    if (!texto || texto.length > 180) break;
                    if (!formatoNF.test(texto)) continue;
                    const caixa = e.getBoundingClientRect();
                    if (!caixa.width || !caixa.height ||
                        e.closest('[aria-hidden="true"], [data-popper-reference-hidden="true"]') ||
                        e.checkVisibility?.({opacityProperty:true, visibilityProperty:true}) === false) break;
                    const alvo = selo.getBoundingClientRect();
                    const distanciaX = Math.max(caixa.left - alvo.right, alvo.left - caixa.right, 0);
                    const distanciaY = Math.max(caixa.top - alvo.bottom, alvo.top - caixa.bottom, 0);
                    const local = e.closest('tr') === selo.closest('tr') && selo.closest('tr') !== null;
                    if (!identidades.has(e)) identidades.set(e, ++proximo);
                    encontrados.set(e, {id:identidades.get(e), texto,
                        proximo: local || (distanciaX <= 48 && distanciaY <= 64)});
                    break;
                }
            }
            return [...encontrados.values()];
        };
    }''', {'selo': selo, 'formato': TEXTO_CARTAO_NF.pattern})


def ler_nota_da_linha(page,linha,*,timeout_ms=2500):
    selos = linha.locator(GATILHO_NF_VENDA).filter(visible=True, has_text=TEXTO_SELO_NF)
    if selos.count() == 0:
        selos = linha.get_by_text(TEXTO_SELO_NF).filter(visible=True)
    if selos.count() == 0:
        selos = linha.locator(SELO_NF).filter(visible=True)
    if selos.count()!=1:
        raise FalhaEtapa('Selo verde de NF não identificado de forma única nesta linha.')
    selo=selos.first
    selo_fixo=selo.element_handle()
    linha_fixa=linha.element_handle()
    if selo_fixo is None or linha_fixa is None:
        raise FalhaEtapa('Linha/selo desapareceu antes da leitura de NF.')
    # Fecha o hover anterior e não clica em nada para revelar o próximo tooltip.
    page.mouse.move(0,0)
    selo.scroll_into_view_if_needed(timeout=timeout_ms)
    observar = _observar_cartoes(page, selo_fixo)
    try:
        return _ler_cartao(page, selo, selo_fixo, linha_fixa, observar, timeout_ms)
    finally:
        observar.dispose()


def _ler_cartao(page, selo, selo_fixo, linha_fixa, observar, timeout_ms):
    fim=time.monotonic()+min(timeout_ms,700)/1000
    anteriores = _pontas(page)
    cartoes_anteriores = observar.evaluate('ler => ler()')
    while (anteriores or any(c['proximo'] for c in cartoes_anteriores)) and time.monotonic()<fim:
        page.wait_for_timeout(50)
        anteriores = _pontas(page)
        cartoes_anteriores = observar.evaluate('ler => ler()')
    ids_anteriores = {c['id'] for c in cartoes_anteriores}
    vinculos_anteriores = set((selo_fixo.get_attribute('aria-describedby') or '').split())
    livre=not anteriores
    try:
        selo.hover(timeout=timeout_ms)
        fim=time.monotonic()+timeout_ms/1000
    except TimeoutError:
        fim = time.monotonic()
    anterior=None
    cartao_anterior = None
    detectados = 0
    referencias = encontrados = 0
    aguardar_mouse = vars(page).get('_interacoes_visiveis', False)
    while True:
        if time.monotonic() >= fim:
            if not aguardar_mouse:
                break
            aguardar_mouse = False
            page.bring_to_front()
            celula_codigo = linha_fixa.query_selector('td:nth-child(4)')
            codigo = celula_codigo.inner_text().strip() if celula_codigo else ''
            peca = f' da peça {codigo}' if codigo else ''
            print(f'[CILIA] Passe o mouse sobre o selo verde NF de Venda{peca} '
                  'e deixe ali até a leitura terminar (até 20 segundos).', flush=True)
            fim = time.monotonic() + 20
            anterior = cartao_anterior = None
        if not linha_fixa.evaluate('(r,s)=>r.isConnected&&s.isConnected&&r.contains(s)',selo_fixo):
            raise FalhaEtapa('Linha/selo mudou durante o hover; NF não confirmada.')
        # Atributos pertencentes ao próprio selo (tooltips nativos/Bootstrap).
        fontes=selo_fixo.evaluate('''s=>{const dados=[];for(let e=s;e&&e.tagName!=='TR';e=e.parentElement){
            for(const a of ['title','data-original-title','data-bs-original-title','data-tooltip-content','data-content','data-bs-content']){
                const v=e.getAttribute(a);if(v)dados.push(v);}if(e.tagName==='TD')break;}return dados;}''')
        lidas=[]
        numero_visivel = NUMERO_NO_SELO.fullmatch(selo_fixo.inner_text().strip())
        if numero_visivel:
            lidas.append(NotaTooltip(numero_canonico(numero_visivel[1]), None))
        for fonte in fontes:
            try:lidas.append(interpretar_tooltip(fonte))
            except FalhaEtapa:continue
        if lidas:
            notas = {leitura.numero for leitura in lidas}
            valores = {leitura.valor for leitura in lidas if leitura.valor is not None}
            if len(notas)!=1 or len(valores)>1:
                raise FalhaEtapa('Atributos do selo divergem sobre a NF; não marcar.')
            return NotaTooltip(notas.pop(), valores.pop() if valores else None)
        ids=selo_fixo.evaluate(r'''s=>{const ids=[];for(let e=s;e&&e.tagName!=='TR';e=e.parentElement){
            ids.push(...(e.getAttribute('aria-describedby')||'').split(/\s+/).filter(Boolean));
            if(e.tagName==='TD')break;}return [...new Set(ids)];}''')
        associados=[]
        referencias = max(referencias, len(ids))
        for identificador in ids:
            raiz = page.locator('[id='+json.dumps(identificador)+']')
            alvos = _ativos(raiz)
            if not alvos and raiz.count() == 1 and raiz.evaluate('''e => !e.closest(
                    '[aria-hidden="true"], [data-popper-reference-hidden="true"]')'''):
                # Um contêiner display:contents pode ter texto visível sem caixa própria.
                alvos = _ativos(raiz.locator('span').filter(has_text=TEXTO_NUMERO_NF))
            associados.extend(alvos)
        encontrados = max(encontrados, len(associados))
        if len(associados)>1:
            raise FalhaEtapa('Mais de um tooltip associado ao selo; não marcar.')
        if not associados and len(ids) == 1 and ids[0] not in vinculos_anteriores:
            # A animação pode esconder o cartão antes da leitura. Só aproveita
            # texto oculto se o hover vinculou um alvo exclusivo a este selo.
            texto_vinculado = selo_fixo.evaluate(r'''(selo, id) => {
                const temId = e => (e.getAttribute('aria-describedby') || '').split(/\s+/).includes(id);
                if (!temId(selo)) return null;
                const titulares = [...document.querySelectorAll('[aria-describedby]')].filter(temId);
                const alvos = document.querySelectorAll('#' + CSS.escape(id));
                if (titulares.length !== 1 || alvos.length !== 1) return null;
                const numero = /^\s*N[º°o]\.?\s*:\s*[0-9]{1,12}\s*$/i;
                const campos = [...alvos[0].querySelectorAll('span')]
                    .filter(e => numero.test(e.textContent));
                return campos.length === 1 ? alvos[0].textContent : null;
            }''', ids[0])
            if texto_vinculado:
                try:
                    return interpretar_tooltip(texto_vinculado, somente_numero=True)
                except FalhaEtapa:
                    pass
        # Tooltip global sem ARIA só vale se o anterior estava fechado e um único
        # tooltip apareceu após este hover. Nunca aproveita um tooltip já aberto.
        atuais=_pontas(page)
        alvo=associados[0] if associados else (
            atuais[0] if not ids and livre and len(atuais)==1 else None)
        if not associados and len(atuais)>1:
            raise FalhaEtapa('Mais de um tooltip visível; NF da linha não confirmada.')
        if alvo is None:
            cartoes_visiveis = observar.evaluate('ler => ler()')
            detectados = max(detectados, len(cartoes_visiveis))
            cartoes = [c for c in cartoes_visiveis if c['proximo'] and c['id'] not in ids_anteriores]
            if len(cartoes)>1:
                raise FalhaEtapa('Mais de um cartão de NF próximo ao selo; associação ambígua.')
            cartao = cartoes[0] if cartoes else None
            if cartao is not None and cartao == cartao_anterior:
                return interpretar_tooltip(cartao['texto'])
            cartao_anterior = cartao
        else:
            cartao_anterior = None
        if alvo is not None:
            texto=alvo.inner_text()
            try:
                leitura=interpretar_tooltip(texto)
            except FalhaEtapa:
                # Para a NF vinculada por ARIA, o preço da peça vem da tabela.
                numeros = _ativos(alvo.locator('span').filter(has_text=TEXTO_NUMERO_NF)) if associados else []
                leitura = None
                if len(numeros) == 1:
                    try:
                        leitura = interpretar_tooltip(texto, somente_numero=True)
                    except FalhaEtapa:
                        pass
                if leitura is None:
                    anterior = None  # Aguarda o conteúdo assíncrono.
            if leitura is not None:
                if associados:
                    return leitura
                if (anterior is not None and texto==anterior[1]
                        and alvo.evaluate('(e,a)=>e===a',anterior[0])):
                    return leitura
                anterior=(alvo.element_handle(),texto)
        else:
            anterior=None
        page.wait_for_timeout(50)
    raise FalhaEtapa('Tooltip da NF indisponível ou sem associação com a linha. '
                    f'Cartões com número, data e valor detectados durante o hover: {detectados}. '
                    f'Referências ARIA no selo: {referencias}; alvos visíveis: {encontrados}.')
