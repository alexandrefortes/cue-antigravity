---
name: investigar
description: Delegue revisões, leituras, sínteses e investigações ao Antigravity. Ele examina as fontes e confere a evidência. O Codex usa o parecer e só faz a mesma análise se o pedido exigir uma comparação com sua própria avaliação. Também permite consultar modelos, esforço e tarefas.
---

Quando a pessoa diz “use o Cue”, delegue também a coleta e a conferência da evidência. Em uma revisão de código, peça achados com arquivo e linha. Em uma síntese, peça conclusões com referências. O Codex interpreta o parecer sem repetir a investigação.

Chame `consult` uma vez. Envie objetivo, referências já conhecidas e o formato de resposta. Peça o menor parecer suficiente. Mantenha fontes, logs e diffs no projeto. Evite abrir arquivos ou buscar a mesma fonte na web para preparar ou conferir a delegação. A chamada espera pelo parecer ou por uma aprovação. Se o host devolver um identificador de espera, aguarde aquela chamada sem consultar a fila.

Ao receber o parecer, confira se ele responde ao pedido. Para pedir um complemento, use uma nova `key` e passe em `previous` o ID da tarefa concluída. A réplica compartilha o histórico da sessão. Se a pessoa pedir duas análises independentes, formule a sua e solicite a outra sem `previous` e sem antecipar suas conclusões. Para uma crítica a uma análise já feita, envie as conclusões e peça ao Antigravity que aponte onde a evidência as contradiz.

O Codex usa um modelo da OpenAI. O segundo parecer pode vir de outra família, como Gemini ou Claude. Ao apresentar a revisão, identifique o modelo confirmado pela sessão.

## Projeto e fila

O Cue é opcional e a instalação é pessoal (`cue-antigravity@cue-personal`). Use as ferramentas MCP nativas do chat Local. Para conferir a instalação ou investigar uma fila inesperada, chame `info`. Compare `root` com a raiz Git do checkout aberto e, se houver histórico conhecido, os IDs de `list` com os desse projeto. Dois checkouts devem mostrar a mesma cópia de `loaded_package` e raízes diferentes. Em caso de divergência, suspenda ações sobre tarefas e propostas até confirmar o projeto.

Se o primeiro `info` ou `list` em um chat novo devolver `unknown MCP server`, aguarde brevemente e repita a leitura uma vez. Se a ferramenta continuar indisponível, confira a instalação no perfil pessoal e o uso de um chat Local com checkout Git. Uma raiz ausente ou ambígua precisa ser resolvida no host. Nenhum argumento do pedido seleciona outro checkout. Respeite recusas do host. A ponte pelo terminal e o Docker direto usam as permissões do shell.

## Pedidos e retomadas

Em `consult` e `delegate`, envie uma `key` estável por pedido, o objetivo em `goal`, a entrega esperada em `expected` e o escopo `investigate`, `propose` ou `fix` em `scope`. Use `models` quando houver preferência de modelo ou esforço. Envie os identificadores anunciados em `model` e `effort`. Se a escolha pedida estiver indisponível, informe as alternativas à pessoa. Sem preferência informada, omita os campos opcionais de seleção.

Para iniciar tarefas em paralelo, use `delegate` e depois `await_result` com o ID de cada uma. Se o Cue devolver `resume: "await_result"`, se a conexão cair ou depois de entregar uma decisão assinada, chame `await_result` com o mesmo ID. Se perdeu o recibo, repita a mesma ferramenta com os mesmos argumentos e a mesma chave. Para um pedido de listar a fila, chame apenas `list` com `{}`. Use `status` para uma tarefa específica e reserve `wait` para pedidos explícitos de eventos.

Mostre a operação pendente e seus argumentos à pessoa. A ferramenta `decision` recebe o ID da aprovação, a escolha e a assinatura produzida pela pessoa para aquela escolha. Nunca envie credenciais nem solicite códigos de login no chat. Informe o último estado conhecido. Só uma nova solicitação explícita pode repetir trabalho de efeito incerto.

Se a delegação for bloqueada ou o provedor falhar, informe o estado e o modelo solicitado. Uma análise local ou busca externa como substituição precisa de um novo pedido da pessoa.

## Acesso, evidência e propostas

Em `project` (padrão), deixe o Antigravity localizar e abrir as fontes. Para um arquivo ignorado pelo Git, envie o caminho relativo exato em `references`. Isso permite ler um arquivo elegível, sem autorizar escrita nem varredura da pasta. Se o Cue informar que mudou a versão de um arquivo lido ou sua entrada no índice, inicie uma investigação da base atual com nova chave, sem `previous`.

Em uma revisão de configuração do projeto, a descoberta e o Git abrangem `.agents/` e `.codex/` da raiz recursivamente, com escrita bloqueada. O marketplace pessoal pertence ao perfil de quem usa o Codex e fica fora do checkout. Ao revisar uma instalação antiga ainda presente no projeto, indique em `references` o caminho exato do arquivo distribuído. O `binding.json` antigo é privado. Se a leitura for recusada, informe o caminho e a regra que impediu a verificação.

Se o pedido exigir Git, o teste cadastrado ou ambos, inclua `required_evidence: ["git"]`, `["test"]` ou `["git", "test"]`. A exigência vale para aquele turno. Repita-a na réplica se for necessária uma nova verificação. O Git mostra o estado do projeto registrado. Para revisar as mudanças da cópia proposta, use `patch` com `action: "inspect"`.

Para uma crítica ou síntese limitada ao texto enviado, use `access: "text_only"` com escopo `investigate` e omita `required_evidence`. Inclua no pedido o trecho que a pessoa destinou à análise. Um caminho em `references` não fornece o conteúdo do arquivo. A réplica herda a modalidade. Para mudar o acesso, inicie outro pedido sem `previous`.

O parecer compacto informa a modalidade, o modelo e o esforço confirmados quando disponíveis, a quantidade de arquivos distintos abertos e as verificações executadas. Consulte `result` se faltar um detalhe decisivo. Logs e diffs também têm limites de captura. Se o trecho necessário ficou de fora, peça um complemento pontual.

Ao inspecionar ou incorporar, passe a `patch` o ID da proposta e o da tarefa que a criou. Peça `full: true` apenas se precisar do conteúdo integral. Para retestar uma proposta pendente, use `previous` com a tarefa que a criou e `required_evidence: ["test"]`. A réplica testa a cópia com as mudanças pendentes. Se apenas retestar, a proposta conserva os IDs originais.

O Cue pode devolver `completed` e uma proposta com teste final falhando. Confira o último código em `test_exit_codes` e informe a falha. Se o pedido exige teste aprovado, mantenha a proposta pendente enquanto a falha persistir. Se a pessoa pediu apenas uma proposta, apresente-a e aguarde sua decisão. Incorpore ou descarte conforme a autorização recebida. Em conflito ou aplicação interrompida, apresente os caminhos e o diário e peça a decisão da pessoa. Commit e push exigem pedido próprio.
