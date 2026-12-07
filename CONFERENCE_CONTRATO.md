# Contrato Conference confirmado em 11/11/2026

Fontes: `API_Conference - Leo.docx` atualizado e exemplo de requisição/resposta
fornecido pelo usuário, com confirmações explícitas do escopo e dos campos NBS.
Este arquivo não contém tokens nem cópia dos documentos ou registros reais.

- Operação do cadastro: `consultar_empresas`, conforme o Word. O nome da ação
  continua assim, embora tenha sido abreviado como `consulta_empresas` na conversa.
- `tipo_data` foi removido do Word; não deve ser enviado.
- O exemplo confirma `segmento=S`, `seguradora=0` e datas de minuta vazias.
  Não foi presumida uma tabela de outros valores de segmento.
- Segundo o usuário, não há paginação ou limite de registros nesta consulta.
  Respostas recusadas ou inválidas continuam sendo erros, nunca listas vazias.
- A empresa 52 do exemplo é Audi RP. Não identifica a Atri Ribeirão Preto.

## Escopo manual aprovado

Atualização autorizada em 12/11/2026: o usuário solicitou descoberta da empresa
e seguradora pela combinação exata NF/placa. O fluxo do terminal consulta os
fretes de todas as empresas retornadas pelo cadastro, com o mesmo período e
filtros abaixo, sem limitar por CONFERENCE_EMPRESA_NOME. Não interrompe na
primeira correspondência; ambiguidades exigem escolha explícita e erros impedem
aceitar resultados parciais. Outras notas não são enriquecidas. A seleção da
conta Cilia usa a identidade da empresa encontrada, sem aproximação de nome.
O escopo de empresa única descrito a seguir registra o primeiro teste histórico.

Atri Ribeirão Preto, nome cadastral confirmado pelo usuário para a empresa antes
chamada de Atri Matriz; código 1, ainda resolvido e validado pelo cadastro da API.
Exige correspondência de nome completo única em `consultar_empresas`;
de 01/10/2026 a 11/11/2026 para o primeiro teste. A regra previamente solicitada
é primeiro dia do mês anterior até a data atual em America/Sao_Paulo.

```json
{
  "data_inicial": "01/10/2026",
  "data_final": "11/11/2026",
  "data_inicial_minuta": "",
  "data_final_minuta": "",
  "situacao": "1",
  "checadas": "0",
  "baixadas": "1",
  "segmento": "S",
  "seguradora": "0"
}
```

O código da empresa vem do cadastro; não é inventado. O corpo permanece em
form-data, aceito pelo Word; o exemplo recebido também usa URL-encoded.
O filtro `baixadas=1` não executa baixa. O fluxo não chama operações de escrita.

## Campos do retorno

`dados` contém uma lista de fretes; o cliente extrai esse envelope antes do
mapeamento. Cada nota é localizada por equivalência exata do número, preservando
os zeros na representação humana. Outras NFs não são convertidas nem enriquecidas.

| Campo confirmado | Uso local |
| --- | --- |
| `nota` | Número da NF |
| `serie` | Série |
| `empresa` | Revalidar o código da empresa consultada |
| `empresa_erp` | Código NBS para XML/PDF |
| `cliente` | CPF/CNPJ do cliente, confirmado explicitamente pelo usuário |
| `codigo_seguradora` | Resolver descrição no cadastro de seguradoras |
| `placa` | Comparar com a placa digitada antes de navegar |
| `sinistro` | Identificador de sinistro para cruzamento no Cilia |

`codigo`, `codigo_sinistros`, `pedido_seguradora` e `pedido_sinistro` permanecem
nos dados de origem. Não são atribuídos arbitrariamente ao identificador de
processo/pedido do Cilia. O exemplo não contém produtos nem valores das peças;
eles devem vir do XML validado.

O usuário confirmou `tipo_nf=1` (nota de peças) para o NBS. Com `empresa_erp`,
`cliente`, número e série disponíveis, XML/PDF podem ser consultados pelas
operações documentadas. Não se precisa de `consultar_sinistros_registros` para
obter `empresa_erp` nesse retorno. Se algum campo faltar, registra pendência.

## Limites preservados

Sem seleção automática de outra NF, sem buscas de outros períodos por tentativa,
sem escolher empresa ou processo por aproximação. Conta/processo não confirmado,
XML inválido, documentos ausentes ou leitura incompleta impedem declarar aptidão.
O teste de somente API não abre Cilia. O modo completo continua em leitura e
recusa finalização, checkboxes persistentes e botões de entrega/finalização.
