# Robô Cilia e consultas Conference

## Entrega no Cilia — opção explícita

A leitura Element Plus relaciona `table.el-table__header` e `table.el-table__body`
dentro do mesmo componente `.el-table`; o cabeçalho não precisa estar na tabela
das linhas. Ignora ícones de ordenação ao reconhecer Código, Item e Preço.
O contador pode estar em `.orders-status-select__badge`, ao lado do seletor de status.
Se não reconhecer o preço, relata os cabeçalhos e códigos/descrições encontrados,
sem selecionar itens com preço não validado.

No fluxo direto NBS, a pesquisa aceita a lista em div[4] ou div[5]. Após validar
o pedido da placa, abre o caminhão na terceira coluna de ações e lê a tabela
inteira do contêiner fornecido. O botão de NF anexada não tem prioridade nesse fluxo.
“Marcar como entregue” usa o XPath informado dentro do mesmo pop-up e exige
esse texto no botão. A seleção exige NF do selo, código normalizado e valor líquido
corretos para todos os itens, sem caixas extras selecionadas.

`PERMITIR_FINALIZACAO=false` bloqueia somente o último clique em “Sim, finalizar entrega”.
Com `--finalizar-entrega`, o robô também abre a confirmação, pede nome e data,
preenche e anexa o comprovante; com false deixa essa janela aberta para revisão.
Para preparar tudo sem finalizar:

```powershell
$env:PERMITIR_FINALIZACAO = 'false'
$env:CILIA_MARCAR_CONFERIDAS = 'true'
python robo_cilia.py --camoufox --finalizar-entrega
```

Para executar também o último clique:

```powershell
$env:PERMITIR_FINALIZACAO = 'true'
$env:CILIA_MARCAR_CONFERIDAS = 'true'
python robo_cilia.py --camoufox --finalizar-entrega
```

Essa opção funciona no fluxo direto NBS e exige os tokens NBS e Conference em
variáveis de ambiente. XML/PDF continuam obtidos pelo NBS. A consulta somente
leitura `consultar_empresas` identifica o código Conference pelo CNPJ exato e único
do emitente; `consultar_comprovante_entrega` recebe esse código, número e série.
Não usa o código NBS como código Conference, não consulta fretes nem faz baixa no Conference.
O base64 é validado e salvo como PDF/PNG/JPG para anexar pelo portal Cilia.

Exige correspondência única de todos os itens por NF do selo, código e valor líquido,
sem seleções extras. Abre “Marcar como entregue”, pede nome do recebedor e data
(DD/MM/AAAA) pelo terminal, preenche e anexa o comprovante.
A data é selecionada pelo calendário, navegando mês/ano e clicando no dia
disponível; o robô verifica a data aceita pelo campo. Para anexar, clica na área
de comprovante, envia o arquivo ao seletor aberto e aguarda o sucesso do upload.
A lista de anexos deve mostrar o arquivo concluído pelo nome ou, para uma lista
inicialmente vazia, pela miniatura de imagem em um único item concluído.
O robô reconfere documentos, campos e seleção, clica automaticamente em
“Sim, finalizar entrega”, aguarda o fechamento da confirmação e encerra o navegador.
Com `--verificar-nota` (incluído em `iniciar.ps1`), chama `checar_nota_fiscal`
após o fechamento, usando o código interno da nota no Conference.
Sem `--finalizar-entrega`, permanece o modo que para após selecionar as peças.

## Fluxo atual — conferência semiautomática (Prompt 4)

O comando padrão agora usa entrada direta NBS: `python robo_cilia.py --camoufox`.
Solicita placa, série, CPF/CNPJ do cliente, tipo_nf, código NBS (empresa_erp)
e número da NF. Usa somente CONFERENCE_NBS_TOKEN para XML/PDF; não consulta
fretes, cadastro Conference ou comprovante. Valida número, série e destinatário
do XML e identifica a conta Cilia pelo CNPJ do emitente do XML.
Mostra os itens e valores do PDF e do Cilia. Exige o mesmo código normalizado e
o valor líquido exato em centavos no mesmo item. Remove dos códigos tudo que não
seja A–Z ou 0–9, usa maiúsculas e preserva zeros iniciais. Não confunde O/0 ou I/1.
A descrição serve ao relatório. Código ausente e colisões após normalização bloqueiam.
O leitor identifica a coluna de total/líquido na seção de produtos do PDF e
confirma a base líquida com vProd menos vDesc de cada item do XML. Não confunde
valor unitário, total bruto, rodapé e total da NF. PDF digitalizado ou layout não
reconhecido bloqueia a seleção, sem inventar preços ou declarar leitura completa.
A placa é entrada manual, não evidência retornada pela API. Após a autorização
mais recente, o fluxo lê cada linha pelos XPaths fornecidos e pode selecionar
o checkbox quando o selo verde da linha informar a mesma NF digitada e o valor
líquido exato e o código normalizado tiverem correspondência única no PDF e no Cilia.
Lê cada selo uma única vez por hover e relata a NF da linha. Após comparar código
e valor e selecionar as peças, continua sem abrir novamente os cards. Antes da
entrega verifica a identidade e os dados das linhas e os checkboxes selecionados.
O card valida somente o número da NF: seu valor pode ser o total da nota.
O valor individual comparado ao líquido do item no PDF vem da coluna Preço da tabela.
Lê os tooltips Element Plus por `role="tooltip"` e pelo vínculo `aria-describedby`,
sem depender de `/html/body/div[13]`. Ignora tooltips ocultos e espera o conteúdo
de NF/valor estabilizar antes de ler o próximo card.
NF diferente, tooltip ausente ou sem associação verificável deixam a linha desmarcada.
Aceita os contêineres fornecidos em div[4] e div[5], percorrendo todas as linhas
e verificando a completude da tabela. Não exige ID de linha inventado: fixa os
elementos reais e revalida todas as linhas antes de cada clique. Conta/processo
e leitura das linhas devem estar confirmados. Códigos normalizados repetidos, PDF sem seção
identificável, tabela incompleta ou marcador sem associação verificável ao
checkbox não liberam marcação. `CILIA_MARCAR_CONFERIDAS=false` mantém prévia;
use `true` para selecionar. Preço igual com código diferente não libera seleção.
Preços repetidos podem ser associados quando os códigos são distintos e únicos.
No seletor Element Plus sem contador, percorre até o fim das áreas de rolagem
e exige estabilidade das linhas. Paginação visível, linhas removidas ou recicladas
e leitura incompleta bloqueiam. Para avançar, todos os itens do PDF devem corresponder
a linhas da mesma NF, sem seleções extras. Quando existe contador, ele também é validado.
Sem `--finalizar-entrega`, para depois da seleção; nunca clica em “Marcar como
entregue”. Resultados ambíguos e conta não identificada continuam bloqueados.
Para obter somente documentos: `python robo_cilia.py --somente-api`.
O fluxo antigo permanece disponível com `--via-fretes`.
Os parágrafos históricos abaixo descrevem a integração anterior.

