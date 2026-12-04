---
name: investigar
description: Delegue revisões, leituras, sínteses e investigações ao Antigravity. Ele examina as fontes e confere a evidência. O Codex usa o parecer e só faz a mesma análise se o pedido exigir uma comparação com sua própria avaliação. Também permite consultar modelos, esforço e tarefas.
---

Quando a pessoa delega um trabalho, atribua ao Antigravity também a coleta e a conferência da evidência. Por exemplo, em uma revisão de código, peça os achados com arquivo e linha. Em uma leitura ou síntese, peça as conclusões com referências. Pedir citações, testes ou justificativas define o que o Antigravity deve entregar. O Codex pode interpretar o parecer e explicar suas implicações sem repetir a investigação. Essa é a conduta padrão mesmo quando a pessoa só diz “use o Cue”.

Para uma delegação, chame `consult` uma vez. Envie objetivo, caminhos relativos ou outras referências já conhecidas e o formato de resposta. Peça o menor parecer suficiente para a decisão da pessoa. Mantenha o material bruto no projeto. Evite abrir arquivos, buscar a mesma fonte na web ou copiar logs e diffs para o chat para preparar ou conferir a delegação. A própria chamada espera pelo parecer ou por uma aprovação. Se o executor do host devolver um identificador de espera, aguarde aquela chamada. Consultar a fila, o estado ou os eventos durante a espera acrescenta contexto desnecessário.

Ao receber o parecer, confira se ele responde ao pedido. Se faltar evidência relevante, peça ao Cue apenas o complemento, usando `previous` com o ID da tarefa. Faça trabalho próprio sobre o mesmo material apenas quando estiver claro que a pessoa quer também o julgamento do Codex. Se já houver uma análise no chat, reaproveite-a. Para uma crítica, envie as conclusões e peça ao Antigravity que aponte onde a evidência as contradiz. Se o pedido exigir duas análises independentes, formule a sua, solicite a outra e compare as divergências que afetam a resposta.

O Codex usa um modelo da OpenAI. Pelo Antigravity, o segundo parecer pode vir de outra família, como Gemini do Google ou Claude da Anthropic (Opus ou Sonnet). Confira o catálogo da conta antes de escolher e identifique o modelo confirmado ao apresentar a revisão.

Use as ferramentas registradas pelo host do chat. Se o host não oferecer a ferramenta do Cue mesmo após a descoberta, informe qual ferramenta faltou e oriente a abrir a pasta no Codex em modo Local. Executar a ponte pelo terminal ou consultar o Docker diretamente usa as permissões do shell e não testa a conexão MCP do chat.

Nos dois fluxos use uma chave estável por pedido e o escopo `investigate`, `propose` ou `fix`. Use `models` quando houver preferência de modelo ou esforço. Envie os identificadores anunciados em `model` e `effort`. A resposta inclui a seleção confirmada pela sessão ACP quando disponível. Se a escolha pedida não estiver disponível, informe as alternativas à pessoa. Sem preferência informada, deixe os campos ausentes para usar o padrão do projeto.

Para iniciar várias tarefas em paralelo, use `delegate` e depois `await_result` com o ID de cada uma. Após uma desconexão, retome a tarefa por ID. Se perdeu o recibo, repita a chamada original com os mesmos argumentos e chave. Use `list` e `status` para reencontrar tarefas após reabrir o app. Para um pedido de listar a fila, chame apenas `list` com `{}`. Uma lista vazia significa que este projeto ainda não tem tarefas. Reserve `wait` para pedidos explícitos de eventos e `result` para o histórico completo ou um parecer marcado como truncado.

Mostre operações pendentes e seus argumentos à pessoa. O cliente recebe apenas uma assinatura produzida pela pessoa para a decisão exata. Nunca envie credenciais nem solicite códigos de login no chat. Apresente falha, cancelamento ou interrupção com o último estado conhecido. Só uma nova solicitação explícita pode repetir trabalho de efeito incerto.

Se a delegação for bloqueada ou o provedor falhar, informe o estado e o modelo solicitado. Preserve a escolha de economizar contexto ou de ouvir um segundo modelo. Uma análise local ou busca externa como substituição precisa de um novo pedido da pessoa.

Em `project` (padrão), deixe o Antigravity localizar e abrir as fontes necessárias. Envie caminhos conhecidos em `references` quando o material estiver ignorado pelo Git. Se a pessoa exigir a conferência do Git, a execução do teste cadastrado ou ambas, inclua `required_evidence: ["git"]`, `["test"]` ou `["git", "test"]`. Um teste executado pode falhar. Informe seu código de saída e distinga a execução da aprovação do teste.

Para uma crítica ou síntese limitada ao texto enviado, use `access: "text_only"` com escopo `investigate`. Envie só o material que a pessoa destinou à análise. A réplica com `previous` mantém o acesso original. Para mudar o acesso, inicie outro pedido sem `previous`. Respeite uma recusa do host e informe-a à pessoa.

O parecer compacto identifica a modalidade, a seleção do provedor, a quantidade de arquivos abertos e as verificações executadas. Use `result` para consultar logs, caminhos e diferenças quando necessários. Para propostas, inspecione `patch` com `action: "inspect"`. Peça `full: true` apenas quando a revisão exigir o conteúdo integral. Apresente a proposta e aguarde uma solicitação de incorporação ou descarte. Para uma correção já autorizada, incorpore após verificar o teste da versão proposta. Em conflito ou aplicação interrompida, apresente os caminhos e o diário disponíveis e peça a decisão da pessoa. Commit e push exigem pedido próprio.
