"""Entrega optativa no Cilia; Conference é utilizado apenas para consultas."""
import hashlib
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from random import randint
from zoneinfo import ZoneInfo

from playwright.sync_api import Error
from cilia_consulta import FalhaEtapa
from conference_api import ConferenceAPI, ErroConference
from documentos_conference import decodificar_documento, salvar_documento, PASTA_DOCUMENTOS
from conferencia_cilia import _arquivo
from notas_conference import cadastro, documento_canonico

BASE='/html/body/div[5]/div/div[4]/div/div/div/div[3]/div[5]/div/div'
BASE_DETALHES='/html/body/div[4]/div/div[2]/div[2]/div/div/div[2]/div[2]/div/div/div/div[3]/div[5]/div/div'
RECEBEDOR='xpath='+BASE+'/div/div[2]/div/input'
DATA='xpath='+BASE+'/div/div[3]/div/input'
ANEXO='xpath='+BASE+'/div/div[4]/div/div/div'
FINALIZAR='xpath='+BASE+'/footer/button[2]/span'
FINALIZAR_DETALHES=FINALIZAR.replace(BASE, BASE_DETALHES)
MARCAR_ENTREGUE='xpath=/html/body/div[5]/div/div[4]/div/div/div/div[3]/div[1]/div[2]/span/button'
MARCAR_ENTREGUE_DETALHES='xpath=/html/body/div[4]/div/div[2]/div[2]/div/div/div[2]/div[2]/div/div/div/div[3]/div[1]/div[2]/span/button'
CALENDARIO='xpath=/html/body/div[14]/div[3]/div/div[1]/div'
CALENDARIO_DETALHES='xpath=/html/body/div[13]/div[4]/div/div[1]/div'
HORARIO_CAMPO=CALENDARIO_DETALHES+'/div[1]/span[2]/div/div/input'
HORARIO_PAINEL=CALENDARIO_DETALHES+'/div[1]/span[2]/div[2]'
INICIAR_ENTREGA='xpath='+BASE_DETALHES.split('/div[5]/div/div')[0]+'/div[1]/div[2]/button'
CONFIRMAR_INICIO='xpath='+BASE_DETALHES.replace('/div[5]/div/div','/div[4]/div/div')+'/footer/button[2]'
FECHAR_TABELA='xpath=/html/body/div[4]/div/div[2]/div[2]/div/div/div[2]/div[2]/div/div/header/button'


def iniciar_entrega(page, relatorio):
    from playwright.sync_api import TimeoutError

    if os.getenv('PERMITIR_FINALIZACAO','false').strip().lower()!='true':
        return False
    validar=getattr(page,'_validar_inicio_entrega',None)
    if relatorio.pendencias:
        raise FalhaEtapa('Não foi possível conferir as peças para iniciar a entrega: '+relatorio.pendencias[0])
    if not callable(validar):
        return False
    popup=page._popup_pecas_elemento
    fechar=_unico(page,FECHAR_TABELA,'Botão de fechar a tabela')
    botao=_unico(page,INICIAR_ENTREGA,'Botão Iniciar entrega')
    if (botao.inner_text().strip()!='Iniciar entrega'
            or not popup.evaluate('(p,b)=>p.contains(b)',botao.element_handle())):
        raise FalhaEtapa('Botão Iniciar entrega não confirmado na tabela de peças.')
    validar()
    botao.click(timeout=15000)
    confirmar=page.locator(CONFIRMAR_INICIO).filter(visible=True)
    confirmar.first.wait_for(state='visible',timeout=15000)
    if confirmar.count()!=1 or confirmar.inner_text().strip()!='Sim, iniciar entrega':
        raise FalhaEtapa('Botão Sim, iniciar entrega não confirmado.')
    validar()
    confirmar.click(timeout=15000)
    try:
        confirmar.wait_for(state='hidden',timeout=15000)
    except TimeoutError:
        raise FalhaEtapa('A confirmação de início continuou aberta; o clique não será repetido.') from None
    fechar.click(timeout=15000)
    print('[CILIA] Início da entrega enviado. Reabrindo o mesmo pedido para verificar Em transporte.',flush=True)
    return True


