"""Compara valores líquidos PDF/Cilia; seleciona caixas e para sem entrega."""
import hashlib
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO

from playwright.sync_api import Error
from cilia_consulta import FalhaEtapa, SeletoresCilia, _popup_com_tabela, _tabelas_pecas, _visiveis, identificar_resultado, _conteineres_pecas
from conferencia_cilia import PENDENCIAS, RelatorioConferencia, _arquivo, _produtos_do_xml, validar_finalizacao_bloqueada
from conferencia_pecas import decimal_brasileiro
from notas_conference import normalizar_nome, numero_canonico
from tooltip_nota_cilia import ler_nota_da_linha
from selecao_codigos_pdf import CODIGO, DESCRICAO, MARCADOR


@dataclass(frozen=True)
class ValorPDF:
    pagina: int
    linha: int
    descricao: str
    liquido: Decimal
    codigo: str = ''


def normalizar_codigo(codigo):
    """Preserva zeros/letras, remove separadores e não confunde O/0 ou I/1."""
    return re.sub(r'[^A-Za-z0-9]','',str(codigo or '')).upper()


def _moeda(texto):
    valor = decimal_brasileiro(texto, monetario=True)
    if not valor.is_finite() or valor < 0 or valor != valor.quantize(Decimal('0.01')):
        raise ValueError('Valor monetário inválido.')
    return valor.quantize(Decimal('0.01'))


def _dinheiro(valor):
    return 'R$ '+f'{valor:.2f}'.replace('.',',')


def coluna_preco(tabela,conteiner):
    """Cabeçalhos podem estar em outra table dentro do mesmo componente."""
    raiz=tabela.locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," el-table ")][1]')
    if raiz.count()!=1:
        raiz=conteiner
    cabecalhos=raiz.locator('thead tr')
    indices=set()
    diagnostico=[]
    for tr in cabecalhos.all():
        nomes=tr.locator('th,td').evaluate_all('''cs=>cs.map(c=>{
            const n=c.cloneNode(true);n.querySelectorAll('i,svg,[aria-hidden="true"],button,input').forEach(e=>e.remove());
            return (n.textContent||'').trim();})''')
        nomes=[normalizar_nome(n) for n in nomes]
        diagnostico.extend(nomes)
        # Relaciona o cabeçalho à estrutura de código/item fornecida pelo usuário.
        if len(nomes)<5 or not nomes[3].startswith('codigo') or nomes[4] not in {'item','peca','descricao'}:
            continue
        for i,nome in enumerate(nomes,1):
            if nome in {'preco','preco liquido','valor liquido','valor total','total liquido'}:
                indices.add(i)
    if len(indices)!=1:
        rotulos=', '.join(re.sub(r'[^a-z0-9 /]','',n)[:45] for n in diagnostico[:12]) or 'nenhum'
        raise FalhaEtapa('Coluna Preço/valor líquido não identificada de forma única. '
                         f'Cabeçalhos lidos: {rotulos}. Envie o outerHTML do cabeçalho e de uma linha tr.')
    return f'xpath=./td[{indices.pop()}]'


