"""Diagnóstico pontual somente de leitura; não baixa documentos nem abre Cilia."""
import argparse
import re
from datetime import datetime

from conference_api import ConferenceAPI, ErroConference, ErroConfiguracao, RespostaInvalida
from entrada_semiautomatica import solicitar_nota
from cilia_consulta import normalizar_placa, FalhaEtapa
from notas_conference import (
    MapeamentoFretes, cadastro, filtros_manuais_do_ambiente, modo_selecao,
    normalizar_nome, numero_canonico, ponteiro, registros,
)


def diagnosticar(api, empresa_nome, numero, placa, filtros, mapa, *, saida=print):
    alvo = numero_canonico(numero)
    placa = normalizar_placa(placa)
    etapa = 'consultar_empresas'
    try:
        empresas = cadastro(api.consultar_empresas(), empresas=True)
        candidatas = [e for e in empresas.values()
                      if normalizar_nome(e['descricao']) == normalizar_nome(empresa_nome)]
        if len(candidatas) != 1:
            raise ErroConfiguracao('Empresa não identificada por nome completo único; nenhum frete consultado.')
        empresa = candidatas[0]
        # Não imprime texto cadastral arbitrário, documentos ou outros registros.
        codigo = empresa['codigo']
        if not re.fullmatch(r'[0-9]+', codigo):
            raise RespostaInvalida('Código de empresa inválido para diagnóstico.')
        saida(f'[DIAGNÓSTICO] Código da empresa identificado: {codigo}')
        permitidos = {'data_inicial', 'data_final', 'data_inicial_minuta', 'data_final_minuta',
                      'situacao', 'checadas', 'baixadas', 'segmento', 'seguradora'}
        if set(filtros) != permitidos:
            raise ErroConfiguracao('Use os filtros manuais documentados completos.')
        for chave in sorted(permitidos):
            valor = filtros[chave]
            padrao = r'(?:[0-9]{2}/[0-9]{2}/[0-9]{4})?' if chave.startswith('data_') else r'[0-9S]+'
            if not isinstance(valor, str) or not re.fullmatch(padrao, valor):
                raise ErroConfiguracao('Formato de filtro inválido; conteúdo omitido.')
        inicio, fim = (datetime.strptime(filtros[k], '%d/%m/%Y')
                       for k in ('data_inicial', 'data_final'))
        if inicio > fim:
            raise ErroConfiguracao('Data inicial posterior à final.')
        saida('[DIAGNÓSTICO] Filtros: ' + '; '.join(
            f'{k}={filtros[k] or "(vazio)"}' for k in sorted(permitidos)))
        etapa = 'consultar_fretes'
        dados = api.consultar_fretes(codigo, **filtros)
        linhas = registros(dados, mapa.caminho_registros)
        encontradas = []
        for bruto in linhas:
            if numero_canonico(ponteiro(bruto, mapa.campos['numero'])) == alvo:
                if str(bruto.get('empresa', '')).strip() != codigo:
                    raise RespostaInvalida('Empresa da NF diverge da empresa consultada.')
                encontradas.append(bruto)
        saida('[DIAGNÓSTICO] API respondeu com sucesso: SIM')
        saida(f'[DIAGNÓSTICO] Registros com o número da NF, antes de filtrar placa: {len(encontradas)}')
        if not encontradas:
            saida('[RESULTADO] NF ausente no retorno filtrado. Não comprova inexistência. '
                  'A API não informa qual filtro a excluiu; confirmar filtros/permissões com o fornecedor.')
            return 1
        correspondencias = 0
        ausentes = 0
        for i, bruto in enumerate(encontradas, 1):
            try:
                valor = ponteiro(bruto, mapa.campos['placa'])
            except (RespostaInvalida, KeyError):
                valor = None
            try:
                retornada = normalizar_placa(valor) if isinstance(valor, str) and valor.strip() else None
            except FalhaEtapa:
                retornada = None
            if retornada is None:
                ausentes += 1
                saida(f'[DIAGNÓSTICO] Registro {i}: placa ausente ou inválida.')
            elif retornada == placa:
                correspondencias += 1
                saida(f'[DIAGNÓSTICO] Registro {i}: placa corresponde à informada: SIM')
            else:
                saida(f'[DIAGNÓSTICO] Registro {i}: placa corresponde à informada: NÃO '
                      '(outra placa omitida).')
        if correspondencias == 1 and not ausentes:
            saida('[RESULTADO] NF e placa localizadas nesta empresa e neste escopo. '
                  'Diagnóstico concluído; nenhuma navegação ou seleção executada.')
            return 0
        if correspondencias > 1:
            saida('[RESULTADO] Mais de um registro corresponde à NF/placa; associação ambígua.')
        elif ausentes:
            saida('[RESULTADO] Resposta com placa ausente/inválida; identificação incompleta.')
        else:
            saida('[RESULTADO] NF encontrada, mas a placa retornada diverge da informada.')
        return 1
    except (ErroConference, ValueError) as erro:
        # Não imprime a mensagem bruta: APIs e configurações podem conter dados sensíveis.
        saida(f'[RESULTADO] Diagnóstico interrompido em {etapa}: {type(erro).__name__}. '
              'Não é possível concluir que a NF não existe.')
        return 1


def executar_terminal(argumentos):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--diagnostico-api', action='store_true', required=True)
    parser.add_argument('--empresa', required=True, help='Nome completo no cadastro Conference')
    args = parser.parse_args(argumentos)
    try:
        modo_selecao()
        entrada = solicitar_nota(input)
        return diagnosticar(ConferenceAPI(), args.empresa, entrada.numero,
                            entrada.origens['placa_informada'], filtros_manuais_do_ambiente(),
                            MapeamentoFretes.do_ambiente())
    except (ErroConference, FalhaEtapa):
        print('[DIAGNÓSTICO] Entrada ou configuração inválida. Nenhuma navegação executada.')
        return 1