def selecionar_horario(page, painel, horario):
    editor=page.locator(HORARIO_CAMPO).or_(painel.get_by_placeholder('Selecione a hora',exact=True))
    if editor.filter(visible=True).count()!=1:
        raise FalhaEtapa('Campo de horário não identificado no calendário.')
    editor.filter(visible=True).click()
    seletor=page.locator(HORARIO_PAINEL).and_(page.locator('.el-time-panel')).or_(
        painel.locator('.el-time-panel')).filter(visible=True)
    seletor.first.wait_for(state='visible',timeout=5000)
    colunas=seletor.locator('.el-time-spinner__list')
    if seletor.count()!=1 or colunas.count() not in (2,3):
        raise FalhaEtapa('Colunas de horário não identificadas no calendário.')
    for i, valor in enumerate((*horario.split(':'), '00')[:colunas.count()]):
        item=colunas.nth(i).locator('.el-time-spinner__item:not(.is-disabled)').filter(
            has_text=re.compile(r'^'+valor+r'$'))
        if item.count()!=1:
            raise FalhaEtapa('Horário sorteado indisponível no calendário.')
        item.click(timeout=5000)
    _unico(seletor,'.el-time-panel__btn.confirm','Confirmação do horário').click()


def selecionar_data(page,campo,data,*,horario=None):
    """Seleciona um dia no calendário visível, sem preencher o input por script."""
    campo.click()
    from playwright.sync_api import TimeoutError
    paineis=page.locator('.el-picker-panel:visible').filter(has=page.locator('.el-date-table'))
    alternativos=page.locator(CALENDARIO_DETALHES).or_(page.locator(CALENDARIO)).filter(visible=True)
    try:
        paineis.or_(alternativos).first.wait_for(state='visible',timeout=5000)
    except TimeoutError:
        raise FalhaEtapa('Calendário não apareceu após clicar no campo de data.') from None
    if paineis.count()==0:
        paineis=alternativos
    if paineis.count()!=1:
        raise FalhaEtapa('Calendário não identificado de forma única; envie o outerHTML do calendário aberto.')
    painel=paineis
    meses=('janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro'.split(),
           'january february march april may june july august september october november december'.split())
    def periodo():
        labels=painel.locator('.el-date-picker__header-label').all_text_contents()
        texto=' '.join(labels).strip().lower()
        ano=re.findall(r'\b[12][0-9]{3}\b',texto)
        mes=[]
        for nomes in meses:
            mes.extend(i+1 for i,n in enumerate(nomes) if re.search(r'\b'+n+r'\b',texto))
        if not mes:
            # Element Plus também pode apresentar mês numérico: "2026 年 11 月".
            mes=[int(m) for m in re.findall(r'\b(1[0-2]|[1-9])\s*月',texto)]
        if len(ano)!=1 or len(set(mes))!=1:
            raise FalhaEtapa('Mês/ano do calendário não reconhecidos; envie seu outerHTML.')
        return int(ano[0]),mes[0]
    alvo=data.year*12+data.month
    for _ in range(121):
        ano,mes=periodo();atual=ano*12+mes
        if atual==alvo:break
        if abs(alvo-atual)>120:
            raise FalhaEtapa('Data fora do limite de navegação de 120 meses; entrega bloqueada.')
        anterior=alvo<atual
        padrao=r'previous month|mês anterior|mes anterior' if anterior else r'next month|próximo mês|proximo mes'
        seta=painel.get_by_role('button',name=re.compile(padrao,re.I))
        if seta.count()!=1:
            raise FalhaEtapa('Seta mensal do calendário não identificada; envie o outerHTML do calendário.')
        seta.click()
        for espera in range(30):
            if periodo()!=(ano,mes):break
            page.wait_for_timeout(100)
        else:raise FalhaEtapa('Calendário não mudou de mês; entrega bloqueada.')
    else:raise FalhaEtapa('Navegação do calendário excedeu o limite.')
    dias=painel.locator('td.available:not(.prev-month):not(.next-month):not(.disabled)').filter(
        has=page.locator('.el-date-table-cell__text',has_text=re.compile(r'^'+str(data.day)+r'$')))
    if dias.count()!=1:
        raise FalhaEtapa('Dia solicitado não está disponível de forma única no calendário.')
    dias.click()
    if horario:
        selecionar_horario(page,painel,horario)
    confirmar=painel.get_by_role('button',name=re.compile(r'^(OK|Confirmar|Confirm|确定)$',re.I)).filter(visible=True)
    if confirmar.count()==1 and confirmar.is_visible():
        confirmar.click()
    aceitos={data.isoformat(),data.strftime('%d/%m/%Y')}
    for _ in range(30):
        valor=campo.input_value()
        if horario:
            if any(valor in (f'{v} {horario}', f'{v} {horario}:00') for v in aceitos):
                return valor
        elif valor in aceitos or any(valor.startswith(v+' ') and re.fullmatch(r'\d{2}:\d{2}(:\d{2})?',valor[len(v)+1:]) for v in aceitos):
            return valor
        page.wait_for_timeout(100)
    raise FalhaEtapa('O portal não confirmou a data e o horário selecionados; entrega não finalizada.')