Após selecionar a empresa, aguarda até 30 segundos pelos controles de pesquisa.
O XPath configurado é preservado quando identifica pesquisa; se a posição mudou,
localiza um único botão visível com `i[data-name="search"]`, conforme HTML real
fornecido. Ícones ambíguos não liberam cliques. Revalida o botão antes de clicar
e só envia Buscar se pertencer ao mesmo formulário da placa e a placa permanecer
igual à entrada. O teste local em Camoufox cobre lupa, campo, Buscar, resultado,
abertura da tabela e seleção por PDF, sem acionar entrega. A sessão real do
usuário não é acessível pela conexão de navegador desta execução.
Validação desta revisão: suíte completa com 310 testes aprovados, incluindo
a sequência de pesquisa/tabela/checkboxes em Camoufox com páginas locais.

Abertura do pop-up: prefere o XPath absoluto da tabela fornecido pelo usuário
(`CILIA_SELETORES.tabela_pecas`) e verifica que ela pertence ao pop-up confirmado.
Isso distingue a tabela de peças de outras tabelas de layout. Aguarda o tempo
de carregamento e captura novamente o elemento; ambiguidades transitórias são
aguardadas até o timeout, sem repetir o clique. Se continuar ambíguo, não marca.
A extração do PDF preserva o layout das colunas. Na regra atual, lê o valor
líquido pelo cabeçalho; não usa código ou descrição para associar itens ao Cilia.
O contêiner `/html/body/div[4]/div/div[4]/div/div/div` restringe a leitura e a
rolagem. Linhas de detalhes expandidos não são contadas novamente. Itens fora
da área visível são lidos no DOM; a rolagem pode carregar novas linhas. O total
do portal deve coincidir com as linhas lidas antes de qualquer marcação. Se
paginação/virtualização impedir comprovar a leitura completa, não marca.

Diagnóstico pontual: `python robo_cilia.py --diagnostico-api --empresa "Euro Matriz"`.
Informe NF e placa quando solicitado. Resolve somente essa empresa por nome
completo e executa uma consulta de fretes com os filtros manuais atuais. Mostra
filtros, quantidade de registros com a NF antes de filtrar placa e resultado da
comparação; não revela outra placa, documentos ou registros de outras notas.
Não consulta seguradoras, XML/PDF/comprovante, não abre Cilia e não escreve dados.
Se a NF não vier, não presume qual filtro a excluiu. Retorno 0 indica diagnóstico
com NF/placa localizada, não conferência de peças aprovada; 1 indica pendência.

As mensagens de progresso de cada requisição da API ficam ocultas por padrão.
Para diagnóstico, `CONFERENCE_PROGRESSO_DETALHADO=1` reativa essas mensagens.
Quando a NF/placa não é localizada, mostra uma mensagem curta e não imprime
o relatório de conferência vazio. O Word exige empresa em consultar_fretes e
não documenta consulta global nem uma operação única para todos os documentos.

Atualização posterior autorizada pelo usuário: o fluxo agora pode selecionar
checkboxes de itens efetivamente conferidos, sem iniciar entrega ou finalizar.
`CILIA_MARCAR_CONFERIDAS=false` mantém somente o relatório; o padrão atual é
selecionar apenas os itens elegíveis. A seleção exige XML validado, contexto
da empresa/processo, leitura completa, valores/quantidades compatíveis e vínculo
único entre linha e checkbox. Revalida a tabela e a linha antes de selecionar.
Itens divergentes, ambíguos ou com dados insuficientes não são marcados.
Os trechos históricos dos Prompts 3 e 4 abaixo descrevem o modo anterior.

Após pesquisar, a tela sem `aria-busy` pode avançar quando houver uma lista nova
ou resposta de consulta concluída, estabilidade por cinco segundos, e placa e
identificador forte (por exemplo, sinistro) confirmados. A lista antiga sozinha
não libera o clique. Após abrir o botão de peças, aguarda no mínimo cinco segundos.
Na tabela, lê colunas pelos cabeçalhos confirmados e a contagem “Nota Fiscal Anexada”.
O cabeçalho genérico “Preço” é exibido sem presumir valor unitário/total ou líquido/bruto.
Se faltarem valores com semântica confirmada, IDs estáveis ou prova de completude,
o relatório fica incompleto e nenhum checkbox desse item é selecionado.

Instale as dependências com `python -m pip install -r requirements.txt`.
Execute `powershell -ExecutionPolicy Bypass -File .\iniciar.ps1` ou:

```powershell
$env:MODO_SELECAO_NF = 'manual'
$env:PERMITIR_FINALIZACAO = 'false'
python robo_cilia.py --camoufox
```

