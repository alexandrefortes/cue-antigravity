# Cue no Codex e no OpenCode

A skill `cue-antigravity` usa a CLI oficial `agy` para pedir uma segunda opinião, revisar código ou delegar uma tarefa. O Antigravity trabalha na raiz do projeto aberto, com seu login e as permissões normais da CLI. Você pode indicar caminhos relativos em vez de colar arquivos ou diffs na conversa.

## Instalação

Tenha Python 3 e `agy` no `PATH` do Codex ou do OpenCode. Abra `agy` no terminal e conclua o login com a sua conta. A skill usa apenas a biblioteca padrão do Python.

Na raiz deste repositório, copie a pasta da skill para o diretório pessoal de skills:

**PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.agents/skills" | Out-Null
Copy-Item -Recurse -Force .agents/skills/cue-antigravity "$HOME/.agents/skills/"
```

**Linux ou macOS**

```sh
mkdir -p "$HOME/.agents/skills"
cp -R .agents/skills/cue-antigravity "$HOME/.agents/skills/"
```

## Exemplos de uso

Abra o projeto que o Antigravity deve consultar. No Codex, peça para usar a skill `cue-antigravity`. No OpenCode, você pode usar `@cue-antigravity`.

- **Parecer independente:** “Use a skill `cue-antigravity` para avaliar se o cache em `src/cache.py` é invalidado no momento certo. Peça as referências sem adiantar sua conclusão.”
- **Revisão:** “Use a skill `cue-antigravity` para revisar as mudanças não commitadas em `src/auth/`. Quero todos os achados relevantes com arquivo, linha e impacto.”
- **Alteração:** “Use a skill `cue-antigravity` para corrigir o arredondamento em `src/faturas.py`. Peça um resumo dos arquivos alterados e dos testes executados.”
- **Relatório:** “Use a skill `cue-antigravity` para documentar o fluxo de importação a partir de `src/importacao/`. Escreva em `docs/importacao.md` e devolva na conversa apenas o caminho e um resumo.”

## Consulta pelo terminal

Execute na **raiz do projeto a analisar**. O caminho absoluto seleciona o script; o diretório atual seleciona o projeto.

```sh
python "$HOME/.agents/skills/cue-antigravity/scripts/consult.py" --review --path src/cache.py --model gemini-4-neon-high --timeout 1200 "Revise as mudanças em src/cache.py e indique arquivo, linha e impacto."
python "$HOME/.agents/skills/cue-antigravity/scripts/consult.py" --review --base 'HEAD^' --target HEAD "Revise o último commit."
python "$HOME/.agents/skills/cue-antigravity/scripts/consult.py" --review --path src/cache.py --conversation "<ID da primeira consulta>" "Que teste demonstraria esse impacto?"
```

Use `python3` se esse for o nome do interpretador no seu sistema. O prazo padrão é de 15 minutos. Use `agy models` para consultar os IDs disponíveis. Cada chamada sem ID abre uma conversa nova.

`--review` examina o índice, a árvore de trabalho e os arquivos novos. Repita `--path` para limitar a revisão a arquivos ou pastas relativos à raiz do projeto. `--base REF` ativa uma comparação direta entre commits locais. Escolha o alvo com `--target REF`, que assume `HEAD`. O Git interpreta os caminhos literalmente, inclusive nomes com espaços e acentos. Caminhos absolutos, segmentos `..` e caracteres incompatíveis com a cotação do terminal são rejeitados.

No sucesso, o script devolve JSON com `conversation_id` e a `response` integral. Uma revisão parcial informa `"partial": true`. Se a resposta não indicar claramente o estado das verificações, o JSON informa `"verification_unconfirmed": true`. As mensagens da CLI saem em `stderr`. Falhas e respostas vazias resultam em código de saída diferente de zero.

## Recuperar uma consulta

- **Bloqueio do Codex ou do OpenCode.** Se o host impedir o subprocesso de iniciar ou chegar à sessão autenticada, confira o `PATH`, o acesso à rede e as permissões do terminal no host. Se a CLI pedir autenticação, verifique o login executando `agy` no terminal local.
- **Ferramenta bloqueada pelo Antigravity.** Se o `stderr` mencionar uma permissão negada no modo não interativo, confira se a revisão foi chamada com `--review`. A revisão usa o modo padrão de aprovação do `agy`, acrescenta permissões temporárias para os comandos Git de leitura do pedido e bloqueia a ferramenta de escrita. Outras ferramentas seguem a política ativa do `agy`. Se uma verificação necessária ficar bloqueada, prossiga com o parecer parcial ou trate a permissão dessa ação na política.
- **Prazo esgotado.** Se a consulta exceder o prazo, aumente `--timeout` em segundos ou reduza o escopo. Retome pelo `--conversation ID` quando o resultado ou o diagnóstico o informar e reaplique as opções de revisão. Um timeout anterior à saída final pode deixar a consulta sem ID.