def habilitada():
    return ('--finalizar-entrega' in sys.argv[1:] and '--via-fretes' not in sys.argv[1:]
            and '--somente-api' not in sys.argv[1:])


def obter_comprovante(nota, *, api=None, pasta=PASTA_DOCUMENTOS):
    if not os.getenv('CONFERENCE_API_TOKEN','').strip():
        raise FalhaEtapa('Configure CONFERENCE_API_TOKEN para consultar o comprovante.')
    api=api or ConferenceAPI()
    empresas=cadastro(api.consultar_empresas(),empresas=True)
    cnpj=documento_canonico(nota.cnpj_empresa)
    mesmas=[e for e in empresas.values() if documento_canonico(e['cnpj'])==cnpj]
    if not cnpj or len(mesmas)!=1:
        raise FalhaEtapa('Empresa Conference não identificada por CNPJ único do emitente; comprovante não consultado.')
    empresa=mesmas[0]['codigo']
    dados=api.consultar_comprovante_entrega(empresa,nota.numero,nota.serie)
    if dados is None or dados == [] or (isinstance(dados, str) and not dados.strip()):
        nota.caminho_comprovante=None
        nota.origens.pop('comprovante_consulta', None)
        return None
    conteudo=decodificar_documento(dados)
    caminho=salvar_documento(conteudo,'comprovante',pasta)
    nota.codigo_empresa_conference=empresa
    nota.caminho_comprovante=caminho
    nota.origens['comprovante_consulta']={'empresa':empresa,'nota':nota.numero,'serie':nota.serie,
                                        'sha256':hashlib.sha256(conteudo).hexdigest()}
    return caminho


def solicitar_recebimento(entrada):
    nome=entrada('Nome de quem assinou e recebeu a entrega: ').strip()
    if not nome or len(nome)>150 or any(not c.isprintable() for c in nome):
        raise FalhaEtapa('Nome do recebedor vazio ou inválido; entrega não finalizada.')
    texto=entrada('Data da entrega (DD/MM/AAAA): ').strip()
    try:
        if not re.fullmatch(r'[0-9]{2}/[0-9]{2}/[0-9]{4}',texto):
            raise ValueError()
        data=datetime.strptime(texto,'%d/%m/%Y').date()
    except ValueError:
        raise FalhaEtapa('Data inválida; informe DD/MM/AAAA. Entrega não finalizada.') from None
    return nome,data


def sortear_horario_entrega(data, agora):
    if data > agora.date():
        raise FalhaEtapa('A data da entrega está no futuro. Informe a data em que o comprovante foi assinado.')
    inicio = 8 * 60
    fim = agora.hour * 60 + agora.minute - 1 if data == agora.date() else 18 * 60
    if fim < inicio:
        raise FalhaEtapa('Para uma entrega de hoje, ainda não há horário válido a partir das 08h00.')
    hora, minuto = divmod(randint(inicio, fim), 60)
    return f'{hora:02d}:{minuto:02d}'


def _unico(raiz,seletor,campo):
    alvo=raiz.locator(seletor).filter(visible=True)
    if alvo.count()!=1:
        raise FalhaEtapa(f'{campo} não identificado de forma única na confirmação de entrega.')
    return alvo


def executar(page,nota,relatorio,*,entrada=input,api=None,pasta=PASTA_DOCUMENTOS):
    try:
        return _executar(page, nota, relatorio, entrada=entrada, api=api, pasta=pasta)
    except (Error, RuntimeError, OSError) as erro:
        if not getattr(erro, 'etapa', None):
            erro.etapa = page._etapa_entrega
        raise
    finally:
        vars(page).pop('_etapa_entrega', None)