O contrato da API foi atualizado com o Word corrigido e a requisição/resposta
fornecidas pelo usuário. O fluxo manual localiza a combinação exata NF/placa
entre todas as empresas retornadas pelo cadastro. Não usa CONFERENCE_EMPRESA_NOME
para limitar essa descoberta. Empresa e seguradora vêm do registro e dos cadastros;
a conta do Cilia continua sendo validada por CNPJ ou mapeamento explícito comprovado.
Consulta todas as empresas antes de decidir, para detectar duplicidades, sem
enriquecer outras notas. Uma consulta recusada impede aceitar resultado parcial.
Mantém o período solicitado (primeiro dia do mês anterior até hoje) e os filtros
documentados de situação; não faz busca histórica ilimitada nem inventa valores.
Os testes continuam locais: ainda não houve validação desta revisão em produção.
Validação anterior: suíte completa com 251 testes aprovados, incluindo
testes legados, espera dos resultados, leitura da tabela e seleção protegida.

O terminal solicita `Informe o número da NF:` e depois `Informe a placa do veículo:`.
Ambos são obrigatórios. A NF permanece uma string, com zeros à esquerda; a
equivalência numérica é usada apenas na comparação. A grafia da API fica em
`origens['numero_api']`. Aceita placas brasileiras antigas (`ABC-1234`) e Mercosul
(`ABC1D23`), com ou sem hífen e letras minúsculas; a pesquisa usa a forma normalizada.

O robô consulta os cadastros de empresas e seguradoras e os fretes das empresas
do cadastro, conforme autorização de descoberta por NF/placa. A API não
documenta filtro de número em `consultar_fretes`: a NF é filtrada localmente, sem
enviar um parâmetro `nota` inventado. A unicidade vale somente para os registros
retornados; o usuário confirmou que não há paginação nem limite de registros.
Erros ou estruturas desconhecidas interrompem a
consulta, sem tratar um retorno incompleto como lista vazia. `codigo=0` significa
consulta recusada, não necessariamente NF inexistente.

Se houver várias notas, o terminal apresenta os identificadores disponíveis para
selecionar o registro exato. Se esses dados forem insuficientes para distinguir os
registros, a execução para. Nunca escolhe a primeira nota arbitrariamente.

Depois consulta os documentos possíveis. O padrão abre Camoufox visível em
`https://sistema.cilia.com.br/users/sign_in`, preservando o login, a detecção de
sessão e o tratamento manual do CAPTCHA existentes. A empresa é identificada
por CNPJ exato; na falta de correspondência verificável por esse campo, pode usar
mapeamento explícito entre IDs com origem comprovada ou nome completo normalizado
inequívoco. Um CNPJ conhecido contraditório sempre bloqueia a escolha. A seguradora
não participa da identificação da empresa operacional.

Compara a placa digitada com a retornada pela API antes de abrir o Cilia. Placas
divergentes, ausentes ou inválidas bloqueiam a navegação dependente desse vínculo.
A placa digitada nunca preenche uma lacuna da API como se fosse evidência.
Os dados já obtidos são preservados no relatório parcial; não se buscam documentos
de um registro cuja correspondência falhou. Após confirmar a equivalência, pesquisa
a placa informada, sem selecionar outros processos automaticamente.
A leitura da conta já aberta exige seletores confirmados de CNPJ ou
ID; sem eles, a pesquisa fica bloqueada. Se a conta divergir, não existe um
mecanismo de troca validado neste projeto: abra a seleção de empresas pelo
portal e execute novamente. Não faz logout nem usa links de troca presumidos.

O fluxo lê e confere a tabela, mostra o relatório e mantém o
pop-up visível até o usuário fechar a aba ou interromper. Em caso de falha de navegação,
também preserva a sessão para conferência. A seleção de checkboxes é limitada
pela autorização descrita acima; não inicia entrega, não finaliza nem realiza
baixa no Cilia/Conference. O antigo acesso ao Conference pelo navegador permanece
nos módulos existentes, mas não é chamado pelo novo fluxo principal.

Antes da abertura do navegador, o fluxo consulta empresas, seguradoras, fretes,
XML, PDF e comprovante em sequência. Cada tentativa HTTP agora mostra a operação,
o timeout de rede e o tempo decorrido. Em esperas superiores a dez segundos,
`[PROGRESSO] Aguardando:` identifica a etapa; o acompanhamento não faz novas
consultas nem imprime tokens ou conteúdo dos documentos. A abertura do Camoufox
também recebe esse acompanhamento, incluindo sua importação e inicialização.
Os timeouts e limites de tentativas da API permanecem os existentes.

O relatório contém NF, série, as duas placas, vínculo confirmado, empresa,
seguradora, processo confirmado e documentos disponíveis. Para cada item mostra
código, descrição, quantidades, valores unitários/totais na NF e no Cilia,
classificação e motivos. O resumo termina em `APTA PARA REVISÃO E FINALIZAÇÃO`,
`COM PENDÊNCIAS` ou `CONFERÊNCIA INCOMPLETA`. Aptidão significa somente uma prévia
para revisão humana, nunca execução de entrega. Caixas desmarcadas permanecem
desmarcadas e são informadas como observação, pois a prévia não exige gravá-las.
As demais validações de associação, integridade, documentos e completude continuam
obrigatórias. Falhas mostram a etapa interrompida e os dados disponíveis.

`PERMITIR_FINALIZACAO=true` continua sendo recusado. Botões com rótulo de entrega
ou finalização, como `Marcar como entregue`, são bloqueados antes do clique.
Se esse for o único caminho para a tabela real, será necessário obter um acesso
de leitura auditado; o robô não tentará contornar o bloqueio.

Para executar a verificação prévia de uma validação somente de API, sem abrir o Cilia:

```powershell
python robo_cilia.py --somente-api
```

O modo `--somente-api` verifica os dois tokens sem exibi-los, solicita NF e placa,
consulta somente a empresa autorizada e tenta obter os documentos da nota exata.
Imprime o relatório dos dados obtidos e encerra sem abrir navegador. A situação
`CONFERÊNCIA INCOMPLETA` é esperada neste modo: as peças do Cilia não foram lidas,
mesmo quando a consulta API termina com sucesso.

O contrato confirmado está em [CONFERENCE_CONTRATO.md](CONFERENCE_CONTRATO.md).
`tipo_data` foi removido e é recusado pelo cliente. O padrão manual autorizado é:

- Empresa: `Atri Ribeirão Preto` (código 1 confirmado pelo usuário), por nome completo normalizado único no cadastro. O código continua sendo obtido da API.
- Período da NF: primeiro dia do mês anterior até hoje em America/Sao_Paulo.
- Datas de minuta: ambas vazias, conforme o exemplo aprovado.
- `situacao=1`, `checadas=0`, `baixadas=1`, `segmento=S`, `seguradora=0`.

`baixadas=1` é um filtro de consulta e nunca executa uma baixa.
`CONFERENCE_EMPRESA_NOME` permite informar a grafia completa confirmada no cadastro.
Se não houver correspondência única, nenhum frete é consultado. A configuração
opcional `CONFERENCE_FILTROS_MANUAIS` exige todos os campos do escopo acima, com
as datas no formato DD/MM/AAAA. Valores diferentes são recusados na verificação
prévia. Configurações antigas com `tipo_data` devem ser removidas.

`CONFERENCE_MAPEAMENTO_FRETES` é opcional: quando ausente ou vazio, usa o retorno
confirmado (`nota`, `serie`, `placa`, `empresa_erp`, `cliente`, `codigo_seguradora`,
`sinistro`). Não atribui o código interno do frete a um processo do Cilia.
O usuário confirmou `cliente` como CPF/CNPJ e `tipo_nf=1` para notas de peças; estes
campos são enviados ao NBS junto com `empresa_erp`, nunca com o código Conference.
Não é necessária uma operação de sinistros não documentada para obter esse código.

Os tokens devem continuar nas variáveis de ambiente da mesma sessão do terminal.
O Word com credenciais permanece ignorado pelo Git. Não copie tokens para código,
comandos salvos ou relatórios. Nenhum exemplo dos testes contém credenciais reais.

## Prompt 2 — empresa, pedido e tabela de peças

`consultar_nota_terminal()` retorna `DadosNotaFiscal` antes de abrir o navegador.
`preparar_empresa_nota()` escolhe a empresa sem menu no fluxo normal e
`executar_fluxo_completo(..., dados_nota=nota)` passa o objeto completo à pesquisa.
Os campos opcionais `identificador_sinistro`, `identificador_orcamento` e `cliente`
também podem ser mapeados em `CONFERENCE_MAPEAMENTO_FRETES` após confirmar suas
origens. São campos do modelo local, não novos parâmetros enviados à API.

Para correspondência entre IDs comprovada, a configuração local
`CILIA_MAPEAMENTO_EMPRESAS` é um objeto JSON: cada chave é o código Conference e
cada valor contém exatamente `id_cilia` e `origem`. A origem deve identificar o
cadastro/referência que comprova a correspondência. Não se presume igualdade
entre IDs Conference e Cilia. Não configure esse mapa por aproximação de nomes.
Nomes só são comparados integralmente, sem remover sufixos empresariais ou usar
substrings. Ambiguidades mostram as candidatas e interrompem antes do pedido.

`cilia_consulta.py` reutiliza os XPaths fornecidos para abrir a pesquisa, preencher
a placa, clicar no botão Buscar e abrir o botão do processo. A placa antiga e a
Mercosul são aceitas com ou sem hífen e em caixa diferente para comparação.
O texto original é enviado ao campo; se uma máscara modificar o valor, para
antes da busca para evitar alteração silenciosa. Não pede placa no terminal nem
usa Enter como substituto do botão Buscar.

O carregamento precisa de uma evidência explícita de conclusão: `aria-busy=false`
na lista, quando o portal fornecer esse atributo, ou um seletor confirmado de
`resultados_prontos`. Um cartão visível sozinho não comprova que todos os resultados
chegaram. A espera consulta o estado a cada até 250 ms nos primeiros cinco segundos,
depois até 500 ms, respeitando o limite total. Não repete o envio da busca.

Cada cartão precisa informar a placa e, quando fornecidos pela NF, os identificadores
de processo/pedido/sinistro/orçamento. A leitura padrão aceita linhas rotuladas
como `Placa:`, `Processo:` e `Pedido:`; esses rótulos ainda precisam ser confirmados
no DOM real. Se o layout não os utilizar, configure seletores explícitos dos campos.
Seguradora e cliente, quando disponíveis, também são cruzados por igualdade.
Registros com dados faltantes que impeçam desambiguação bloqueiam a escolha. Não
seleciona o primeiro pedido de uma placa com vários processos. Revalida a lista
após a pausa visual e usa o mesmo nó DOM do botão, evitando abrir outro registro
se a lista for reordenada.

As opções de `CILIA_SELETORES` são configurações do DOM do Cilia, nunca campos da
API. É um objeto JSON com apenas as opções necessárias:

| Opção | Uso |
| --- | --- |
| `pesquisar`, `placa`, `buscar` | Seletores da pesquisa; padrões pelos XPaths fornecidos. |
| `lista_resultados` | Contêiner da lista; padrão pelo XPath fornecido. |
| `cartao` | Seletor relativo à lista, padrão `xpath=./a`. |
| `abrir_resultado` | Seletor do botão relativo ao cartão, pelo XPath fornecido. |
| `abrir_resultado_nf_anexada` | Botão alternativo da quarta coluna de ações, relativo ao cartão validado; priorizado quando visível. |
| `resultados_prontos`, `sem_resultados` | Sinais de conclusão e vazio confirmados no DOM; opcionais. |
| `campos_resultado` | Objeto campo→seletor relativo ao cartão. Aceita placa, identificadores, seguradora, CPF/CNPJ do cliente e cliente. |
| `popup`, `tabela` | Seletores do pop-up e de sua tabela, esta relativa ao pop-up. |
| `conta_atual_cnpj`, `conta_atual_nome`, `conta_atual_id` | Seletores do texto da identidade da conta autenticada. |
| `timeout_resultados_ms`, `timeout_popup_ms` | Limites inteiros em ms; padrões 30000 e 15000. |

Não há seletores presumidos para a identidade da conta atual. O padrão de pop-up
reconhece convenções explícitas de diálogo (`role=dialog`, `aria-modal=true` ou
modal Bootstrap visível), com uma única tabela visível. Se essas convenções não
existirem, é necessário confirmar o seletor real. Um pop-up já aberto não é
aceito como resultado da nova pesquisa. Falha na abertura não repete o clique.

Esta etapa foi implementada e testada com HTML local. Não houve acesso ao Cilia
real. Ainda faltam confirmar os sinais de carregamento, os campos dos cartões,
a identidade da conta ativa e o contêiner da tabela no DOM de produção.
O escopo autorizado e o contrato corrigido da API também são verificados no
fluxo normal antes de qualquer chamada real. `tipo_data` não é mais aceito.

## Prompt 3 — conferência da NF e das peças

Após abrir o pop-up, `executar_fluxo_completo()` chama `conferir_pedido()` e guarda
o relatório em `page._relatorio_conferencia`. A tela final continua sendo o Cilia.
Não abre o XML em outra aba nem solicita recebedor/data/anexo. A comparação está
separada em `conferencia_pecas.py`, a leitura do DOM em `leitura_pecas_cilia.py` e
a validação de documentos/relatório em `conferencia_cilia.py`.

Proteção obrigatória, inclusive antes da consulta à API:

```powershell
$env:PERMITIR_FINALIZACAO = 'false'
$env:MODO_SELECAO_NF = 'manual'
python robo_cilia.py --camoufox
```

A execução pergunta somente a NF no fluxo normal; continua respeitando as
pendências do fornecedor que ainda impedem chamadas reais. Configurar
`PERMITIR_FINALIZACAO=true` não habilita ações: encerra com erro. Não existem
funções de finalização no fluxo de conferência.

### Campos da tabela e completude

O código da peça usa o caminho relativo `./td[4]/div/span`, derivado do XPath
fornecido para a primeira peça. A leitura percorre todas as linhas `./tbody/tr`,
incluindo as fora da área visível. Não limita a conferência a `tr[1]`.

Descrição, quantidade, valor unitário e valor total **não tiveram suas colunas
confirmadas no portal real**. Configure seletores relativos à linha em
`CILIA_CONFERENCIA`, um objeto JSON com estas opções:

| Opção | Função |
| --- | --- |
| `linhas`, `codigo` | Seletores relativos à tabela e à linha. Possuem os padrões acima. |
| `descricao`, `quantidade`, `valor_unitario`, `valor_total` | Campos da linha; sem índice ou coluna presumida. |
| `atributo_id_linha` | Atributo de identidade estável; padrão `id`. |
| `id_linha` | Alternativa: seletor do identificador textual da linha. |
| `checkbox` | Controle nativo/ARIA da própria linha; padrão `input[type=checkbox], [role=checkbox]`. |
| `pronto` | Sinal de carregamento concluído relativo ao pop-up; sem ele, exige `aria-busy=false` na tabela. |
| `total_linhas` | Seletor do total exato de peças, expresso somente por dígitos. |
| `fim_lista` | Alternativa de prova de completude: marcador confirmado de fim da lista. |
| `campos_totais` | Mapeamento nome de campo NF-e → seletor do total equivalente no pop-up. |
| `timeout_ms`, `max_paginas` | Limites de leitura; padrões 10000 ms e 100 páginas. |

Esses seletores são configurações locais, não campos novos da API. A tabela deve
pertencer ao pop-up identificado pelos seletores do Prompt 2. Os nós DOM da tabela
e do pop-up são vinculados ao processo no momento da abertura; substituição desses
elementos interrompe a conferência até nova identificação. IDs duplicados,
checkbox compartilhado, linha alterada ou campo obrigatório ilegível impedem
declarar a leitura completa. Um `span` estilizado do checkbox não é tratado como
prova de estado: lê o controle nativo ou `aria-checked`, sem clicá-lo.

Sem `total_linhas` ou `fim_lista` confirmado, a conferência não presume que todas
as peças foram carregadas. Paginação/virtualização com itens fora do DOM exige
um adaptador de consulta auditado, injetado no argumento `paginar` da leitura.
O fluxo normal não fornece esse adaptador nem inventa seletores de próxima
página. Até validar esse mecanismo no portal, uma lista incompleta resulta em
FALHA NA CONFERÊNCIA. Há testes de múltiplas páginas e linhas textualmente iguais
com IDs diferentes usando um adaptador exclusivamente local.

### Comparação e documentos

O XML local é relido, validado contra número, série e CNPJ emitente esperados e
comparado ao hash registrado no download, quando disponível. Também verifica o
cliente quando esse documento foi obtido pela API. Arquivo de outra NF, alterado,
ausente ou sem itens únicos não justifica qualquer marcação. A lista de produtos
em memória não é usada como substituta de um XML sem comprovação.

