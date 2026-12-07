"""Download e leitura de documentos da NF exata, sem operações de baixa."""
import base64
import binascii
import json
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from conference_api import ErroConference, RespostaInvalida
from notas_conference import ProdutoNota, documento_canonico, numero_canonico, ponteiro

NS = {'n': 'http://www.portalfiscal.inf.br/nfe'}
PASTA_DOCUMENTOS = Path(__file__).resolve().parent / 'notas_fiscais'
_documentos_execucao = ContextVar('documentos_execucao', default=None)


@contextmanager
def limpar_documentos_ao_encerrar():
    """Remove apenas os arquivos criados pelo robô nesta execução."""
    documentos = []
    token = _documentos_execucao.set(documentos)
    try:
        yield
    finally:
        _documentos_execucao.reset(token)
        for caminho in documentos:
            try:
                caminho.unlink(missing_ok=True)
            except OSError:
                print(f'[DOCUMENTOS] Não foi possível remover {caminho.name}.', flush=True)
MAX_DOCUMENTO = 20 * 1024 * 1024


def decodificar_documento(dados, *, caminho=''):
    if caminho:
        if isinstance(dados, str):
            try:
                dados = json.loads(dados)
            except ValueError:
                raise RespostaInvalida('Envelope do documento inválido.') from None
        dados = ponteiro(dados, caminho)
    if not isinstance(dados, str) or not dados or len(dados) > MAX_DOCUMENTO * 4 // 3 + 4:
        raise RespostaInvalida('Documento vazio, excessivo ou envelope não documentado; configure seu caminho.')
    try:
        conteudo = base64.b64decode(dados, validate=True)
    except (ValueError, binascii.Error):
        raise RespostaInvalida('Documento com base64 inválido.') from None
    if not conteudo or len(conteudo) > MAX_DOCUMENTO:
        raise RespostaInvalida('Documento vazio ou excessivo.')
    return conteudo


