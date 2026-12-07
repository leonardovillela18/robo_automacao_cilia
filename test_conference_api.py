"""Contrato simulado: campos de frete abaixo são FICTÍCIOS, não documentação.

Todos os testes usam tokens fictícios e transporte injetado, sem rede real.
"""
import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from conference_api import (
    ACOES, ConferenceAPI, ConsultaRecusada, ErroAutenticacao, ErroConfiguracao,
    ErroHTTP, ErroRede, ErroTimeout, RespostaInvalida, SemResultados, _transporte,
)
from documentos_conference import decodificar_documento, ler_xml, obter_documentos, salvar_documento
from notas_conference import (
    DadosNotaFiscal, MapeamentoFretes, NotasAmbiguas, consultar_fretes_elegiveis,
    gerar_relatorio, intervalo_datas, localizar_nota, modo_selecao, registros,
    filtros_manuais_do_ambiente, seguradora_permitida, selecionar_candidata,
)
import robo_cilia
from conferencia_cilia import APTA

TOKENS = {'CONFERENCE_API_TOKEN': 'token-conference-ficticio', 'CONFERENCE_NBS_TOKEN': 'token-nbs-ficticio'}
MAPA = MapeamentoFretes({'numero': '/nf_teste', 'serie': '/serie_teste',
                         'placa': '/placa_teste', 'codigo_seguradora': '/seg_teste',
                         'empresa_erp': '/erp_teste', 'cpf_cnpj_cliente': '/cliente_teste',
                         'tipo_nota': '/tipo_teste'})
EMPRESAS = [{'codigo': 'A', 'descricao': 'Empresa teste A', 'cnpj': '00000000000001'}]
SEGURADORAS = [{'codigo': 'S', 'descricao': 'Tokio Marine'}, {'codigo': 'X', 'descricao': 'Outra'}]


def frete(**extras):
    return {'nf_teste': '000123', 'serie_teste': '01', 'placa_teste': 'ABC1D23',
            'seg_teste': 'S', 'erp_teste': 'NBS-9', 'cliente_teste': '00000000000002',
            'tipo_teste': '1'} | extras