def extrair_valores_pdf(nota, produtos):
    """Coluna identificada por cabeçalho, validada contra vProd-vDesc do XML."""
    from pypdf import PdfReader
    conteudo = _arquivo(nota.caminho_pdf)
    if hashlib.sha256(conteudo).hexdigest() != nota.origens.get('sha256_pdf'):
        raise FalhaEtapa('PDF sem integridade confirmada; nenhuma seleção.')
    leitor = PdfReader(BytesIO(conteudo))
    if len(leitor.pages) > 200:
        raise FalhaEtapa('PDF excede o limite de páginas.')
    valores = []
    for numero, pagina in enumerate(leitor.pages,1):
        texto = pagina.extract_text(extraction_mode='layout') or ''
        inicio = re.search(r'DADOS\s+DOS?\s+PRODUTOS?(?:\s*/\s*SERVI[ÇC]OS?)?', texto,re.I)
        if not inicio:
            continue
        trecho = texto[inicio.end():]
        fim = re.search(r'C[ÁA]LCULO\s+DO\s+ISSQN|DADOS\s+ADICIONAIS|INFORMA[ÇC][ÕO]ES\s+COMPLEMENTARES|RESERVADO\s+AO\s+FISCO',trecho,re.I)
        linhas = (trecho[:fim.start()] if fim else trecho).splitlines()
        coluna = quantidade = codigo_coluna = None
        for indice, linha in enumerate(linhas,1):
            cabecalhos = list(re.finditer(r'\b(?:Vlr\.?|Valor|V\.)\s*(?:L[íi]quido|Total)\b',linha,re.I))
            qtd = re.search(r'\b(?:Qtde|Qtd\.?|Quantidade|Quant\.?)\b',linha,re.I)
            if cabecalhos and qtd:
                if len(cabecalhos) != 1:
                    raise FalhaEtapa('Mais de uma coluna de total/líquido no PDF; base de comparação ambígua.')
                def limites(match):
                    proximo = re.search(r'\S',linha[match.end():])
                    return match.start(), match.end()+proximo.start() if proximo else None
                coluna, quantidade = limites(cabecalhos[0]), limites(qtd)
                cod=re.search(r'\bC[ÓO]D(?:IGO)?\.?',linha,re.I)
                desc=re.search(r'\bDESCRI[ÇC][ÃA]O\b',linha,re.I)
                if not cod or not desc or not cod.start()<desc.start()<qtd.start():
                    raise FalhaEtapa('Colunas de código/descrição do PDF não identificadas; nenhuma seleção.')
                codigo_coluna=(0 if not linha[:cod.start()].strip() else cod.start(),desc.start())
                continue
            if coluna is None:
                continue
            valor_texto = linha[coluna[0]:coluna[1]].strip()
            qtd_texto = linha[quantidade[0]:quantidade[1]].strip()
            if not valor_texto or not qtd_texto or not linha[:quantidade[0]].strip():
                continue
            if not re.fullmatch(r'[0-9][0-9.]*(?:,[0-9]+)?',qtd_texto):
                continue
            if not re.fullmatch(r'(?:R\$\s*)?[0-9][0-9.]*,[0-9]{2}',valor_texto):
                continue
            inicio_codigo, inicio_descricao = codigo_coluna
            trecho_codigo = linha[inicio_codigo:inicio_descricao]
            # A descrição pode começar um caractere antes do cabeçalho no
            # texto extraído. O espaço entre as colunas delimita o código.
            separadores = list(re.finditer(r'\S( {2,})', trecho_codigo))
            if separadores:
                separador = separadores[-1]
                trecho_codigo = trecho_codigo[:separador.start(1)]
                inicio_descricao = inicio_codigo + separador.end(1)
            codigo=normalizar_codigo(trecho_codigo)
            if not codigo:
                raise FalhaEtapa('Código vazio na linha de produto do PDF; nenhuma seleção.')
            valores.append(ValorPDF(numero,indice,linha[inicio_descricao:quantidade[0]].strip(),_moeda(valor_texto),codigo))
    if not valores or len(valores) != len(produtos):
        raise FalhaEtapa('Leitura de todos os valores dos itens do PDF não comprovada; nenhuma seleção.')
    esperados = []
    for produto in produtos:
        if produto.valor_total is None:
            raise FalhaEtapa('XML sem valor total do item para validar a base líquida do PDF.')
        desconto = produto.desconto or Decimal('0')
        if desconto < 0:
            raise FalhaEtapa('Desconto negativo no XML; base líquida inválida.')
        liquido = produto.valor_total - desconto
        if liquido < 0 or liquido != liquido.quantize(Decimal('0.01')):
            raise FalhaEtapa('Valor líquido inválido no XML.')
        codigo=normalizar_codigo(produto.codigo)
        if not codigo:
            raise FalhaEtapa('XML sem código de produto válido.')
        esperados.append((codigo,liquido.quantize(Decimal('0.01'))))
    if Counter((v.codigo,v.liquido) for v in valores) != Counter(esperados):
        raise FalhaEtapa('Códigos/valores do PDF não correspondem aos itens e a vProd menos desconto do XML; base líquida não comprovada.')
    return valores