Os códigos são comparados integralmente, normalizando apenas caixa ASCII e
espaços externos; zeros, hífens e caracteres significativos são preservados.
Quantidade exige igualdade exata. Valores são `Decimal`, com comparação em
centavos (`ROUND_HALF_UP` para as casas extras de preços unitários). A leitura
do Cilia aceita valores brasileiros como `R$ 1.234,56`, sem usar `float`.
Diferença de descrição que ultrapasse caixa/acentuação/pontuação é classificada
como AMBÍGUA para revisão complementar, sem associação por semelhança.

Para códigos repetidos, calcula associações um a um e só confirma pares que
permanecem em todas as associações máximas compatíveis com os dados. Não reutiliza
a ocorrência da NF nem divide/agrega quantidades por suposição. Grupos incompletos
ou grandes demais ficam pendentes. Divergências de quantidade e valor podem
ser registradas simultaneamente; quantidade tem prioridade na classificação.

A tolerância padrão é `0.00`. Uma alteração explícita exige as variáveis
`CONFERENCIA_TOLERANCIA_MONETARIA` (decimal com ponto, em centavos) e
`CONFERENCIA_JUSTIFICATIVA_TOLERANCIA`. Ambas são mostradas no relatório. Essa
tolerância se aplica aos valores dos produtos, não oculta divergências de totais.

O XML também preserva os campos realmente presentes em `ICMSTot` e o `indTot` de
cada produto. Quando possível, compara a soma dos itens que compõem o total com
`vProd`, além dos totais equivalentes mapeados no Cilia. Não presume que a soma
das peças deve ser igual a `vNF`: frete, seguro, descontos, impostos e despesas
podem explicar a composição. Campos ausentes são explicitamente informados.
O PDF permanece como apoio à revisão humana; não há OCR nem substituição do XML.

O comprovante é validado por assinatura de tipo, integridade do arquivo e vínculo
registrado com empresa Conference/NF/série da consulta exata. Seu conteúdo visual
não é declarado verificado. Arquivos antigos sem esse vínculo ou alterados ficam
pendentes; não são vinculados pelo nome do arquivo. Os documentos permanecem no
disco, sem reconsultar outras notas e sem anexar nada ao portal.

### Checkboxes e resultado

O comportamento real de gravação dos checkboxes ainda não foi auditado. Portanto
o modo atual é **somente leitura**: mostra as caixas aptas, não marca nem desmarca
nenhuma, e preserva seleções preexistentes mesmo quando divergentes. Não tenta
inferir ausência de gravação pela falta de um handler inline, pois pode haver
eventos delegados ou chamadas assíncronas. Não há flag para contornar essa proteção.

O checkbox fica associado ao ID estável da linha e ao controle único da própria
linha. A aptidão exige código, quantidade, valores e associação sem ambiguidade.
Uma caixa apta ainda desmarcada gera pendência de auditoria; uma seleção preexistente
em item divergente também exige revisão. Leitura/contexto incompletos não produzem
caixas aptas.

O relatório no terminal apresenta identificação da NF, documentos, campos do
Cilia encontrados, quantidades lidas, item por item, valores de ambos os lados,
estado preservado das caixas, composição dos totais, divergências e motivos.
Os resultados possíveis e códigos de saída são:

- `APTA PARA REVISÃO E FINALIZAÇÃO` — código 0; apenas aptidão para revisão humana,
  nunca representa entrega realizada. Exige verificações obrigatórias completas,
  comprovante vinculado e nenhuma pendência relevante.
- `COM PENDÊNCIAS` — código 2; inclui caixas aptas que não foram marcadas devido
  à auditoria ausente, documentos ou divergências.
- `FALHA NA CONFERÊNCIA` — código 1; leitura, contexto ou XML não comprovados.

O pop-up é preservado nos três estados. Não há cliques em Marcar como entregue,
Salvar, Finalizar ou Confirmar, nem envio do formulário. O estado de prontidão não
altera `PERMITIR_FINALIZACAO=false`. A API, Camoufox e DOM de produção continuam
dependendo das validações documentadas nos Prompts 1 e 2.

## Tokens e configuração protegida

O arquivo `API_Conference - Leo.docx` contém credenciais e está ignorado pelo Git.
O programa não extrai tokens dele, não os modifica e não os salva no projeto.
Não coloque o Word, tokens ou respostas reais da API em commits.

São dois valores diferentes no documento:

- `CONFERENCE_API_TOKEN`: token das seções 1 a 4, usado para empresas,
  seguradoras, fretes e comprovante de entrega.
- `CONFERENCE_NBS_TOKEN`: token das seções 5 e 6, usado para XML/PDF no NBS.

Configure na sessão PowerShell, sem digitar o segredo como parte de um comando
que ficará no histórico:

```powershell
$tokenConference = Read-Host 'Token Conference (seções 1 a 4)' -AsSecureString
$env:CONFERENCE_API_TOKEN = [System.Net.NetworkCredential]::new('', $tokenConference).Password
$tokenNbs = Read-Host 'Token NBS (seções 5 e 6)' -AsSecureString
$env:CONFERENCE_NBS_TOKEN = [System.Net.NetworkCredential]::new('', $tokenNbs).Password
$env:MODO_SELECAO_NF = 'manual'
```

As variáveis do processo contêm os valores necessários à chamada HTTP; eles não
são impressos nem incluídos nos logs. Não há carregamento automático de `.env`.
Os logins de navegador existentes não são tokens da API e continuam intactos:
`.secrets/cilia.bin` e `.secrets/conference.bin`, protegidos pelo DPAPI e vinculados
ao usuário Windows que os salvou. `CILIA_LOGIN`/`CILIA_SENHA` e
`CONFERENCE_LOGIN`/`CONFERENCE_SENHA` têm prioridade sobre esses arquivos.

## Mapeamento obrigatório do retorno de fretes

