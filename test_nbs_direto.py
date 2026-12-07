"""Entrada direta NBS e PDF: testes sem API real."""
import base64
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from conference_api import ConferenceAPI, ErroConfiguracao
from entrada_semiautomatica import validar_correspondencia
from nbs_direto import consultar_terminal, mostrar_itens, solicitar_dados
from test_conference_api import resposta, xml_nfe


class NBSDiretoTest(unittest.TestCase):
    def test_fluxo_padrao_entra_no_nbs_sem_buscar_fretes(self):
        import robo_cilia
        nota = MagicMock()
        with patch('sys.argv', ['robo_cilia.py', '--camoufox']), \
             patch.dict(os.environ, {'MODO_SELECAO_NF': 'manual'}), \
             patch('nbs_direto.consultar_terminal', return_value=nota) as direto, \
             patch('robo_cilia._consultar_nota_manual') as fretes:
            self.assertIs(robo_cilia.consultar_nota_terminal(), nota)
        direto.assert_called_once()
        fretes.assert_not_called()

    def entrada(self):
        valores = iter(['ABC-1234', '1', '00000000000002', '1', '65', '000123'])
        return lambda _: next(valores)

    def test_seis_campos_sem_transformar_placa_em_evidencia_api(self):
        nota = solicitar_dados(self.entrada())
        self.assertEqual(nota.numero, '000123')
        self.assertEqual(nota.empresa_erp, '65')
        self.assertEqual(nota.placa, 'ABC1234')
        self.assertIsNone(nota.origens['placa_api'])
        with self.assertRaises(Exception):
            validar_correspondencia(nota)

    def test_codigo_conference_solicitado_com_os_dados_da_nf(self):
        dados = self.entrada()
        codigos = iter(['', '000', '026757'])
        nota = solicitar_dados(
            lambda prompt: next(codigos) if 'Conference' in prompt else dados(prompt),
            pedir_codigo_conference=True,
        )
        self.assertEqual(nota.numero, '000123')
        self.assertEqual(nota.origens['codigo_interno_conference'], '026757')

    def test_so_xml_pdf_com_token_nbs_e_validacao_identidade(self):
        chamadas = []
        def enviar(acao, token, campos, timeout):
            chamadas.append(acao)
            self.assertEqual(token, 'nbs-ficticio')
            self.assertEqual(campos, {'empresa': '65', 'nota': '000123', 'serie': '1',
                                      'cpf_cnpj': '00000000000002', 'tipo_nf': '1'})
            conteudo = xml_nfe() if acao == 'consultar_xml_nota' else b'%PDF-1.4\nficticio\n%%EOF'
            return resposta(base64.b64encode(conteudo).decode())
        from documentos_conference import obter_documentos
        with tempfile.TemporaryDirectory() as pasta, \
             patch.dict(os.environ, {'CONFERENCE_NBS_TOKEN': 'nbs-ficticio', 'CONFERENCE_API_TOKEN': ''}), \
             patch('nbs_direto.obter_documentos', side_effect=lambda api,n,**kw: obter_documentos(api,n,pasta=pasta,**kw)), \
             contextlib.redirect_stdout(io.StringIO()):
            nota = consultar_terminal(self.entrada(), api=ConferenceAPI(transporte=enviar))
            validar_correspondencia(nota)
        self.assertEqual(chamadas, ['consultar_xml_nota','consultar_pdf_nota'])
        self.assertFalse(nota.origens['vinculo_veiculo_confirmado'])
        self.assertTrue(nota.origens['nbs_documento_validado'])

    def test_sem_token_nao_solicita_dados(self):
        with patch.dict(os.environ, {'CONFERENCE_NBS_TOKEN': ''}):
            entrada = MagicMock()
            with self.assertRaises(ErroConfiguracao):
                consultar_terminal(entrada)
            entrada.assert_not_called()

    def test_pdf_mostra_apenas_codigos_realmente_localizados(self):
        from notas_conference import ProdutoNota
        nota = solicitar_dados(self.entrada())
        nota.caminho_pdf = Path('somente-mock.pdf')
        nota.produtos = [ProdutoNota(codigo='12345'), ProdutoNota(codigo='99999')]
        reader = MagicMock()
        reader.pages = [MagicMock()]
        reader.pages[0].extract_text.return_value = '12345 PORTA 1 100,00\n0123456 OUTRO ITEM'
        with patch('pypdf.PdfReader', return_value=reader), contextlib.redirect_stdout(io.StringIO()) as saida:
            mostrar_itens(nota)
        self.assertEqual(nota.origens['itens_pdf_encontrados'], ['12345'])
        self.assertIn('12345 PORTA', saida.getvalue())
        self.assertIn('99999: não localizado', saida.getvalue())

    def test_pdf_real_local_com_texto(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        from notas_conference import ProdutoNota
        writer = PdfWriter()
        pagina = writer.add_blank_page(width=595, height=842)
        fonte = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                  NameObject('/Subtype'): NameObject('/Type1'),
                                  NameObject('/BaseFont'): NameObject('/Helvetica')})
        pagina[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
            DictionaryObject({NameObject('/F1'): writer._add_object(fonte)})})
        conteudo = DecodedStreamObject()
        conteudo.set_data(b'BT /F1 12 Tf 50 780 Td (12345 PORTA 1 100,00) Tj ET')
        pagina[NameObject('/Contents')] = writer._add_object(conteudo)
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / 'nota-ficticia.pdf'
            writer.write(caminho)
            nota = solicitar_dados(self.entrada())
            nota.caminho_pdf = caminho
            nota.produtos = [ProdutoNota(codigo='12345')]
            with contextlib.redirect_stdout(io.StringIO()) as saida:
                mostrar_itens(nota)
            self.assertIn('12345 PORTA 1 100,00', saida.getvalue())
            self.assertEqual(nota.origens['itens_pdf_encontrados'], ['12345'])

    def test_fluxo_direto_nao_marca_pecas(self):
        from selecao_pecas_cilia import selecionar_conferidas
        from conferencia_cilia import RelatorioConferencia
        nota = solicitar_dados(self.entrada())
        pagina = MagicMock()
        relatorio = RelatorioConferencia()
        with patch('selecao_pecas_cilia.validar_finalizacao_bloqueada'):
            selecionar_conferidas(pagina, nota, relatorio)
        self.assertFalse(pagina.method_calls)
        self.assertIn('nenhuma peça selecionada', relatorio.avisos[-1])