def xml_nfe(numero='123', serie='1'):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
    <nfeProc xmlns="http://www.portalfiscal.inf.br/nfe"><NFe><infNFe>
      <ide><nNF>{numero}</nNF><serie>{serie}</serie></ide>
      <emit><xNome>Emitente teste</xNome><CNPJ>00000000000001</CNPJ></emit>
      <dest><xNome>Cliente teste</xNome><CNPJ>00000000000002</CNPJ></dest>
      <det nItem="1"><prod><cProd>P1</cProd><xProd>Peça um</xProd><qCom>2.0000</qCom>
        <vUnCom>12.50</vUnCom><vProd>25.00</vProd></prod></det>
      <det nItem="2"><prod><cProd>P2</cProd><xProd>Peça dois</xProd><qCom>1</qCom>
        <vUnCom>5.00</vUnCom><vProd>5.00</vProd></prod></det>
      <total><ICMSTot><vNF>30.00</vNF></ICMSTot></total>
    </infNFe></NFe></nfeProc>'''.encode('utf-8')


def resposta(dados, codigo=1):
    return 200, json.dumps({'codigo': codigo, 'dados': dados}).encode()


def api_simulada(fretes=None, empresas=None):
    def enviar(acao, token, campos, timeout):
        if acao == 'consultar_empresas':
            return resposta(empresas if empresas is not None else EMPRESAS)
        if acao == 'consultar_seguradoras':
            return resposta(SEGURADORAS)
        if acao == 'consultar_fretes':
            return resposta((fretes or {}).get(campos['empresa'], []))
        raise AssertionError('Operação inesperada')
    transporte = MagicMock(side_effect=enviar)
    return ConferenceAPI(transporte=transporte), transporte


class ClienteTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, TOKENS)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_headers_form_data_e_sem_body_para_cadastro(self):
        recebido = MagicMock()
        recebido.__enter__.return_value.status = 200
        recebido.__enter__.return_value.read.return_value = b'{}'
        opener = MagicMock()
        opener.open.return_value = recebido
        with patch('conference_api.build_opener', return_value=opener):
            _transporte('consultar_fretes', 'ficticio', {'empresa': 'E', 'situacao': '1'}, 12)
            req = opener.open.call_args.args[0]
            self.assertEqual(req.get_method(), 'POST')
            self.assertEqual(req.get_header('Acao'), 'consultar_fretes')
            self.assertEqual(req.get_header('Token'), 'ficticio')
            self.assertIn('multipart/form-data;', req.get_header('Content-type'))
            self.assertIn(b'name="empresa"\r\n\r\nE\r\n', req.data)
            self.assertEqual(opener.open.call_args.kwargs['timeout'], 12)
            _transporte('consultar_empresas', 'ficticio', {}, 12)
            self.assertEqual(opener.open.call_args.args[0].data, b'')
            for acao in ('consultar_xml_nota', 'consultar_pdf_nota'):
                _transporte(acao, 'ficticio', {'empresa': '35', 'nota': '123',
                            'serie': '3', 'cpf_cnpj': '00000000000002', 'tipo_nf': '1'}, 12)
                corpo = opener.open.call_args.args[0].data
                self.assertIn(b'name="tipo_nf"\r\n\r\n1\r\n', corpo)
                self.assertNotIn(b'name="tipo"', corpo)

    def test_seis_operacoes_usam_token_correto(self):
        enviar = MagicMock(return_value=resposta([]))
        api = ConferenceAPI(transporte=enviar)
        api.consultar_empresas()
        api.consultar_seguradoras()
        api.consultar_fretes('A')
        api.consultar_comprovante_entrega('A', '00123', '01')
        api.consultar_xml_nota(empresa='NBS-9', cpf_cnpj='00000000000002', nota='00123', serie='01', tipo_nf=1)
        api.consultar_pdf_nota(empresa='NBS-9', cpf_cnpj='00000000000002', nota='00123', serie='01', tipo_nf=1)
        self.assertEqual({c.args[0] for c in enviar.call_args_list}, set(ACOES))
        self.assertEqual([c.args[1] for c in enviar.call_args_list],
                         [TOKENS['CONFERENCE_API_TOKEN']] * 4 + [TOKENS['CONFERENCE_NBS_TOKEN']] * 2)
        self.assertEqual(enviar.call_args.args[2]['empresa'], 'NBS-9')

    def test_parametro_nao_documentado_nao_vai_para_rede(self):
        enviar = MagicMock()
        with self.assertRaises(ErroConfiguracao):
            ConferenceAPI(transporte=enviar).consultar_fretes('A', nota='123')
        with self.assertRaises(ErroConfiguracao):
            ConferenceAPI(transporte=enviar).consultar('baixar_nota')
        enviar.assert_not_called()

    def test_token_ausente_nao_usa_credenciais_do_portal(self):
        with patch.dict(os.environ, {'CONFERENCE_API_TOKEN': '', 'CONFERENCE_LOGIN': 'teste'}):
            with self.assertRaises(ErroConfiguracao):
                ConferenceAPI(transporte=MagicMock()).consultar_empresas()

    def test_autenticacao_http_nao_repete_nem_expoe_resposta(self):
        for status in (401, 403):
            enviar = MagicMock(return_value=(status, b'token-nao-exibir'))
            with self.assertRaises(ErroAutenticacao) as ctx:
                ConferenceAPI(transporte=enviar).consultar_empresas()
            self.assertNotIn('token-nao-exibir', str(ctx.exception))
            enviar.assert_called_once()

    def test_codigo_zero_nao_e_assumido_como_nota_inexistente(self):
        for acao, campos in (('consultar_empresas', {}), ('consultar_seguradoras', {}),
                             ('consultar_fretes', {'empresa': 'A'})):
            with self.subTest(acao=acao):
                enviar = MagicMock(return_value=(200, json.dumps({
                    'codigo': 0, 'mensagem': 'segredo-do-servidor', 'dados': []}).encode()))
                with self.assertRaises(ConsultaRecusada) as ctx:
                    ConferenceAPI(transporte=enviar).consultar(acao, **campos)
                self.assertIn(acao, str(ctx.exception))
                self.assertNotIn('segredo-do-servidor', str(ctx.exception))
                self.assertNotIn(TOKENS['CONFERENCE_API_TOKEN'], str(ctx.exception))
                enviar.assert_called_once()

    def test_comprovante_ausente_e_reconhecido_so_na_consulta_de_comprovante(self):
        respostas = (
            (204, b''),
            (200, json.dumps({'codigo': 0, 'mensagem': 'Comprovante de entrega não encontrado.'}).encode()),
        )
        for resposta in respostas:
            with self.subTest(status=resposta[0]):
                api = ConferenceAPI(transporte=MagicMock(return_value=resposta))
                self.assertIsNone(api.consultar_comprovante_entrega('A', '123', '1'))
        with self.assertRaises(ConsultaRecusada):
            api.consultar_empresas()

    def test_http_e_timeout_distintos_com_limites(self):
        enviar = MagicMock(side_effect=TimeoutError('token-nao-exibir'))
        with self.assertRaises(ErroTimeout) as ctx:
            ConferenceAPI(transporte=enviar, esperar=lambda _: None).consultar_empresas()
        self.assertEqual(enviar.call_count, 2)
        self.assertNotIn('token-nao-exibir', str(ctx.exception))
        for status, chamadas in [(503, 2), (429, 1), (400, 1), (302, 1)]:
            enviar = MagicMock(return_value=(status, b''))
            with self.assertRaises(ErroHTTP):
                ConferenceAPI(transporte=enviar, esperar=lambda _: None).consultar_empresas()
            self.assertEqual(enviar.call_count, chamadas)

    def test_falha_rede_e_timeout_urlerror(self):
        for razao, classe in [('rede', ErroRede), (TimeoutError(), ErroTimeout)]:
            with self.assertRaises(classe):
                ConferenceAPI(transporte=MagicMock(side_effect=URLError(razao)),
                              tentativas=1).consultar_empresas()

    def test_respostas_invalidas(self):
        for dados in (b'<html>erro</html>', b'[]', b'{"codigo":true,"dados":[]}',
                      b'{"codigo":2,"dados":[]}', b'{"codigo":1}'):
            with self.subTest(dados=dados), self.assertRaises(RespostaInvalida):
                ConferenceAPI(transporte=MagicMock(return_value=(200, dados))).consultar_empresas()

    def test_codigo_string_e_dados_json_string(self):
        api = ConferenceAPI(transporte=MagicMock(return_value=resposta(json.dumps(EMPRESAS), '1')))
        self.assertEqual(registros(api.consultar_empresas()), EMPRESAS)

    def test_diagnostico_distingue_codigo_desconhecido_de_dados_ausentes(self):
        for bruto, esperado in (
            ({'codigo': 200, 'dados': 'documento-secreto'}, '200; campo dados presente: SIM'),
            ({'codigo': 200}, '200; campo dados presente: NÃO'),
            ({'codigo': 1}, 'codigo=1, mas sem o campo dados'),
            ({'codigo': 'token-nao-exibir', 'dados': 'documento-secreto'}, 'não reconhecido'),
        ):
            with self.subTest(esperado=esperado), self.assertRaises(RespostaInvalida) as ctx:
                ConferenceAPI._validar(json.dumps(bruto).encode())
            self.assertIn(esperado, str(ctx.exception))
            self.assertNotIn('documento-secreto', str(ctx.exception))
            self.assertNotIn('token-nao-exibir', str(ctx.exception))

    def test_datas_e_tipos_fora_da_documentacao_nao_sao_enviados(self):
        enviar = MagicMock()
        for filtro in ({'situacao': '3'}, {'checadas': 'sim'}, {'data_inicial': '2026-11-11'}):
            with self.assertRaises(ErroConfiguracao):
                ConferenceAPI(transporte=enviar).consultar_fretes('A', **filtro)
        enviar.assert_not_called()


class NotasTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, TOKENS)
        env.start()
        self.addCleanup(env.stop)

    def test_nf_localizada_e_zeros_preservados_sem_parametro_inventado(self):
        api, enviar = api_simulada({'A': [frete()]})
        nota = localizar_nota(api, '00000123', MAPA)
        self.assertEqual(nota.numero, '000123')
        self.assertEqual(nota.origens['numero_informado'], '00000123')
        self.assertEqual(nota.seguradora, 'Tokio Marine')
        self.assertEqual(nota.empresa_erp, 'NBS-9')
        self.assertEqual(nota.codigo_empresa_conference, 'A')
        self.assertEqual(enviar.call_args.args[2], {'empresa': 'A'})

    def test_nf_inexistente(self):
        api, _ = api_simulada({'A': [frete(nf_teste='124')]})
        with self.assertRaises(SemResultados):
            localizar_nota(api, '123', MAPA)

    def test_nf_exata_nao_aceita_prefixo_sufixo_ou_substring(self):
        for numero in ('1234', '9123', '12'):
            with self.subTest(numero=numero):
                api, _ = api_simulada({'A': [frete(nf_teste=numero)]})
                with self.assertRaises(SemResultados):
                    localizar_nota(api, '123', MAPA)

    def test_outras_notas_nao_sao_convertidas_ou_acumuladas(self):
        outra = frete(nf_teste='456', placa_teste={'campo_opaco': 'nao_interpretar'})
        alvo = frete()
        api, _ = api_simulada({'A': [outra, alvo]})
        with patch.object(MAPA, 'converter', wraps=MAPA.converter) as converter:
            nota = localizar_nota(api, '123', MAPA)
        converter.assert_called_once()
        self.assertEqual(converter.call_args.args[0], alvo)
        self.assertEqual(nota.dados_frete, alvo)

    def test_nf_duplicada_em_empresas_diferentes(self):
        empresas = EMPRESAS + [{'codigo': 'B', 'descricao': 'Empresa teste B', 'cnpj': '00000000000003'}]
        api, _ = api_simulada({'A': [frete()], 'B': [frete()]}, empresas)
        with self.assertRaises(NotasAmbiguas) as ctx:
            localizar_nota(api, '123', MAPA)
        escolhida = selecionar_candidata(ctx.exception.candidatas, entrada=lambda _: '2')
        self.assertEqual(escolhida.codigo_empresa_conference, 'B')

    def test_nf_duplicada_sem_identificadores_nao_escolhe(self):
        nota = DadosNotaFiscal('123')
        with self.assertRaises(ErroConfiguracao):
            selecionar_candidata([nota, nota], entrada=MagicMock(side_effect=AssertionError('não perguntar')))

    def test_frete_repetido_identico_deduplicado(self):
        api, _ = api_simulada({'A': [frete(), frete()]})
        self.assertEqual(localizar_nota(api, '123', MAPA).numero, '000123')

    def test_ausencia_de_placa_sem_inferencia(self):
        api, _ = api_simulada({'A': [frete(placa_teste=None)]})
        nota = localizar_nota(api, '123', MAPA)
        self.assertIsNone(nota.placa)
        self.assertTrue(any('Placa' in p for p in nota.pendencias))
        bruto = frete()
        del bruto['placa_teste']
        api, _ = api_simulada({'A': [bruto]})
        self.assertIsNone(localizar_nota(api, '123', MAPA).placa)

    def test_estrutura_variavel_nao_vira_falso_nao_encontrado(self):
        api, _ = api_simulada({'A': {'envelope': [frete()]}})
        with self.assertRaises(RespostaInvalida):
            localizar_nota(api, '123', MAPA)
        mapa = MapeamentoFretes(MAPA.campos, '/envelope')
        self.assertEqual(localizar_nota(api, '123', mapa).numero, '000123')

    def test_mapeamento_padrao_usa_retorno_confirmado(self):
        with patch.dict(os.environ, {'CONFERENCE_MAPEAMENTO_FRETES': ''}):
            mapa = MapeamentoFretes.do_ambiente()
        self.assertEqual(mapa.campos['numero'], '/nota')
        self.assertEqual(mapa.campos['empresa_erp'], '/empresa_erp')

    def test_filtros_manuais_so_aceitam_parametros_documentados(self):
        with patch.dict(os.environ, {'CONFERENCE_FILTROS_MANUAIS': '{"situacao":"0"}'}):
            self.assertEqual(filtros_manuais_do_ambiente(), {'situacao': '0'})
        for texto in ('{"nota":"123"}', '{"empresa":"fora-do-cadastro"}', '[]', 'invalid'):
            with patch.dict(os.environ, {'CONFERENCE_FILTROS_MANUAIS': texto}):
                with self.assertRaises(ErroConfiguracao):
                    filtros_manuais_do_ambiente()

    def test_numero_invalido_nao_consulta(self):
        api = MagicMock()
        with self.assertRaises(RespostaInvalida):
            localizar_nota(api, '12-3', MAPA)
        api.consultar_empresas.assert_not_called()

    def test_consulta_geral_desativada_e_nao_libera_selecao_automatica(self):
        api = MagicMock()
        with self.assertRaises(ErroConfiguracao):
            consultar_fretes_elegiveis(api, MAPA)
        with self.assertRaises(ErroConfiguracao):
            consultar_fretes_elegiveis(api, MAPA, habilitada=True)
        api.consultar_empresas.assert_not_called()
        with patch.dict(os.environ, {'MODO_SELECAO_NF': 'automatico'}):
            with self.assertRaises(ErroConfiguracao):
                modo_selecao()
        with patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual'}):
            self.assertEqual(modo_selecao(), 'manual')

    def test_datas_mes_anterior_e_virada_de_ano(self):
        for hoje, inicial in [(date(2026, 11, 11), '01/10/2026'),
                              (date(2027, 1, 3), '01/12/2026'),
                              (date(2024, 3, 1), '01/02/2024')]:
            filtros = intervalo_datas(hoje)
            self.assertEqual(filtros['data_inicial'], inicial)
            self.assertEqual(filtros['data_inicial_minuta'], inicial)
            self.assertEqual(filtros['data_final_minuta'], hoje.strftime('%d/%m/%Y'))

    def test_datas_usam_sao_paulo(self):
        with patch('notas_conference.datetime') as relogio:
            relogio.now.return_value = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)
            intervalo_datas()
            self.assertEqual(str(relogio.now.call_args.args[0]), 'America/Sao_Paulo')

    def test_filtro_seguradoras_aliases_fechados(self):
        for nome in ('TÓKIO MARINE', 'Bradesco Seguros', 'ALLIANZ SEGUROS S.A.', 'Mapfre Seguros Gerais S/A'):
            self.assertTrue(seguradora_permitida(nome), nome)
        for nome in ('Outra', 'Mapfre falsa', 'Allianz parceiro', 'Bradesco Saúde'):
            self.assertFalse(seguradora_permitida(nome), nome)

    def test_geral_por_empresa_filtra_id_do_cadastro_e_somente_campos_documentados(self):
        api, enviar = api_simulada({'A': [frete(), frete(nf_teste='456', seg_teste='X')]})
        notas = consultar_fretes_elegiveis(api, MAPA, habilitada=True, hoje=date(2026, 11, 11),
                                          escopo_confirmado=True)
        self.assertEqual(len(notas), 1)
        campos = enviar.call_args.args[2]
        self.assertEqual(campos['situacao'], '1')
        self.assertEqual(campos['checadas'], '0')
        self.assertEqual(campos['baixadas'], '0')
        self.assertEqual(campos['seguradora'], '0')
        self.assertEqual(campos['segmento'], 'S')
        self.assertNotIn('tipo_data', campos)
        self.assertEqual(campos['empresa'], 'A')

    def test_relatorio_explicito_com_nome_unico(self):
        with tempfile.TemporaryDirectory() as pasta:
            a = gerar_relatorio([DadosNotaFiscal('00123', empresa_conference='=formula')], pasta)
            b = gerar_relatorio([], pasta)
            self.assertNotEqual(a, b)
            self.assertIn("'=formula", a.read_text(encoding='utf-8-sig'))


class DocumentosTest(unittest.TestCase):
    def nota(self):
        return DadosNotaFiscal('000123', serie='01', codigo_empresa_conference='A',
                              cnpj_empresa='00000000000001', empresa_erp='NBS-9',
                              cpf_cnpj_cliente='00000000000002', tipo_nota='1')

    def api(self):
        api = MagicMock()
        api.consultar_xml_nota.return_value = base64.b64encode(xml_nfe()).decode()
        api.consultar_pdf_nota.return_value = base64.b64encode(b'%PDF-1.4\nmock local\n%%EOF').decode()
        api.consultar_comprovante_entrega.return_value = base64.b64encode(b'%PDF-1.4\ncomprovante mock\n%%EOF').decode()
        return api

    def test_xml_varios_produtos_decimais_e_partes(self):
        dados = ler_xml(xml_nfe())
        self.assertEqual(len(dados['produtos']), 2)
        self.assertEqual(dados['produtos'][0].quantidade, Decimal('2.0000'))
        self.assertEqual(dados['produtos'][1].codigo, 'P2')
        self.assertEqual(dados['valor_total_nf'], Decimal('30.00'))
        self.assertEqual(dados['emitente']['nome'], 'Emitente teste')

    def test_documentos_salvos_e_rastreaveis_sem_sobrescrever(self):
        with tempfile.TemporaryDirectory() as pasta:
            nota = obter_documentos(self.api(), self.nota(), pasta=pasta)
            segunda = obter_documentos(self.api(), self.nota(), pasta=pasta)
            self.assertTrue(nota.caminho_xml.exists())
            self.assertTrue(nota.caminho_pdf.exists())
            self.assertTrue(nota.caminho_comprovante.exists())
            self.assertNotEqual(nota.caminho_xml, segunda.caminho_xml)
            self.assertEqual(len(list(Path(pasta).iterdir())), 6)
            self.assertEqual(nota.numero, '000123')
            self.assertEqual(nota.serie, '01')
            self.assertEqual(len(nota.produtos), 2)

    def test_erro_base64_e_envelope_invalido(self):
        for dados in ('não-base64!', '====', '', {'arquivo': 'abc'}):
            with self.assertRaises(RespostaInvalida):
                decodificar_documento(dados)

    def test_envelope_comprovante_explicito(self):
        dados = {'binario_ficticio': base64.b64encode(b'teste').decode()}
        self.assertEqual(decodificar_documento(dados, caminho='/binario_ficticio'), b'teste')

    def test_xml_invalido_namespace_e_entidades(self):
        for dados in (b'<xml>', b'<nota/>', b'<!DOCTYPE x [<!ENTITY x "xx">]><x>&x;</x>',
                      b'<?xml version="1.0" encoding="codec-inexistente"?><x/>'):
            with self.assertRaises(RespostaInvalida):
                ler_xml(dados)

    def test_pdf_invalido_nao_salva(self):
        with tempfile.TemporaryDirectory() as pasta:
            for dados in (b'<html>erro</html>', b'%PDF-1.4\ntruncado'):
                with self.assertRaises(RespostaInvalida):
                    salvar_documento(dados, 'pdf', pasta)
            self.assertEqual(list(Path(pasta).iterdir()), [])

    def test_xml_de_outra_nf_serie_empresa_ou_cliente_nao_e_fallback(self):
        for conteudo in (xml_nfe('456'), xml_nfe(serie='2'),
                         xml_nfe().replace(b'00000000000001', b'00000000000099'),
                         xml_nfe().replace(b'00000000000002', b'00000000000099')):
            with tempfile.TemporaryDirectory() as pasta:
                api = self.api()
                api.consultar_xml_nota.return_value = base64.b64encode(conteudo).decode()
                nota = obter_documentos(api, self.nota(), pasta=pasta)
                self.assertIsNone(nota.caminho_xml)
                self.assertEqual(nota.produtos, [])
                self.assertTrue(any('XML não obtido' in p for p in nota.pendencias))

    def test_empresa_erp_ausente_nao_reutiliza_codigo_conference(self):
        with tempfile.TemporaryDirectory() as pasta:
            api, nota = self.api(), self.nota()
            nota.empresa_erp = None
            obter_documentos(api, nota, pasta=pasta)
            api.consultar_xml_nota.assert_not_called()
            api.consultar_pdf_nota.assert_not_called()
            api.consultar_comprovante_entrega.assert_called_once_with('A', '000123', '01')
            self.assertTrue(any('empresa_erp' in p for p in nota.pendencias))


class IntegracaoTest(unittest.TestCase):
    def setUp(self):
        modo = patch('sys.argv', ['robo_cilia.py', '--via-fretes'])
        modo.start()
        self.addCleanup(modo.stop)

    def test_nf_ate_cilia_com_api_simulada_e_documentos_reais_em_pasta_temporaria(self):
        api, enviar = api_simulada({'A': [frete()]})
        consultar_cadastro = enviar.side_effect
        binarios = {'consultar_xml_nota': xml_nfe(),
                    'consultar_pdf_nota': b'%PDF-1.4\nmock local\n%%EOF',
                    'consultar_comprovante_entrega': b'%PDF-1.4\nmock local\n%%EOF'}
        def transporte(acao, token, campos, timeout):
            if acao in binarios:
                return resposta(base64.b64encode(binarios[acao]).decode())
            return consultar_cadastro(acao, token, campos, timeout)
        enviar.side_effect = transporte
        contexto, pagina = MagicMock(), MagicMock()
        empresa = robo_cilia.Empresa('cilia-id', 'Empresa teste', '00.000.000/0000-01')
        with tempfile.TemporaryDirectory() as pasta, \
             patch.dict(os.environ, TOKENS | {'MODO_SELECAO_NF': 'manual',
                 'CONFERENCE_EMPRESA_NOME': 'Empresa teste A',
                 'CONFERENCE_FILTROS_MANUAIS': '{}', 'CONFERENCE_CAMINHO_COMPROVANTE': '',
                 'CONFERENCE_MAPEAMENTO_FRETES': json.dumps({'campos': MAPA.campos})}), \
             patch('sys.argv', ['robo_cilia.py', '--camoufox', '--via-fretes']), \
             patch('builtins.input', side_effect=['00000123', 'ABC1D23']) as entrada, \
             patch('robo_cilia.ConferenceAPI', return_value=api), \
             patch('robo_cilia.validar_precondicoes_somente_api'), \
             patch('robo_cilia.obter_documentos', side_effect=lambda a, n, **kw: obter_documentos(a, n, pasta=pasta)), \
             patch('robo_cilia.iniciar_camoufox', return_value=(contexto, pagina)) as iniciar, \
             patch('robo_cilia.garantir_sessao', return_value='empresas'), \
             patch('robo_cilia.aguardar_empresas', return_value=[empresa]), \
             patch('robo_cilia.selecionar_empresa') as selecionar, \
             patch('robo_cilia.pesquisar_placa') as buscar, \
             patch('robo_cilia.conferir_pedido', return_value=MagicMock(status=APTA)), \
             patch('robo_cilia.manter_tela_aberta'), \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 0)
            self.assertEqual([c.args[0] for c in entrada.call_args_list],
                             ['Informe o número da NF: ', 'Informe a placa do veículo: '])
            iniciar.assert_called_once()
            self.assertEqual(selecionar.call_args.args[1], empresa)
            self.assertEqual(buscar.call_args.kwargs['placa'], 'ABC1D23')
            nota = pagina._dados_nota_cilia
            self.assertEqual(nota.numero, '00000123')
            self.assertEqual(len(nota.produtos), 2)
            self.assertTrue(nota.caminho_comprovante.exists())
            self.assertEqual({c.args[0] for c in enviar.call_args_list}, set(ACOES))
            self.assertNotIn(TOKENS['CONFERENCE_API_TOKEN'], saida.getvalue())
            self.assertNotIn(TOKENS['CONFERENCE_NBS_TOKEN'], saida.getvalue())

    def test_fluxo_usa_placa_da_nf_sem_perguntar_e_sem_portal_conference(self):
        nota = DadosNotaFiscal('00123', placa='ABC1D23')
        page, context = MagicMock(), MagicMock()
        with patch('robo_cilia.pesquisar_placa') as buscar, \
             patch('robo_cilia.conferir_pedido', return_value=MagicMock(status=APTA)), \
             patch('builtins.input', side_effect=AssertionError('não perguntar')), \
             patch('robo_cilia.processar_frete') as antigo:
            self.assertEqual(robo_cilia.executar_fluxo_completo(context, page, dados_nota=nota), ('conferencia_apta', page))
        buscar.assert_called_once_with(page, robo_cilia.clicar, metricas=None, placa='ABC1D23', dados_nota=nota)
        antigo.assert_not_called()
        context.new_page.assert_not_called()
        self.assertIs(page._dados_nota_cilia, nota)

    def test_empresa_cilia_por_cnpj_e_nao_id_conference(self):
        nota = DadosNotaFiscal('123', cnpj_empresa='00000000000001', codigo_empresa_conference='outra')
        empresa = robo_cilia.Empresa('cilia-id', 'Empresa teste', '00.000.000/0000-01')
        with patch('robo_cilia.selecionar_empresa') as selecionar, patch('builtins.input', side_effect=AssertionError()):
            robo_cilia.preparar_empresa_nota(MagicMock(), [empresa], nota)
        self.assertEqual(selecionar.call_args.args[1], empresa)

    def test_conta_aberta_ou_cnpj_ambiguo_nao_pesquisa(self):
        nota = DadosNotaFiscal('123', cnpj_empresa='00000000000001')
        empresa = robo_cilia.Empresa('id', 'Empresa teste', '00000000000001')
        for empresas in ([], [empresa, empresa]):
            with self.assertRaises(robo_cilia.FalhaFluxo):
                robo_cilia.preparar_empresa_nota(MagicMock(), empresas, nota)

    def test_main_nf_antes_navegador_e_sem_placa_nao_abre(self):
        nota = DadosNotaFiscal('123')
        with patch('sys.argv', ['robo_cilia.py', '--camoufox', '--via-fretes']), \
             patch('robo_cilia.consultar_nota_terminal', return_value=nota), \
             patch('robo_cilia.iniciar_camoufox') as iniciar, \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(robo_cilia.main(), 1)
        iniciar.assert_not_called()

    def test_main_somente_api_bloqueia_filtros_fora_do_escopo_autorizado(self):
        with patch('sys.argv', ['robo_cilia.py', '--somente-api', '--via-fretes']), \
             patch.dict(os.environ, TOKENS | {'CONFERENCE_FILTROS_MANUAIS': '{}'}), \
             patch('robo_cilia.consultar_nota_terminal') as consultar, \
             patch('robo_cilia.sync_playwright') as iniciar, \
             patch('robo_cilia.iniciar_camoufox') as camoufox, \
             patch('conference_api._transporte') as rede, \
             patch('builtins.input', side_effect=AssertionError('sem solicitar dados antes de validar o contrato')), \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 1)
        self.assertIn('Filtros diferentes do escopo manual autorizado', saida.getvalue())
        self.assertNotIn(TOKENS['CONFERENCE_API_TOKEN'], saida.getvalue())
        self.assertNotIn(TOKENS['CONFERENCE_NBS_TOKEN'], saida.getvalue())
        consultar.assert_not_called()
        rede.assert_not_called()
        iniciar.assert_not_called()
        camoufox.assert_not_called()

    def test_validacao_real_tokens_ausentes_nao_solicita_nf_nem_consulta(self):
        with patch.dict(os.environ, {'CONFERENCE_API_TOKEN': '', 'CONFERENCE_NBS_TOKEN': ''}), \
             patch('sys.argv', ['robo_cilia.py', '--somente-api', '--via-fretes']), \
             patch('builtins.input', side_effect=AssertionError('falta configuração')), \
             patch('robo_cilia.consultar_nota_terminal') as consultar, \
             patch('conference_api._transporte') as rede, \
             patch('metricas.MetricasExecucao.salvar', return_value=Path('mock')), \
             contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(robo_cilia.main(), 1)
        self.assertIn('CONFERENCE_API_TOKEN', saida.getvalue())
        self.assertIn('CONFERENCE_NBS_TOKEN', saida.getvalue())
        consultar.assert_not_called()
        rede.assert_not_called()

    def test_validacao_real_identifica_token_ausente_sem_expor_o_outro(self):
        for ausente in TOKENS:
            with patch.dict(os.environ, TOKENS | {ausente: ''}):
                with self.assertRaises(ErroConfiguracao) as ctx:
                    robo_cilia.validar_precondicoes_somente_api()
                self.assertIn(ausente, str(ctx.exception))
                for valor in TOKENS.values():
                    self.assertNotIn(valor, str(ctx.exception))

    def test_manual_pergunta_nf_e_placa_antes_consulta(self):
        nota = DadosNotaFiscal('00123', placa='ABC1D23')
        with patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual', 'CONFERENCE_FILTROS_MANUAIS': '{}'}), \
             patch('builtins.input', side_effect=['00123', 'ABC1D23']) as entrada, \
             patch('robo_cilia.MapeamentoFretes.do_ambiente', return_value=MAPA), \
             patch('robo_cilia.ConferenceAPI') as api, \
             patch('robo_cilia.validar_precondicoes_somente_api'), \
             patch('robo_cilia.localizar_nota', return_value=nota) as localizar, \
             patch('robo_cilia.obter_documentos', return_value=nota):
            self.assertIs(robo_cilia.consultar_nota_terminal(), nota)
        self.assertEqual([c.args[0] for c in entrada.call_args_list],
                         ['Informe o número da NF: ', 'Informe a placa do veículo: '])
        localizar.assert_called_once_with(api.return_value, '00123', MAPA, filtros={}, placa='ABC1D23')


if __name__ == '__main__':
    unittest.main()