O Word só diz "JSON com os dados do frete". Não descreve os nomes de seus campos.
Por isso a execução de ponta a ponta depende de um exemplo anonimizado ou esquema
confirmado pelo fornecedor. Nenhum nome de campo de frete foi presumido.

Configure `CONFERENCE_MAPEAMENTO_FRETES` com um objeto JSON que contenha `campos`
e, opcionalmente, `caminho_registros`. Os caminhos seguem JSON Pointer a partir
de `dados` (para a coleção) e de cada registro (para os campos). `dados` pode ser
uma lista, um registro ou uma string contendo JSON; envelopes exigem caminho
explícito. Campos opcionais ausentes ficam como `None`; número ausente é erro.

Exemplo de estrutura de configuração — **os caminhos abaixo são marcadores, não
campos confirmados da API; substitua-os pelo esquema fornecido**:

```powershell
$env:CONFERENCE_MAPEAMENTO_FRETES = '{"campos":{"numero":"/CAMPO_REAL_NUMERO","serie":"/CAMPO_REAL_SERIE","placa":"/CAMPO_REAL_PLACA","codigo_seguradora":"/CAMPO_REAL_SEGURADORA","empresa_erp":"/CAMPO_REAL_EMPRESA_NBS","cpf_cnpj_cliente":"/CAMPO_REAL_DOCUMENTO_CLIENTE","tipo_nota":"/CAMPO_REAL_TIPO"},"caminho_registros":""}'
```

`numero` é obrigatório. Os demais campos aceitos são `serie`, `placa`,
`codigo_seguradora`, `empresa_erp`, `cpf_cnpj_cliente`, `tipo_nota`,
`identificador_processo`, `identificador_pedido`, `identificador_sinistro`,
`identificador_orcamento` e `cliente`. A empresa Conference, seu nome e
CNPJ vêm de `consultar_empresas` e do escopo da consulta. A seguradora vem do
cruzamento do código mapeado com `consultar_seguradoras`. No contrato padrão,
`tipo_nota=1` representa o escopo de notas de peças confirmado pelo usuário.
Em um mapeamento alternativo, o campo precisa de uma origem confirmada.

Opcionalmente, `CONFERENCE_FILTROS_MANUAIS` aceita o objeto completo do escopo
aprovado descrito no início deste arquivo. Não aceita `nota`, `empresa` (obtida
do cadastro) ou `tipo_data`. Sem configuração, usa o escopo aprovado e o período
do primeiro dia do mês anterior até hoje. Não pesquisa fora desse conjunto por
tentativa e não transforma recusa da API em NF inexistente.

## Operações implementadas

Todas usam POST em `https://conference.atri.com.br/integra/ws.php`, headers `acao`
e `token`, e multipart/form-data nas operações com campos. Empresas e seguradoras
não enviam campos no corpo. O cliente aceita exclusivamente estas consultas:

- `consultar_empresas`: códigos, descrição e CNPJ.
- `consultar_seguradoras`: códigos e descrição.
- `consultar_fretes`: filtros do Word corrigido e do exemplo confirmado pelo usuário.
- `consultar_comprovante_entrega`: empresa Conference, nota e série.
- `consultar_xml_nota`: CPF/CNPJ do cliente, nota, série, tipo e empresa NBS.
- `consultar_pdf_nota`: os mesmos identificadores NBS.

Há timeout de 30 segundos por chamada e no máximo duas tentativas, limitadas a
falhas de rede, timeout e HTTP 502/503/504. HTTP 401/403 é autenticação/acesso;
outros erros HTTP, `codigo=0`, código desconhecido e JSON inválido são distintos.
O documento não define código JSON específico para token inválido ou ausência de
resultados: o cliente não inventa essa classificação. Mensagens brutas da API
não são mostradas porque podem conter segredos. Redirecionamentos são bloqueados
para não encaminhar o token a outro destino. Respostas têm limite de tamanho.

## Documentos e modelo para a próxima etapa

`DadosNotaFiscal` e `ProdutoNota` estão em `notas_conference.py`. O modelo guarda
empresa, seguradora, placa, identificadores disponíveis, documentos, produtos,
valores decimais, dados brutos do frete, origem de cada campo e pendências.
`consultar_nota_terminal()` retorna esse objeto antes de qualquer seleção de
empresa ou pesquisa. `executar_fluxo_completo(..., dados_nota=nota)` o recebe e
o disponibiliza em `page._dados_nota_cilia` para a próxima etapa.

XML, PDF e comprovante são salvos somente após decodificação estrita de base64 e
validação do tipo, em `notas_fiscais/`, com UUID e criação exclusiva (sem
sobrescrever). XML usa `defusedxml`, recusa DTD/entidades e respeita o namespace
NF-e. Extrai produtos, quantidades, preços, total, emitente e destinatário.
Confere número, série, CNPJ emitente e documento do cliente contra a NF escolhida.
XML de outra nota é rejeitado; não existe fallback para outra NF. O número com
zeros permanece no modelo; a representação do XML fica registrada em `origens`.

PDF é documento complementar: valida a assinatura e o marcador final e preserva
para conferência, sem alegar ter conferido visualmente seu conteúdo. Comprovantes
PDF, PNG ou JPEG são preservados para uma etapa futura. O envelope do comprovante
não é especificado no Word; uma string base64 é aceita diretamente. Se houver um
objeto com o binário, configure seu JSON Pointer em
`CONFERENCE_CAMINHO_COMPROVANTE` após confirmar o campo real. Formatos ou envelopes
não reconhecidos geram pendência, sem adivinhar chaves.

XML/PDF precisam de `empresa_erp`, CPF/CNPJ do cliente, série e tipo. Na ausência
desses dados, não são chamados e a pendência indica exatamente o que falta.
Não há substituição de `empresa_erp` pelo código da empresa Conference.
`empresa_erp` vem diretamente do retorno confirmado de fretes.
`consultar_sinistros_registros` continua sem contrato e não foi implementado.

