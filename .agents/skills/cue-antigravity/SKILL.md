---
name: cue-antigravity
description: Consulte o Antigravity quando a pessoa pedir uma segunda opinião, revisão de código, investigação, tarefa ou relatório no projeto, inclusive quando disser “use o Cue”.
---

Execute `scripts/consult.py` pelo caminho da skill carregada. Use a **raiz do projeto consultado** como diretório de trabalho do comando; é ali que o `agy` vai procurar os arquivos e executar a tarefa. Passe o pedido como um único argumento:

```text
python "<caminho da skill>/scripts/consult.py" --review --path src/auth "Revise as mudanças não commitadas em src/auth/ e os testes relacionados. Indique todos os achados com arquivo, linha e impacto."
```

Quando a pessoa escolher um modelo, selecione o ID listado por `agy models` e passe-o com `--model ID`. O prazo padrão é de 15 minutos. Para uma consulta mais longa, ajuste `--timeout SEGUNDOS`.

Envie o objetivo, caminhos relativos ao projeto e a entrega esperada. Deixe o Antigravity ler as fontes, procurar chamadores, consultar o Git e conferir a evidência. Não copie arquivos, diffs ou logs para o chat só para preparar a consulta.

- **Segunda opinião:** abra uma conversa nova com a pergunta e as referências. Se a pessoa quiser análises independentes, formule também a sua sem antecipar sua conclusão ao Antigravity. Para uma crítica, envie a conclusão e peça que ele a confronte com as fontes.
- **Revisão:** use `--review` na primeira chamada e nas retomadas. Para limitar a revisão a arquivos ou pastas, passe `--path CAMINHO` uma vez por caminho. O padrão é revisar o índice, a árvore de trabalho e os arquivos novos. Para comparar commits ou branches locais, passe `--base REF` e, se o alvo for diferente de `HEAD`, `--target REF`. Peça achados com arquivo, linha e impacto.
- **Tarefa pesada:** descreva o objetivo, por onde começar e o que entregar. Se a pessoa pediu alterações, indique quais são e peça os arquivos alterados, as verificações feitas e os resultados.
- **Relatório:** se o documento for a entrega, especifique o caminho de destino no projeto e peça apenas o caminho e um resumo na resposta. Nos demais casos, peça o parecer na conversa. Não imponha limite de caracteres ou de achados.

O script devolve JSON com `conversation_id` e o texto integral de `response`. Apresente `"partial": true` como parecer parcial e diga qual verificação ficou pendente. Com `"verification_unconfirmed": true`, informe que não foi possível confirmar a conclusão das verificações. Os marcadores iniciais da CLI servem para classificar o parecer. Para retomar, use o ID **daquela consulta**, mesmo que outra já tenha terminado, e reaplique as opções de escopo.

```text
python "<caminho da skill>/scripts/consult.py" --review --conversation "<conversation_id>" "Qual teste demonstra o impacto do primeiro achado?"
```

Sem `--conversation`, cada chamada inicia uma conversa independente. Diante de um bloqueio do Codex ou do OpenCode, confira o acesso à CLI e à sessão local. Diante de um bloqueio no `agy`, identifique a ferramenta no diagnóstico. Em caso de prazo esgotado, ajuste `--timeout` conforme o escopo. Retome pelo ID após resolver a causa, quando o resultado ou o diagnóstico o informar.