def ler_xml(conteudo):
    try:
        raiz = ET.fromstring(conteudo, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (ET.ParseError, DefusedXmlException, ValueError, LookupError):
        raise RespostaInvalida('Documento não contém XML seguro e válido.') from None
    if raiz.tag not in {f'{{{NS["n"]}}}nfeProc', f'{{{NS["n"]}}}NFe'}:
        raise RespostaInvalida('XML não é uma NF-e com namespace reconhecido.')
    infos = raiz.findall('.//n:infNFe', NS)
    if len(infos) != 1:
        raise RespostaInvalida('XML deve conter exatamente uma NF-e.')
    info = infos[0]
    def texto(caminho, no=info):
        valor = no.findtext(caminho, namespaces=NS)
        return valor.strip() if valor and valor.strip() else None
    def decimal(caminho, no=info):
        valor = texto(caminho, no)
        if valor is None:
            return None
        try:
            numero = Decimal(valor)
            if not numero.is_finite():
                raise InvalidOperation()
            return numero
        except InvalidOperation:
            raise RespostaInvalida('Valor numérico inválido no XML.') from None
    numero, serie = texto('n:ide/n:nNF'), texto('n:ide/n:serie')
    if not numero or not serie:
        raise RespostaInvalida('XML sem número ou série da NF.')
    numero_canonico(numero)
    produtos = []
    for det in info.findall('n:det', NS):
        ind_total = texto('n:prod/n:indTot', det)
        if ind_total is not None and ind_total not in {'0', '1'}:
            raise RespostaInvalida('Indicador de composição do total inválido no XML.')
        produtos.append(ProdutoNota(
            codigo=texto('n:prod/n:cProd', det), descricao=texto('n:prod/n:xProd', det),
            quantidade=decimal('n:prod/n:qCom', det),
            valor_unitario=decimal('n:prod/n:vUnCom', det),
            valor_total=decimal('n:prod/n:vProd', det), numero_item=det.get('nItem'),
            compoe_total=None if ind_total is None else ind_total == '1',
            desconto=decimal('n:prod/n:vDesc', det)))
    totais = {}
    total_xml = info.find('n:total/n:ICMSTot', NS)
    if total_xml is not None:
        for campo in total_xml:
            if campo.tag.startswith('{' + NS['n'] + '}'):
                nome = campo.tag.split('}', 1)[1]
                totais[nome] = decimal('n:' + nome, total_xml)
    return {
        'numero': numero, 'serie': serie, 'produtos': produtos,
        'valor_total_nf': decimal('n:total/n:ICMSTot/n:vNF'),
        'totais_nf': totais,
        'emitente': {'nome': texto('n:emit/n:xNome'), 'cnpj': texto('n:emit/n:CNPJ')},
        'destinatario': {'nome': texto('n:dest/n:xNome'),
                         'cnpj': texto('n:dest/n:CNPJ'), 'cpf': texto('n:dest/n:CPF')},
    }


def validar_identidade_xml(dados, nota):
    if (numero_canonico(dados['numero']) != numero_canonico(nota.numero)
            or numero_canonico(dados['serie']) != numero_canonico(nota.serie)):
        def identificador_seguro(valor):
            texto = str(valor)
            return texto if texto.isascii() and texto.isdigit() and len(texto) <= 12 else '[identificador omitido]'
        raise RespostaInvalida(
            'XML pertence a outro número ou série de NF; documento rejeitado. '
            f'Solicitado: NF {identificador_seguro(nota.numero)} / série {identificador_seguro(nota.serie)}. '
            f'Recebido no XML: NF {identificador_seguro(dados["numero"])} / série {identificador_seguro(dados["serie"])}.')
    if nota.cnpj_empresa and documento_canonico(dados['emitente']['cnpj']) != documento_canonico(nota.cnpj_empresa):
        raise RespostaInvalida('Emitente do XML diverge da empresa consultada; documento rejeitado.')
    cliente_xml = dados['destinatario']['cnpj'] or dados['destinatario']['cpf']
    if nota.cpf_cnpj_cliente and documento_canonico(cliente_xml) != documento_canonico(nota.cpf_cnpj_cliente):
        raise RespostaInvalida('Destinatário do XML diverge do cliente consultado; documento rejeitado.')


def extensao_documento(conteudo, tipo):
    if tipo == 'xml':
        ler_xml(conteudo)
        return 'xml'
    if conteudo.startswith(b'%PDF-') and b'%%EOF' in conteudo[-2048:]:
        return 'pdf'
    if tipo == 'comprovante':
        if conteudo.startswith(b'\x89PNG\r\n\x1a\n') and b'IEND' in conteudo[-16:]:
            return 'png'
        if conteudo.startswith(b'\xff\xd8\xff') and conteudo.endswith(b'\xff\xd9'):
            return 'jpg'
    raise RespostaInvalida('Tipo ou assinatura do arquivo recebido inválido/não suportado.')


def salvar_documento(conteudo, tipo, pasta):
    extensao = extensao_documento(conteudo, tipo)
    pasta = Path(pasta)
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        documentos = _documentos_execucao.get()
        pasta_temporaria = pasta.resolve() if documentos is not None else None
        destino = pasta / f'{tipo}_{uuid4().hex}.{extensao}'
        with destino.open('xb') as stream:
            if documentos is not None and pasta_temporaria == PASTA_DOCUMENTOS:
                documentos.append(pasta_temporaria / destino.name)
            stream.write(conteudo)
    except OSError:
        raise ErroConference('Não foi possível preservar o documento na pasta de notas fiscais.') from None
    return destino


def obter_documentos(api, nota, *, pasta=PASTA_DOCUMENTOS, caminho_comprovante='', consultar_comprovante=True):
    """Enriquece a nota; pendências não são substituídas por documentos de outra NF."""
    faltantes = [campo for campo in ('empresa_erp', 'cpf_cnpj_cliente', 'serie', 'tipo_nota')
                 if not getattr(nota, campo)]
    if faltantes:
        nota.pendencias.append('XML/PDF não consultados: faltam ' + ', '.join(faltantes) +
                              '. empresa_erp deve vir do frete confirmado; '
                              'não se usa o código Conference como código NBS.')
    else:
        params = {'empresa': nota.empresa_erp, 'cpf_cnpj': nota.cpf_cnpj_cliente,
                  'nota': nota.numero, 'serie': nota.serie, 'tipo_nf': nota.tipo_nota}
        for tipo, consultar in [('xml', api.consultar_xml_nota), ('pdf', api.consultar_pdf_nota)]:
            try:
                conteudo = decodificar_documento(consultar(**params))
                if tipo == 'xml':
                    dados = ler_xml(conteudo)
                    validar_identidade_xml(dados, nota)
                destino = salvar_documento(conteudo, tipo, pasta)
                setattr(nota, 'caminho_' + tipo, destino)
                nota.origens['caminho_' + tipo] = 'consultar_' + tipo + '_nota'
                nota.origens['sha256_' + tipo] = hashlib.sha256(conteudo).hexdigest()
                if tipo == 'xml':
                    # Preserva a grafia original do número e série, incluindo zeros.
                    nota.origens['identidade_xml'] = {'numero': dados['numero'], 'serie': dados['serie']}
                    nota.origens['sha256_xml'] = hashlib.sha256(conteudo).hexdigest()
                    for campo in ('produtos', 'valor_total_nf', 'emitente', 'destinatario', 'totais_nf'):
                        setattr(nota, campo, dados[campo])
                        nota.origens[campo] = 'consultar_xml_nota:NF-e namespace oficial'
                else:
                    nota.pendencias.append('PDF preservado para conferência complementar; conteúdo não comparado visualmente.')
            except ErroConference as erro:
                # Mensagens das nossas exceções nunca contêm a resposta ou token.
                nota.pendencias.append(f'{tipo.upper()} não obtido: {erro}')
    if not consultar_comprovante:
        nota.pendencias.append('Comprovante não consultado no fluxo direto NBS.')
    elif nota.codigo_empresa_conference and nota.serie:
        try:
            dados = api.consultar_comprovante_entrega(nota.codigo_empresa_conference, nota.numero, nota.serie)
            conteudo = decodificar_documento(dados, caminho=caminho_comprovante)
            nota.caminho_comprovante = salvar_documento(conteudo, 'comprovante', pasta)
            nota.origens['caminho_comprovante'] = 'consultar_comprovante_entrega'
            nota.origens['comprovante_consulta'] = {
                'empresa': nota.codigo_empresa_conference, 'nota': nota.numero, 'serie': nota.serie,
                'sha256': hashlib.sha256(conteudo).hexdigest(),
            }
        except ErroConference as erro:
            nota.pendencias.append(f'Comprovante não obtido: {erro}')
    else:
        nota.pendencias.append('Comprovante não consultado: falta empresa Conference ou série.')
    nota.status_consulta = 'com_pendencias' if nota.pendencias else 'documentada'
    return nota
