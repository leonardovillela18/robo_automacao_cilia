"""Consulta pelos seis identificadores informados; não consulta fretes."""
import os
import re
from decimal import Decimal

from cilia_consulta import normalizar_placa
from conference_api import ConferenceAPI, ErroConfiguracao
from documentos_conference import obter_documentos
from notas_conference import DadosNotaFiscal, documento_canonico, numero_canonico


def solicitar_dados(entrada, *, pedir_codigo_conference=False):
    placa = normalizar_placa(entrada('Informe a placa: ').strip())
    serie = entrada('Informe a série: ').strip()
    numero_canonico(serie)
    cliente = documento_canonico(entrada('Informe o CPF/CNPJ do cliente: ').strip())
    if not re.fullmatch(r'[0-9]{11}|[0-9]{14}', cliente):
        raise ErroConfiguracao('CPF/CNPJ deve conter 11 ou 14 dígitos.')
    tipo = entrada('Informe tipo_nf (1=peças, 2=serviço): ').strip()
    if tipo not in {'1', '2'}:
        raise ErroConfiguracao('tipo_nf deve ser 1 ou 2.')
    empresa = entrada('Informe a empresa — código NBS (empresa_erp): ').strip()
    if not re.fullmatch(r'[0-9]+', empresa):
        raise ErroConfiguracao('Código NBS deve conter apenas dígitos.')
    numero = entrada('Informe o número da NF: ').strip()
    numero_canonico(numero)
    nota = DadosNotaFiscal(numero, serie=serie, placa=placa, cpf_cnpj_cliente=cliente,
                           tipo_nota=tipo, empresa_erp=empresa)
    nota.origens.update(nbs_direto=True, numero_informado=numero, placa_informada=placa,
                        placa_api=None, vinculo_veiculo_confirmado=False,
                        empresa_erp='entrada manual: código NBS', serie='entrada manual',
                        cpf_cnpj_cliente='entrada manual', tipo_nota='entrada manual')
    if pedir_codigo_conference:
        codigo = entrada('Informe o código interno da NF no Conference: ').strip()
        while not re.fullmatch(r'0*[1-9][0-9]*', codigo):
            codigo = entrada('Código interno inválido. Informe o código numérico do Conference: ').strip()
        nota.origens['codigo_interno_conference'] = codigo
    return nota


def mostrar_itens(nota):
    from selecao_valores_pdf import normalizar_codigo
    print(f'[NBS] XML obtido e validado: {"SIM" if nota.caminho_xml else "NÃO"}; '
          f'PDF obtido: {"SIM" if nota.caminho_pdf else "NÃO"}')
    print('PEÇAS EXTRAÍDAS DO XML')
    for p in nota.produtos:
        liquido = p.valor_total - (p.desconto or Decimal('0')) if p.valor_total is not None else None
        print(f'{normalizar_codigo(p.codigo)} | {p.descricao} | quantidade={p.quantidade} | '
              f'unitário={p.valor_unitario} | total bruto={p.valor_total} | '
              f'desconto={p.desconto or Decimal("0")} | líquido={liquido}')
    print('PEÇAS LOCALIZADAS NO TEXTO DO PDF (sem presumir colunas ou valores)')
    nota.origens['itens_pdf_encontrados'] = []
    if not nota.caminho_pdf:
        print('PDF indisponível; nenhuma peça lida do PDF.')
        return
    try:
        from pypdf import PdfReader
        leitor = PdfReader(str(nota.caminho_pdf))
        if len(leitor.pages) > 200:
            raise ValueError('PDF excessivo')
        texto = '\n'.join(p.extract_text(extraction_mode='layout') or '' for p in leitor.pages)
        for produto in nota.produtos:
            if not produto.codigo:
                continue
            padrao = r'(?<![A-Za-z0-9])' + re.escape(produto.codigo) + r'(?![A-Za-z0-9])'
            linhas = [linha for linha in texto.splitlines() if re.search(padrao, linha)]
            if linhas:
                nota.origens['itens_pdf_encontrados'].append(produto.codigo)
                print(f'Código {normalizar_codigo(produto.codigo)} encontrado no PDF:')
                for linha in linhas[:3]:
                    print('  ' + ''.join(c for c in linha.replace(produto.codigo,normalizar_codigo(produto.codigo))
                                          if c.isprintable())[:500])
            else:
                print(f'Código {normalizar_codigo(produto.codigo)}: não localizado no texto do PDF.')
        if not texto.strip():
            print('PDF sem texto extraível; leitura exige OCR ou revisão visual.')
        print('A busca por códigos não comprova leitura completa nem igualdade PDF/XML. '
              'A comparação estruturada utiliza os valores do XML.')
    except Exception:
        # Não imprime exceções de bibliotecas que possam conter dados do documento.
        print('Não foi possível extrair texto do PDF; nenhuma conferência do PDF foi declarada.')


def consultar_terminal(entrada, *, api=None, pedir_codigo_conference=False):
    if not os.getenv('CONFERENCE_NBS_TOKEN', '').strip():
        raise ErroConfiguracao('Configure CONFERENCE_NBS_TOKEN no PowerShell.')
    nota = solicitar_dados(entrada, pedir_codigo_conference=pedir_codigo_conference)
    try:
        nota = obter_documentos(api or ConferenceAPI(), nota, consultar_comprovante=False)
        if nota.caminho_xml:
            nota.cnpj_empresa = nota.emitente.get('cnpj')
            nota.empresa_conference = nota.emitente.get('nome')
            nota.origens['cnpj_empresa'] = 'XML NBS: emitente/CNPJ'
            nota.origens['empresa_conference'] = 'XML NBS: emitente/xNome'
        mostrar_itens(nota)
        if not nota.caminho_xml or not nota.cnpj_empresa:
            raise ErroConfiguracao('XML indisponível ou emitente não identificado; Cilia não iniciado.')
        nota.origens['nbs_documento_validado'] = True
        return nota
    except Exception as erro:
        erro.nota_parcial = nota
        erro.etapa = 'consulta direta NBS'
        raise
