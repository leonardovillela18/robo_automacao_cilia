"""Entrada manual e validação do vínculo NF/veículo, sem chamadas de rede."""
from cilia_consulta import FalhaEtapa, normalizar_placa
from conference_api import ErroConference
from notas_conference import DadosNotaFiscal, numero_canonico


def solicitar_nota(entrada):
    numero = entrada('Informe o número da NF: ').strip()
    nota = DadosNotaFiscal(numero=numero)
    nota.origens.update(numero_informado=numero, placa_api=None,
                        vinculo_veiculo_confirmado=False)
    try:
        numero_canonico(numero)
        nota.origens['placa_informada'] = entrada('Informe a placa do veículo: ').strip()
        nota.origens['placa_informada'] = normalizar_placa(nota.origens['placa_informada'])
    except (ErroConference, FalhaEtapa) as erro:
        erro.nota_parcial = nota
        erro.etapa = 'entrada manual'
        raise
    return nota


def validar_correspondencia(nota):
    """Não transforma a placa digitada em evidência oriunda da API."""
    informada = nota.origens.get('placa_informada')
    if informada is None:
        # Compatibilidade com chamadas internas que recebem uma NF da API.
        return
    nota.origens['vinculo_veiculo_confirmado'] = False
    numero = nota.origens['numero_informado']
    if numero_canonico(nota.numero) != numero_canonico(numero):
        raise FalhaEtapa('A NF retornada pela API diverge da NF informada. Navegação bloqueada.')
    if nota.origens.get('nbs_direto'):
        if not nota.origens.get('nbs_documento_validado') or normalizar_placa(nota.placa) != normalizar_placa(informada):
            raise FalhaEtapa('Documento NBS ou placa manual não validado para navegação.')
        # Permite pesquisa em leitura; não afirma que a NF comprova a placa.
        return
    retornada = nota.origens.get('placa_api')
    if not retornada:
        raise FalhaEtapa('Placa não retornada pela API. Vínculo entre NF e veículo não confirmado; navegação bloqueada.')
    if normalizar_placa(retornada) != normalizar_placa(informada):
        raise FalhaEtapa('Placa informada diverge da placa retornada pela API. NF não validada; navegação bloqueada.')
    nota.origens['vinculo_veiculo_confirmado'] = True
    # A pesquisa usa a entrada humana somente após confirmar a equivalência.
    nota.placa = normalizar_placa(informada)