def comparar_e_selecionar_valores(page, nota, *, seletores=None, extrair_pdf=extrair_valores_pdf,
                                  permitir_entrega=False, exigir_nf_completa=False, iniciar_entrega=False,
                                  chaves_alvo=None):
    validar_finalizacao_bloqueada(permitir_entrega=permitir_entrega)
    page._validar_entrega_conferida=None
    page._validar_inicio_entrega=None
    r = RelatorioConferencia(status=PENDENCIAS)
    page._relatorio_conferencia = r
    r.avisos.append('Associação por NF do selo, código normalizado e valor líquido exato.')
    print('\nCOMPARAÇÃO POR CÓDIGO NORMALIZADO E VALOR LÍQUIDO — PDF × CILIA',flush=True)
    try:
        if not nota.origens.get('empresa_cilia') or not nota.origens.get('nbs_documento_validado'):
            raise FalhaEtapa('Empresa ou documento NBS não confirmado.')
        registro = getattr(page,'_processo_cilia_confirmado',None)
        if not isinstance(registro,dict):
            raise FalhaEtapa('Processo Cilia não confirmado.')
        identificar_resultado([registro],nota.placa,nota)
        seletores = seletores or SeletoresCilia.do_ambiente()

        def contexto():
            popups = _popup_com_tabela(page,seletores)
            if len(popups)!=1 or not popups[0].evaluate('(p,e)=>p===e',getattr(page,'_popup_pecas_elemento',None)):
                raise FalhaEtapa('Pop-up do processo mudou; seleção interrompida.')
            popup=popups[0]
            tabelas=_tabelas_pecas(popup,seletores)
            if len(tabelas)!=1 or not tabelas[0].evaluate('(t,e)=>t===e',getattr(page,'_tabela_pecas_elemento',None)):
                raise FalhaEtapa('Tabela do processo mudou; seleção interrompida.')
            conts=_conteineres_pecas(popup,seletores)
            if len(conts)>1:
                raise FalhaEtapa('Contêiner de peças ambíguo.')
            cont=conts[0] if conts else popup
            if not popup.evaluate('(p,c)=>p===c||p.contains(c)',cont.element_handle()) or not cont.evaluate('(c,t)=>c.contains(t)',tabelas[0].element_handle()):
                raise FalhaEtapa('Tabela fora do contêiner confirmado.')
            return popup,tabelas[0],cont

        def linhas(tabela):
            todas=tabela.locator('xpath=./tbody/tr')
            # Linhas expandidas de detalhes não são itens adicionais.
            return [todas.nth(i) for i in range(todas.count()) if todas.nth(i).locator(MARCADOR).count()==1]

        popup,tabela,cont=contexto()
        print('[CILIA] Lendo contador e todas as linhas da tabela.',flush=True)
        rotulo_status = (r'Nota Fiscal Anexada|(?:Peças\s+)?(?:Enviando\s+(?:(?:sem|com|em)\s+atraso|atrasad[oa]s?)'
                         r'|Em\s+transporte(?:\s+(?:sem|com|em)\s+atraso)?)')
        totais=popup.evaluate(r'''(p, rotulo)=>{
            const visivel=e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
            const status = new RegExp('^(?:' + rotulo + ')$', 'i');
            const contador = new RegExp('^(?:' + rotulo + ')\\s*(\\d+)$', 'i');
            const badges=[...p.querySelectorAll('.orders-status-select__badge')].filter(e=>visivel(e) &&
                status.test(
                    e.closest('.orders-status-select')?.querySelector('.el-select__placeholder')?.textContent.trim()||'') &&
                /^\d+$/.test(e.textContent.trim())).map(e=>Number(e.textContent.trim()));
            return [...new Set([...badges,...[...p.querySelectorAll('button,a,span,[role=button]')]
            .filter(e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden')
            .map(e=>(e.textContent||'').replace(/\s+/g,' ').trim().match(contador))
            .filter(Boolean).map(m=>Number(m[1]))])];}''', rotulo_status)
        sem_contador=(not totais and len(_visiveis(popup.locator('.el-select__placeholder > span').filter(
            has_text=re.compile(rf'^(?:{rotulo_status})$',re.I))))==1)
        if not sem_contador and (len(totais)!=1 or totais[0]<1):
            raise FalhaEtapa('Total de itens do portal não identificado de forma única; leitura completa não comprovada. '
                             'Envie o outerHTML do botão de status acima da tabela, incluindo o contador.')
        esperado=None if sem_contador else totais[0]
        print('[CILIA] Status sem contador: verificando rolagem e estabilidade de todas as linhas.'
              if sem_contador else f'[CILIA] Total informado pelo portal: {esperado}.',flush=True)
        if sem_contador and _visiveis(popup.locator('.el-pagination, [role="navigation"], [aria-rowcount]')):
            raise FalhaEtapa('Tabela sem contador com paginação/contagem adicional; leitura completa não comprovada.')
        # Lê inclusive linhas fora da área visível. Rolagem pode carregar novas linhas.
        sem_progresso=0
        limite=time.monotonic()+seletores.timeout_popup_ms/1000
        vistas=[]
        estavel_desde=time.monotonic()
        assinatura_anterior=None
        comprovada=False
        for tentativa in range(100):
            popup,tabela,cont=contexto()
            atuais=linhas(tabela)
            if esperado is not None and len(atuais)==esperado:
                break
            if esperado is not None and len(atuais)>esperado:
                raise FalhaEtapa('Mais linhas que o total informado pelo portal.')
            if sem_contador:
                for fixa,texto in vistas:
                    if not any(l.evaluate('(e,f)=>e===f',fixa) and l.inner_text()==texto for l in atuais):
                        raise FalhaEtapa('Rolagem substituiu linhas (virtualização); nenhuma seleção sem leitura completa.')
                vistas=[(l.element_handle(),l.inner_text()) for l in atuais]
                assinatura=tuple(l.inner_text() for l in atuais)
                if assinatura!=assinatura_anterior:
                    assinatura_anterior=assinatura;estavel_desde=time.monotonic()
            rolagem=cont.evaluate('''c=>{let mudou=false,rolavel=false;for(const e of [c,...c.querySelectorAll('*')]){
                if(e.scrollHeight>e.clientHeight+2 && ['auto','scroll'].includes(getComputedStyle(e).overflowY)){
                    rolavel=true;
                    const antes=e.scrollTop;e.scrollTop=Math.min(e.scrollHeight-e.clientHeight,e.scrollTop+Math.max(100,e.clientHeight*.8));
                    mudou=mudou || e.scrollTop!==antes;}}return {mudou,rolavel};}''')
            page.wait_for_timeout(200)
            novos=linhas(contexto()[1])
            if sem_contador and any(not any(l.evaluate('(e,f)=>e===f',fixa) and l.inner_text()==texto
                    for l in novos) for fixa,texto in vistas):
                raise FalhaEtapa('Rolagem alterou/substituiu peças; possível virtualização, nenhuma seleção.')
            if (sem_contador and atuais and len(novos)==len(atuais) and not rolagem['mudou']
                    and (time.monotonic()-estavel_desde)*1000>=seletores.estabilidade_resultados_ms):
                comprovada=True
                break
            sem_progresso=sem_progresso+1 if len(novos)==len(atuais) and not rolagem['mudou'] else 0
            if time.monotonic()>=limite or (not sem_contador and sem_progresso>=5 and not rolagem['rolavel']):
                break
        popup,tabela,cont=contexto()
        if sem_contador and _visiveis(popup.locator('.el-pagination, [role="navigation"], [aria-rowcount]')):
            raise FalhaEtapa('Paginação/contagem adicional detectada após rolar; nenhuma seleção.')
        atuais=linhas(tabela)
        r.total_cilia=len(atuais)
        print(f'[CILIA] Linhas de peças localizadas: {len(atuais)}.',flush=True)
        try:
            coluna=coluna_preco(tabela,cont)
        except FalhaEtapa:
            for i,l in enumerate(atuais,1):
                c=l.locator(CODIGO);d=l.locator(DESCRICAO)
                codigo=normalizar_codigo(c.inner_text()) if c.count()==1 else 'não identificado'
                descricao=d.inner_text().strip() if d.count()==1 else 'não identificada'
                print(f'Linha {i}: código={codigo}; item={descricao}; preço não validado — não selecionar.')
            raise

        def ler(linha):
            celula=linha.locator(coluna)
            if celula.count()!=1:
                raise FalhaEtapa('Preço não identificado na linha.')
            preco=_moeda(celula.inner_text().strip())
            def opcional(seletor):
                campo=linha.locator(seletor)
                return campo.inner_text().strip() if campo.count()==1 else ''
            return normalizar_codigo(opcional(CODIGO)),opcional(DESCRICAO),preco

        snapshot=[(*ler(l),l.element_handle()) for l in atuais]
        r.total_cilia=len(snapshot)
        print('PEÇAS LIDAS NO CILIA')
        for i,(codigo,desc,preco,_) in enumerate(snapshot,1):
            print(f'Linha {i}: {codigo} | {desc} | líquido={_dinheiro(preco)}')
        if (esperado is not None and len(snapshot)!=esperado) or (sem_contador and not comprovada):
            raise FalhaEtapa('Rolagem não comprovou todas as linhas (possível paginação/virtualização); nenhuma seleção.')
        r.leitura_completa=True
        produtos=_produtos_do_xml(nota,r)
        if produtos is None:
            raise FalhaEtapa('XML não validado; nenhuma seleção.')
        try:
            valores=extrair_pdf(nota,produtos)
        except FalhaEtapa:
            raise
        except Exception:
            raise FalhaEtapa('Não foi possível ler a coluna de valores líquidos do PDF; nenhuma seleção.') from None
        if chaves_alvo is not None:
            valores = [v for v in valores if (normalizar_codigo(v.codigo), v.liquido) in chaves_alvo]
            if len(valores) != len(chaves_alvo):
                raise FalhaEtapa('O grupo de peças do status não é único no PDF.')
        r.documentos['PDF']=True
        r.total_nf=len(valores)
        print('ITENS E VALORES LÍQUIDOS DO PDF')
        for v in valores:
            print(f'PDF página {v.pagina}, linha {v.linha}: {normalizar_codigo(v.codigo)} | {v.descricao} | líquido={_dinheiro(v.liquido)}')
        contagem_pdf=Counter((normalizar_codigo(v.codigo),v.liquido) for v in valores)
        codigos_pdf=Counter(normalizar_codigo(v.codigo) for v in valores)
        if not valores or '' in codigos_pdf:
            raise FalhaEtapa('Código de produto não lido no PDF; nenhuma seleção.')
        alvo_nf=numero_canonico(nota.numero)
        nfs=[]
        print('VERIFICAÇÃO DA NF DOS SELOS VERDES — todas as linhas')
        for indice,(_,_,preco,fixa) in enumerate(snapshot):
            atuais=linhas(contexto()[1])
            if len(atuais)!=len(snapshot) or not atuais[indice].evaluate('(r,e)=>r===e',fixa):
                raise FalhaEtapa('Tabela mudou durante a leitura das NFs; nenhuma seleção.')
            try:
                leitura=ler_nota_da_linha(page,atuais[indice])
                contexto()
                # O valor do tooltip pode ser o total da NF. O preço da peça
                # vem exclusivamente da linha da tabela e é comparado ao PDF.
                nfs.append(leitura.numero)
                print(f'Linha {indice+1}: NF do selo={leitura.numero}; mesma NF informada: {"SIM" if leitura.numero==alvo_nf else "NÃO"}.')
            except (FalhaEtapa,Error) as erro:
                nfs.append(None)
                motivo = str(erro) if isinstance(erro, FalhaEtapa) else type(erro).__name__
                print(f'Linha {indice+1}: NF do selo não confirmada. {motivo}')
        # NFs comprovadamente diferentes não tornam ambíguos os valores da NF
        # informada; linhas de NF desconhecida ainda bloqueiam esse mesmo valor.
        contagem_cilia=Counter((snapshot[i][0],snapshot[i][2]) for i,nf in enumerate(nfs) if nf is None or nf==alvo_nf)
        codigos_cilia=Counter(snapshot[i][0] for i,nf in enumerate(nfs) if nf is None or nf==alvo_nf)
        linhas_nf={i for i,nf in enumerate(nfs) if nf==alvo_nf}
        elegiveis={i for i in linhas_nf if snapshot[i][0]
                   and contagem_pdf[(snapshot[i][0],snapshot[i][2])]==1
                   and contagem_cilia[(snapshot[i][0],snapshot[i][2])]==1
                   and codigos_pdf[snapshot[i][0]]==1 and codigos_cilia[snapshot[i][0]]==1}
        nf_completa=len(elegiveis)==len(valores) and (
            chaves_alvo is not None or (None not in nfs and elegiveis==linhas_nf))
        r.nf_completa=nf_completa
        if exigir_nf_completa and not nf_completa:
            raise FalhaEtapa(f'Pedido contém {len(elegiveis)} de {len(valores)} itens identificados da NF, '
                             'ou possui linhas sem identificação segura. Nenhum checkbox foi marcado.')
        habilitada=os.getenv('CILIA_MARCAR_CONFERIDAS','true').strip().lower()!='false'
        for indice,(codigo,desc,preco,fixa) in enumerate(snapshot):
            rotulo=f'Linha {indice+1} ({codigo or desc or "sem código"}), {_dinheiro(preco)}'
            if nfs[indice]!=alvo_nf:
                motivo = 'NF do selo não lida' if nfs[indice] is None else f'NF do selo {nfs[indice]} difere de {alvo_nf}'
                print(f'[COMPARAÇÃO] {rotulo}: {motivo} — não marcado.')
                continue
            chave=(codigo,preco)
            if not codigo or contagem_pdf[chave]==0:
                print(f'[COMPARAÇÃO] {rotulo}: código e valor não correspondem ao mesmo item do PDF — não marcado.')
                continue
            if (contagem_pdf[chave]!=1 or contagem_cilia[chave]!=1
                    or codigos_pdf[codigo]!=1 or codigos_cilia[codigo]!=1):
                print(f'[COMPARAÇÃO] {rotulo}: código normalizado repetido/ambíguo — não marcado.')
                continue
            print(f'[COMPARAÇÃO] {rotulo}: CÓDIGO NORMALIZADO E VALOR LÍQUIDO IGUAIS.')
            if not habilitada:
                print('  Prévia: seleção desativada por CILIA_MARCAR_CONFERIDAS=false.')
                continue
            atuais=linhas(contexto()[1])
            if len(atuais)!=len(snapshot):
                raise FalhaEtapa('Quantidade de linhas mudou antes da seleção.')
            for pos,esperada in enumerate(snapshot):
                if not atuais[pos].evaluate('(r,e)=>r===e',esperada[3]) or ler(atuais[pos])!=esperada[:3]:
                    raise FalhaEtapa('Linha, valor ou ordem mudou; seleção interrompida sem repetir.')
            linha=atuais[indice]
            caixa=linha.locator('xpath=./td[1]').locator('input[type=checkbox]')
            marcador=linha.locator(MARCADOR)
            if caixa.count()!=1 or marcador.count()!=1:
                raise FalhaEtapa('Checkbox/marcador não identificado de forma única nesta linha.')
            controle,alvo=caixa.element_handle(),marcador.element_handle()
            if not alvo.evaluate('''(s,c)=>{const l=s.closest('label');return !!l&&(l.contains(c)||(l.htmlFor&&l.htmlFor===c.id));}''',controle):
                raise FalhaEtapa('Marcador não associado ao checkbox da peça.')
            if controle.is_checked():
                print('  Já marcado; preservado.')
                continue
            alvo.click()  # Clica somente no marcador da linha; nunca em entrega/finalização.
            contexto()
            if not controle.evaluate('e=>e.isConnected') or not controle.is_checked():
                raise FalhaEtapa('Marcação não confirmada; nenhum segundo clique será feito.')
            r.selecionadas.append(f'linha:{indice+1}')
            print('  Checkbox marcado por igualdade exata em centavos.')
        # Só disponibiliza entrega quando todos os itens da NF têm uma linha única,
        # sem seleções extras (inclusive seleções manuais anteriores).
        if permitir_entrega and habilitada and (nf_completa or (iniciar_entrega and elegiveis)):
            def validar_entrega(*, hover=False):
                atuais=linhas(contexto()[1])
                if len(atuais)!=len(snapshot):
                    raise FalhaEtapa('Tabela mudou antes da entrega.')
                for i,(codigo,desc,preco,fixa) in enumerate(snapshot):
                    l=atuais[i]
                    if not l.evaluate('(r,e)=>r===e',fixa) or ler(l)!=(codigo,desc,preco):
                        raise FalhaEtapa('Peça/valor mudou antes da entrega.')
                    caixas=l.locator('xpath=./td[1]').locator('input[type=checkbox]')
                    if caixas.count()!=1 or caixas.is_checked()!=(i in elegiveis):
                        raise FalhaEtapa('Seleção contém peças ausentes ou extras; entrega bloqueada.')
                return len(elegiveis)
            validar_entrega()
            if iniciar_entrega:
                page._validar_inicio_entrega=validar_entrega
            else:
                page._validar_entrega_conferida=validar_entrega
    except (FalhaEtapa,Error,ValueError,OSError,ArithmeticError) as erro:
        page._validar_entrega_conferida=None
        page._validar_inicio_entrega=None
        motivo=str(erro) if isinstance(erro,FalhaEtapa) else 'Falha de leitura/validação; nenhuma repetição automática.'
        r.pendencias.append(motivo)
        print('[PENDÊNCIA] '+motivo)
    print(f'Peças lidas no Cilia: {r.total_cilia}; selecionadas nesta execução: {len(r.selecionadas)}.')
    print('Conferência encerrada; verificando condições para entrega.' if permitir_entrega
          else 'PROCESSO PARADO. Nenhuma entrega ou finalização executada.')
    return r