def _executar(page, nota, relatorio, *, entrada, api, pasta):
    page._etapa_entrega = 'validar peças selecionadas para entrega'
    if not habilitada():
        raise FalhaEtapa('Preparação da entrega exige --finalizar-entrega no fluxo direto NBS.')
    if os.getenv('PERMITIR_FINALIZACAO','false').strip().lower() not in {'true','false','0'}:
        raise FalhaEtapa('PERMITIR_FINALIZACAO deve ser true ou false.')
    validar=getattr(page,'_validar_entrega_conferida',None)
    if not callable(validar) or relatorio.pendencias or not relatorio.leitura_completa:
        raise FalhaEtapa('Todos os itens da NF devem estar conferidos e selecionados, sem pendências.')
    if getattr(page,'_entrega_enviada',False):
        raise FalhaEtapa('Confirmação já enviada nesta sessão; não será repetida.')
    validar()
    page._etapa_entrega = 'buscar comprovante no Conference'
    try:
        caminho=obter_comprovante(nota,api=api,pasta=pasta)
    except ErroConference as erro:
        raise FalhaEtapa('Comprovante não obtido: '+str(erro)) from None
    # Preserva os documentos exatos ao longo da entrada manual e do upload.
    hashes={Path(p):hashlib.sha256(_arquivo(p)).hexdigest()
            for p in (nota.caminho_xml,nota.caminho_pdf)}
    if caminho is not None:
        hashes[Path(caminho)] = nota.origens['comprovante_consulta']['sha256']
    if any(hashes[Path(p)]!=nota.origens.get(chave) for p,chave in
           ((nota.caminho_xml,'sha256_xml'),(nota.caminho_pdf,'sha256_pdf'))):
        raise FalhaEtapa('XML/PDF divergiram dos documentos da consulta; entrega bloqueada.')
    validar()
    page._etapa_entrega = 'abrir formulário com o botão Marcar como entregue'
    popup=page._popup_pecas_elemento
    botoes=page.locator(MARCAR_ENTREGUE_DETALHES).or_(page.locator(MARCAR_ENTREGUE))
    if not any(botoes.nth(i).is_visible() for i in range(botoes.count())):
        botoes=page.get_by_role('button',name='Marcar como entregue',exact=True)
    visiveis=[botoes.nth(i) for i in range(botoes.count()) if botoes.nth(i).is_visible()]
    if len(visiveis)!=1 or not popup.evaluate('(p,b)=>p.contains(b)',visiveis[0].element_handle()):
        raise FalhaEtapa('Botão Marcar como entregue não confirmado no pedido.')
    if visiveis[0].inner_text().strip()!='Marcar como entregue':
        raise FalhaEtapa('O XPath de Marcar como entregue aponta para outra ação; clique bloqueado.')
    visiveis[0].click()  # Abre confirmação; não confirma a entrega.
    from playwright.sync_api import TimeoutError
    recebedores=page.locator('xpath='+BASE_DETALHES+'/div/div[2]/div/input').or_(
        page.locator(RECEBEDOR)).filter(visible=True)
    try:
        recebedores.first.wait_for(state='visible',timeout=15000)
    except TimeoutError:
        raise FalhaEtapa('Campo do recebedor não apareceu após clicar em Marcar como entregue.') from None
    if recebedores.count()!=1:
        raise FalhaEtapa('Campo do recebedor não identificado de forma única na confirmação de entrega.')
    recebedor=recebedores
    modal=recebedor.locator('xpath=../../../..')
    campo_data=_unico(modal,'xpath=./div/div[3]/div/input','Campo de data')
    upload=_unico(modal,'xpath=./div/div[4]/div/div/div','Área de comprovante')
    page._etapa_entrega = 'preencher recebedor, data e horário da entrega'
    nome,data=solicitar_recebimento(entrada)
    horario = sortear_horario_entrega(data, datetime.now(ZoneInfo('America/Sao_Paulo')))
    recebedor.fill(nome)
    valor=selecionar_data(page,campo_data,data,horario=horario)
    print(f'[CILIA] Data e horário selecionados: {valor}.')
    if caminho is None:
        print('[CONFERENCE] NF sem comprovante de entrega. O formul?rio seguir? sem anexo.')
    else:
        page._etapa_entrega = 'anexar comprovante no Cilia'
        upload=_unico(modal,'xpath=./div/div[4]/div/div/div','?rea de comprovante')
        if not modal.evaluate('(m,u)=>m.contains(u)',upload.element_handle()):
            raise FalhaEtapa('Área de comprovante fora da confirmação de entrega.')
        anexos = modal.locator('.el-upload-list__item').filter(visible=True)
        lista_vazia = anexos.count() == 0
        try:
            with page.expect_file_chooser(timeout=10000) as escolha:
                upload.click()
            seletor_arquivo = escolha.value
            seletor_arquivo.set_files(str(caminho))
        except TimeoutError:
            raise FalhaEtapa('Clique na área de comprovante não abriu o seletor de arquivo; envie o outerHTML dessa área.') from None
        # O modo de imagens pode renderizar somente uma miniatura no item concluído.
        concluidos = anexos.and_(modal.locator('.is-success'))
        por_nome = anexos.filter(has_text=caminho.name).or_(
            anexos.filter(has=page.get_by_title(caminho.name, exact=True))).or_(
            anexos.and_(modal.get_by_title(caminho.name, exact=True)))
        sucesso = concluidos.and_(por_nome)
        if lista_vazia and caminho.suffix.lower() in {'.jpg', '.jpeg', '.png'}:
            sucesso = sucesso.or_(concluidos.filter(
                has=page.locator('img.el-upload-list__item-thumbnail[src]')))
        # No envio junto com o formulário, o anexo fica pronto com o nome do arquivo.
        preparado = por_nome.and_(modal.locator('.is-ready'))
        nome_no_formulario = modal.get_by_text(caminho.name, exact=True).or_(
            modal.get_by_title(caminho.name, exact=True)).filter(visible=True)
        anexo = sucesso.or_(preparado)
        try:
            anexo.first.wait_for(state='visible',timeout=30000)
        except TimeoutError:
            # Alguns formulários mostram o nome diretamente, fora da lista do Element Plus.
            arquivo_no_campo = seletor_arquivo.element.evaluate('''(e, esperado) =>
                e.isConnected && e.files?.length === 1 &&
                e.files[0].name === esperado.nome && e.files[0].size === esperado.tamanho''',
                {'nome': caminho.name, 'tamanho': caminho.stat().st_size})
            if anexos.count() or nome_no_formulario.count() != 1 or not arquivo_no_campo:
                raise FalhaEtapa('O portal não confirmou o upload do comprovante; entrega não finalizada. '
                                 f'Anexos visíveis: {anexos.count()}, concluídos: {concluidos.count()}, '
                                 f'prontos com o nome do arquivo: {preparado.count()}.') from None
            anexo = nome_no_formulario
        if anexo.count()!=1 or (lista_vazia and anexos.count()>1):
            raise FalhaEtapa('Comprovante não reconhecido de forma única.')
        print('[CILIA] Comprovante reconhecido no formulário.')
    if recebedor.input_value()!=nome or campo_data.input_value()!=valor:
        raise FalhaEtapa('Nome ou data não preservados pelo portal; entrega não finalizada.')
    if any(hashlib.sha256(_arquivo(p)).hexdigest()!=h for p,h in hashes.items()):
        raise FalhaEtapa('Documento alterado após a conferência; entrega não finalizada.')
    page._etapa_entrega = 'localizar e clicar em Sim, finalizar entrega'
    texto_botao = re.compile(r'^\s*Sim,\s*finalizar\s+entrega\s*$', re.I)
    legenda = modal.locator('button span').filter(has_text=texto_botao, visible=True)
    caminho_legenda = page.locator(FINALIZAR_DETALHES).or_(page.locator(FINALIZAR))
    legenda_xpath = legenda.and_(caminho_legenda)
    if legenda_xpath.count():
        legenda = legenda_xpath
    if legenda.count()!=1:
        if legenda.count() == 0 and caminho_legenda.filter(visible=True).count():
            raise FalhaEtapa('O XPath da confirmação aponta para outro botão. Esperado: Sim, finalizar entrega.')
        raise FalhaEtapa('Botão Sim, finalizar entrega não identificado de forma única na confirmação.')
    botao = legenda.locator('xpath=ancestor::button[1]')
    if not modal.evaluate('(m,b)=>m.contains(b)',botao.element_handle()):
        raise FalhaEtapa('Botão fora da confirmação de entrega.')
    # A permissão controla somente o clique irreversível, inclusive se tiver
    # sido revogada enquanto o usuário informava os dados pelo terminal.
    if os.getenv('PERMITIR_FINALIZACAO','false').strip().lower()!='true':
        print('[CILIA] Formul?rio de entrega preenchido. PERMITIR_FINALIZACAO=false: '
              'botão Sim, finalizar entrega não clicado. Janela preservada para revisão.')
        return 'entrega_preparada'
    print('[CILIA] Clicando em Sim, finalizar entrega.', flush=True)
    page._entrega_enviada=True  # Antes do clique: falha/timeout nunca autoriza retry.
    nota.origens['entrega_confirmacao_enviada']=True
    try:
        legenda.click(timeout=15000)
    except TimeoutError:
        raise FalhaEtapa('O clique em Sim, finalizar entrega não foi confirmado pelo navegador.') from None
    page._etapa_entrega = 'aguardar confirmação da entrega no Cilia'
    try:
        modal.wait_for(state='hidden', timeout=15000)
    except TimeoutError:
        raise FalhaEtapa('A confirmação continuou aberta após o envio; a nota não foi checada no Conference.') from None
    print('[CILIA] O portal fechou a confirmação após o envio da entrega.')
    return 'entrega_enviada'
