"""Pesquisa por placa no Cilia e acesso ao Conference na segunda aba."""
from dataclasses import dataclass

from interacoes import preencher
from credenciais_conference import obter
from cilia_consulta import BUSCAR, PESQUISAR, PLACA, RESULTADO, FalhaEtapa, pesquisar_placa

CONFERENCE = 'https://conference.atri.com.br/'
LOGIN = 'xpath=//*[@id="login"]'
SENHA = 'xpath=//*[@id="senha"]'
EMPRESAS = 'xpath=/html/body/div[1]/div/div/div[3]/div/form/select'
LOGAR = 'xpath=//*[@id="botao-logar"]'


@dataclass(frozen=True)
class EmpresaConference:
    identificador: str
    nome: str
    documento: str = ''


def listar_empresas(select):
    select.wait_for(state='visible')
    dados = select.locator('option').evaluate_all("""opcoes => opcoes.filter(o =>
        !o.disabled && !o.hidden && o.value !== '' && o.textContent.trim() &&
        !/^(selecione|escolha)(\\s|$)/i.test(o.textContent.trim())
    ).map(o => ({identificador:o.value, nome:o.textContent.trim()}))""")
    if not dados or len({d['identificador'] for d in dados}) != len(dados):
        raise FalhaEtapa('Lista de empresas do Conference vazia ou ambígua. Nenhuma seleção realizada.')
    return [EmpresaConference(**dado) for dado in dados]


def acessar_conference(page, clicar, *, metricas=None):
    if getattr(page, '_conference_iniciado', False):
        raise FalhaEtapa('O acesso ao Conference já foi iniciado nesta aba.')
    page._conference_iniciado = True
    if metricas is not None:
        metricas.goto_count += 1
        metricas.evento('CONFERENCE_OPEN', etapa='CONFERENCE')
    resposta = page.goto(CONFERENCE, wait_until='domcontentloaded')
    if resposta is not None and resposta.status >= 400:
        raise FalhaEtapa(f'Conference retornou HTTP {resposta.status}. Nenhuma repetição automática.')
    login, senha = obter()
    print('[CONFERENCE] Preenchendo acesso', flush=True)
    preencher(page, page.locator(LOGIN), login, clicar)
    preencher(page, page.locator(SENHA), senha, clicar)
    del login, senha
    # O blur provocado pelo TAB dispara a seleção automática do portal.
    page.locator(SENHA).press('Tab')
    page.wait_for_function("""xpath => {
        const e=document.evaluate(xpath,document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue;
        return e && !e.disabled && e.selectedOptions.length === 1 &&
            !e.selectedOptions[0].disabled && e.value !== '' &&
            !/^(selecione|escolha)(\\s|$)/i.test(e.selectedOptions[0].textContent.trim());
    }""", arg=EMPRESAS.removeprefix('xpath='), timeout=30000)
    if metricas is not None:
        metricas.evento('CONFERENCE_SUBMITTED')
    clicar(page, page.locator(LOGAR))
    print('[CONFERENCE] Botão Logar acionado; aguardando a próxima etapa.', flush=True)
    return 'sucesso'