## Consulta geral e relatório — desativados no fluxo normal

`consultar_fretes_elegiveis` é separado do fluxo manual. Por padrão, sua execução
é bloqueada (`habilitada=False`). Mesmo habilitada, exige
`escopo_confirmado=True`. Não faz parte da autorização de consulta manual da
Atri Ribeirão Preto e não é chamada pelo robô. O argumento legado `tipo_data_confirmado`
é recusado quando preenchido.
Esses argumentos são configurações locais; não são parâmetros novos da API.

Quando essas informações estiverem confirmadas, a função consulta cada empresa
do cadastro, consolida retransmissões idênticas por empresa e envia:

- Inicial da nota e da minuta: primeiro dia do mês anterior.
- Final da nota e da minuta: dia atual em `America/Sao_Paulo`, inclusive na virada
  de ano. Exemplo para 11/11/2026: 01/10/2026 até 11/11/2026.
- `situacao=1`, `checadas=0`, `baixadas=0`, `segmento=S`, `seguradora=0`.

Os IDs de seguradoras são consultados na API. Filtra localmente por aliases
exatos normalizados de Tokio Marine, Bradesco Seguros, Allianz e Mapfre. Não usa
substrings nem aceita automaticamente seguradoras desconhecidas. Aliases novos
precisam ser revisados na lista fechada. `gerar_relatorio(notas, pasta)` produz CSV
UTF-8 com BOM e separador `;`, nome único, em `relatorios_conference/`. Não consulta
a API, não executa baixas e nunca é chamado automaticamente pelo robô.

O Word ainda duplica `seguradora` e cita uma operação de intermediadoras sem
contrato. O fluxo manual usa apenas `seguradora=0` e `segmento=S` do exemplo
explicitamente aprovado; não consulta intermediadoras nem presume outros valores.

`MODO_SELECAO_NF` só aceita `manual`. Uma flag de consulta geral jamais habilita
seleção automática, checklist ou baixas; essas ações não foram implementadas.

## Navegadores e credenciais existentes

`iniciar.ps1` e a execução sem flags usam Camoufox persistente visível em
`camoufox_profile/`. Permanecem os modos anteriores: `--chrome` ou `--persistente`
usam Chrome com perfil `chrome_profile/`; `--anonimo` usa
Chrome anônimo; `--pessoal` conecta ao Chrome pessoal existente com autorização
na janela do Chrome, sem fechar suas abas ao terminar. `--camoufox`, `--pessoal`
e `--anonimo` respeitam as incompatibilidades já existentes. Login do Cilia e
tratamento manual de CAPTCHA foram preservados. A entrada nos campos é direta
e cada clique mantém pausa visual de um segundo.

## Validação

```powershell
python -m unittest discover -v
```

Os testes de API usam tokens fictícios e respostas simuladas. Os de navegador
usam HTML local e interceptação de requisições. Não houve chamada à API real,
login em produção ou baixa. Portanto a integração não foi validada em produção.

Resultado do Prompt 1: 71 testes distintos aprovados — 42 novos de API,
documentos e integração; 29 de regressão dos navegadores e fluxos existentes.
Os testes de arquivos temporários e navegador precisaram ser executados fora da
restrição de sandbox do Windows, que inicialmente impedia essas operações locais.

Na etapa de validação, 62 testes de API, documentos, integração e modos de
navegador com mocks passaram, incluindo os bloqueios por token ausente e por
falta de contrato restrito à NF. Esses resultados simulados não são validação
da API real. Nesta etapa nenhum navegador real foi iniciado.

No Prompt 2, a seleção de 114 testes passou, incluindo os novos cenários de
empresa, sessão divergente, placas, múltiplos pedidos, atraso, alteração de
seletor, reordenação de resultados, máscara e falha do pop-up. A regressão do
Camoufox executou páginas locais com requisições interceptadas; a tabela abriu
sem marcar checkboxes ou finalizar. Não houve login ou consulta em produção.

No Prompt 3, passaram 158 testes distintos: regressão de 157 testes e um cenário
adicional de substituição da tabela, com 83 testes de conferência/navegação
reexecutados após reforçar o vínculo DOM. Incluem comparação um a um, repetição
de códigos, valores brasileiros, quantidades, descrições, linhas ilegíveis,
paginação simulada, comprovante ausente/de outra NF, XML indisponível, caixas
preselecionadas e checkbox que dispara gravação. Os contadores de gravação e
finalização permaneceram em zero. Todos esses dados são fictícios; nenhum
resultado dos testes é apresentado como validação da NF real do usuário.

Antes do Prompt 4, o teste legado `test_robo_cilia.py` foi atualizado para as funções
atuais `garantir_sessao`/`detectar_estado`, preservando o comportamento do robô e
isolando o fechamento do navegador compartilhado. A suíte completa passou com
203 testes. O Prompt 4 mantém esses cenários, adaptando apenas a entrada agora
obrigatória de placa e o significado da prévia sem marcação de checkboxes.
`test_semiautomatico.py` cobre a nova entrada, divergências e relatórios parciais.

Validação do Prompt 4: `python -m unittest discover -v` passou com 222 testes
(203 anteriores, com as adaptações descritas, e 19 novos), sem falhas ou testes
ignorados. Os 17 testes semiautomáticos também passaram após o refinamento das
etapas do relatório parcial. Não houve consulta, baixa ou finalização em produção.

Após a atualização do contrato Conference, a suíte completa passou com 231 testes
(`python -m unittest discover -q`). Os 72 testes focados na API e no fluxo
semiautomático também passaram após os ajustes finais. Todos usam dados fictícios;
a consulta real desta revisão ainda deve ser validada no terminal do operador.
