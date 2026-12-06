# Operar o Cue no Windows

A versão 0.5.0 distribui `cue-antigravity@cue-personal` no marketplace pessoal do Codex Desktop. A instalação e o login são feitos uma vez por perfil. A fila, o SQLite, as propostas e o serviço Docker correspondem ao checkout confirmado pelo chat. Dois projetos de mesmo nome em pastas diferentes têm identidades distintas.

## Instalar e entrar na conta

Em PowerShell 7, abra o checkout da distribuição do Cue. Use Python 3.11 ou superior, Git, Node.js 24 disponível ao Desktop, a CLI de plugins do Codex e Docker Desktop com contêineres Linux. A primeira compilação baixa imagens e a CLI oficial do Antigravity.

```powershell
python -B setup_cue.py build
python -B setup_cue.py install
python -B setup_cue.py login
```

O instalador usa o perfil indicado por `CODEX_HOME` ou, quando a variável está ausente, `.codex` na pasta pessoal. Para um perfil específico, informe `--profile` nos comandos que operam nesse perfil. O catálogo pessoal fica em `cue/marketplace/.agents/plugins/marketplace.json` dentro do perfil. O Codex habilita o plugin e mantém sua cópia no cache pessoal. Uma instalação nova dispensa alterações em catálogos e arquivos de configuração dos checkouts.

Complete o login do Google no seu terminal. O contêiner de login monta o volume pessoal da conta. Cada checkout tem outro volume para o diretório pessoal do provedor, onde ficam suas conversas e anotações. Um auxiliar sem rede sincroniza somente a credencial entre os dois volumes. Para reutilizar a conta de um projeto antigo, escolha explicitamente a origem conforme a seção de migração.

O argumento `--codex` permite selecionar o executável do Desktop. Em uma instalação da Microsoft Store, por exemplo:

```powershell
$cueDesktop = Join-Path (Get-AppxPackage OpenAI.Codex).InstallLocation 'app\resources\codex.exe'
python -B setup_cue.py install --codex "$cueDesktop"
```

## Abrir um checkout e conferir a fila

Abra no Desktop uma raiz Git local com diretório `.git`, em modo **Local** e como projeto confiável. Inicie um chat novo e peça as chamadas MCP nativas `info` e `list`. A ponte identifica o checkout pelos metadados do host e prepara o serviço no primeiro uso. Quando o host não confirma uma única raiz compatível, a chamada informa a falha.

Confira a raiz e a identidade em `info`, as versões `bridge_version` e `service_version` e o caminho de `loaded_package`. Na 0.5.0, a cópia carregada fica em `plugins/cache/cue-personal/cue-antigravity/0.5.0` dentro do perfil. Em um checkout com histórico, compare os IDs devolvidos por `list` com os anteriormente registrados. Uma fila vazia é esperada em um projeto novo. A presença do nome da ferramenta ou uma execução de `bridge.mts` no terminal não confirma o roteamento do chat.

## Configurar teste ou exclusões por checkout

As consultas de leitura e de Git funcionam sem cadastrar um comando de teste. Para testar ou produzir uma proposta com alterações, escolha o checkout e inicie um contêiner de desenvolvimento que monte sua raiz Git por bind. A imagem usada no ensaio precisa conter `/bin/sh`, `tar`, o executor de testes e suas dependências. A imagem deve estar livre de declarações `VOLUME` implícitas. As camadas graváveis e os volumes adicionais do contêiner de desenvolvimento ficam fora da cópia de teste.

```powershell
$projeto = (Resolve-Path -LiteralPath (Read-Host 'Raiz Git do checkout')).Path
python -B setup_cue.py targets --root "$projeto"
$teste = Read-Host 'Teste como array JSON, por exemplo ["python","-m","pytest","-q"]'
python -B setup_cue.py configure --root "$projeto" --test-json "$teste"
```

Se `targets` retornar várias opções, passe `--container` e `--directory` a `configure` com os dados da montagem escolhida. Se retornar `[]`, confira o contêiner e a montagem antes de cadastrar o teste. `configure` salva essas preferências no perfil pessoal sob `cue/projects/`. Use também `configure --root "$projeto" --exclude-path pasta/privada` para excluir material da leitura, da evidência Git e das cópias de teste. Repita a opção para cada exclusão.

## Atualizar, migrar e desinstalar

Para atualizar uma instalação **pessoal**, execute `build` e `upgrade` a partir da nova distribuição. Para fixar as tags das imagens da versão, use as mesmas opções nos dois comandos:

```powershell
python -B setup_cue.py build --service-image cue-service:0.5.0 --provider-image cue-antigravity:0.5.0
python -B setup_cue.py upgrade --service-image cue-service:0.5.0 --provider-image cue-antigravity:0.5.0
```

A publicação verifica a distribuição e ativa a nova versão no cache pessoal. No Windows, o Desktop pode retirar arquivos da versão anterior mesmo com o chat ainda aberto. Abra um chat Local novo depois do upgrade. A troca de serviço de cada checkout ocorre ao usá-lo. Uma tarefa ativa, um patch em aplicação ou uma limpeza pendente adiam a troca. Depois da conclusão, repita a chamada e confirme as versões com `info`.

Para migrar uma instalação **por projeto** das versões anteriores, consulte o inventário. Registre a raiz e os IDs da fila antiga em uma sessão nativa, instale o pacote pessoal e execute a migração apenas nas raízes escolhidas. O exemplo usa `$projeto` definido acima.

```powershell
python -B setup_cue.py inventory-legacy
python -B setup_cue.py migrate-legacy --root "$projeto"
```

Confira o relatório de caminhos preservados e cópias de segurança. O migrador usa bindings e recursos Docker identificados, retira a integração antiga e mantém seus volumes de estado e perfil. O runtime do checkout pode adotar o banco antigo no primeiro uso. Se já houver histórico pessoal divergente, a importação recusa a sobreposição. Em um chat Local novo, compare os IDs da fila, a proposta pendente quando houver e as versões do pacote e do serviço.

O login pessoal também pode ser feito com `python -B setup_cue.py login`. **Somente com autorização explícita do titular** para reutilizar a conta daquele projeto, execute `python -B setup_cue.py import-login --root "$projeto"`. Esse comando lê o volume antigo em modo somente leitura e copia a credencial da conta para o volume pessoal. A importação recusa substituir uma credencial pessoal diferente. Nunca cole tokens ou códigos no chat.

Para retirar a instalação pessoal do Desktop, execute `python -B setup_cue.py uninstall`. O comando remove a ativação e a cópia do cache do Cue. Conserva as preferências, os serviços Docker pessoais já iniciados, os volumes e os plugins vizinhos. Abra um chat Local novo para verificar as ferramentas carregadas. A forma antiga `uninstall --root "$projeto"` retira somente a instalação legada daquele checkout.

## Investigar e corrigir

No chat do projeto, peça “Use o Cue para investigar a falha. Confira o Git, execute o teste cadastrado e traga o arquivo, a linha e o código de saída.” Para continuar, peça “Use a mesma sessão e proponha uma correção”.

| Operação | Uso |
| --- | --- |
| `info` | Informa a identidade do projeto, a montagem registrada, as versões e o diretório da ponte carregada. Confirme a fila por um ID conhecido com `list`. |
| `consult` | Ferramenta usual para segunda opinião ou economia de contexto. Envie `key`, `goal`, `expected` e `scope`. Aguarda a conclusão ou a próxima aprovação. Entrega até 6.000 caracteres de parecer, o estado, o ID, a seleção confirmada e, quando houver, a referência de proposta. Um parecer cortado inclui `truncated`. |
| `models` | Consulta a CLI autenticada do perfil pessoal e lista identificadores de modelos e os esforços disponíveis para cada um. Passe `model` e `effort` como argumentos opcionais de `consult` ou `delegate`. Uma escolha incompatível resulta em erro explícito. |
| `delegate`, `await_result` | Use a primeira para iniciar tarefas paralelas e receber seus IDs imediatamente. A segunda aguarda a conclusão de um ID e entrega o parecer compacto. Uma continuação usa `previous`. Repetir a mesma operação com os mesmos argumentos e chave reencontra a tarefa original. |
| `list`, `status`, `wait` | Listar, consultar uma operação pendente ou esperar novos eventos a partir de um cursor. Cada espera dura até 15 segundos. |
| `result` | Ler o parecer, a sessão, as operações Git observadas e o registro do teste. Use `report_offset` e `report_limit` para paginar o texto. |
| `cancel` | Cancelar uma tarefa na fila ou interromper sua execução. A limpeza tem estado próprio. |
| `patch` | `inspect` resume caminhos, tamanhos, hashes, modos e prévias. `full: true` devolve os dados integrais em base64. `apply` compara o índice e os arquivos antes de incorporar. `discard` descarta uma proposta pendente. `resume` requer decisão explícita depois de inspecionar o diário de uma incorporação interrompida. |
| `decision` | Entregar uma decisão assinada e vinculada ao ID, à sessão, à operação e aos argumentos exibidos. |

Ao delegar uma revisão, investigação ou síntese, o Codex envia objetivo, referências e evidência esperada em uma única consulta. O Antigravity examina as fontes e confere as referências. O Codex responde a partir do parecer e pode pedir um complemento pontual. Quando a pessoa pede também a avaliação do Codex, ele reaproveita a análise que já fez ou forma a sua antes da comparação.

O serviço aguarda até 15 minutos por um resultado ou por uma aprovação. Se a conexão cair, use o ID em `await_result` ou repita a mesma chamada com a mesma chave. O trabalho continua no serviço até atingir um estado terminal. Em `wait`, use `next_cursor` quando houver mais de 100 eventos na página.

### Ambiente e evidências

- `access: "text_only"` usa o texto fornecido e o histórico autorizado. A sessão fica em `/session`, sem montagem do projeto.
- `access: "project"` com `scope: "investigate"` monta uma cópia autorizada de leitura em `/project`. O Antigravity usa comandos nativos de Git e pesquisa, pode extrair o texto de PDFs com `pdftotext` e deve consultar o `AGENTS.md` pertinente.
- `scope: "propose"` ou `"fix"` usa uma cópia gravável, com `.git`, `.agents` e `.codex` protegidos. O serviço testa a versão final quando há mudanças, registra a proposta e reconfere o índice e os arquivos afetados antes de uma incorporação autorizada. O estado `interrupted` da proposta inclui o diário da incorporação.

O Git nativo distingue o HEAD, o índice e o conteúdo atual da cópia. O histórico autorizado abrange os ancestrais do HEAD. Gitlinks, links e objetos protegidos ficam fora. Quando houver omissões, o histórico projetado pode ter hashes diferentes. Confira `head`, `projected_head`, `history_commits` e `omissions` em `result`. As árvores `.agents/` e `.codex/` incluem arquivos ignorados elegíveis. Para os demais ignorados, passe uma referência relativa explícita. O `binding.json` legado continua privado. Configurações e instruções do repositório são dados para consulta. A inicialização evita carregar hooks e servidores MCP do projeto.

Use `required_evidence: ["git"]`, `["test"]` ou `["git", "test"]` para solicitar verificações. O ACP registra chamadas de ferramentas e alvos de leitura que ele próprio identifica. Listagem, chamada Git e acesso ao conteúdo de um arquivo são observações distintas. O Cue envia um turno ACP e registra o parecer textual. O teste cadastrado roda separadamente num contêiner sem credenciais e com rede desligada por padrão. Um código de saída diferente de zero conta como teste executado e fica visível no resultado.

### Limites e retomada

O Cue limita a cópia a 12.000 arquivos e 512 MiB de working tree. O histórico é limitado a 10.000 commits e 512 MiB de objetos autorizados, com até 32 MiB por objeto. A leitura de diffs ocorre no Git da cópia. O terminal e o modelo aplicam os próprios limites ao retorno das ferramentas e à janela de contexto.

O ACP usa mensagens de até 8 MiB, um prazo total de 60 minutos por turno e até 5 minutos sem progresso. O Cue guarda até 1 MiB de texto do parecer, serve páginas de 16.000 caracteres por padrão e indica truncamento. `context_usage` aparece quando o provedor informa o uso da janela. O Cue preserva os resumos de eventos sem gravar o texto bruto dos argumentos, saídas nativas ou diagnósticos enviados pelo provedor.

O aviso de cota de terceiros do Antigravity antes da primeira ferramenta é registrado como `provider_quota`. Uma nova consulta depende de um novo pedido.

`partial` informa trabalho incompleto e conserva a evidência disponível. Após reinício, um turno ativo passa a `uncertain`. Use uma nova chave e `previous` para retomar explicitamente uma investigação com sessão preservada e base compatível. Uma alteração no snapshot exige uma nova sessão. O serviço nunca reexecuta automaticamente uma tarefa com efeitos incertos.

## Aprovar uma operação fora do escopo

O Cue aceita uma chave pública OpenSSH de dispositivo FIDO2 em `configure --root "$projeto" --signer <chave-publica>`. A credencial do proprietário deve suportar presença e verificação de usuário. Para usar rede em um teste cadastrado, registre uma rede bridge dedicada com `--network <nome>` e envie `test_network: true` junto de `required_evidence: ["test"]`. O pedido exibido inclui o comando, a rede e a impressão digital da cópia que será testada.

Leia o pedido no chat. Em um terminal seu, execute o comando abaixo. O utilitário exibe os argumentos que vai assinar e solicita `allow` ou `deny`. A assinatura é verificada pelo serviço e consumida uma única vez. Uma continuação, outro pedido ou outra escolha altera os bytes assinados.

```powershell
python -B setup_cue.py decide --root "$projeto" --task <id-da-tarefa> --identity-file <identidade-fido2>
```

Sem chave registrada, as operações comuns de investigação e proposta continuam disponíveis. Uma ação extra que depende de assinatura recebe diagnóstico. O projeto não inclui chave privada. O teste automatizado cobre recusa de decisão inválida, expiração e consumo único. O aceite com dispositivo físico e a experiência de confirmação na interface gráfica continuam pendentes.

## Reconectar e testar

Depois de reabrir o projeto, use `list`, `status` e `result` para reencontrar as tarefas. O serviço continua executando enquanto o Docker estiver ativo. No reinício, um turno em andamento passa a `uncertain` e mantém as evidências gravadas. Propostas permanecem no SQLite quando um contêiner temporário desaparece.

```powershell
python -B -X utf8 -m unittest discover -s tests -v
python -B setup_cue.py build
python -B -X utf8 acceptance/workspace_mount.py --image cue-service:local
```

Os testes de marketplace usam perfis temporários do Codex. Verificam a instalação pessoal, a repetição, uma atualização interrompida, a desinstalação e a preservação de outro plugin. O ensaio de montagem verifica links e junções na fronteira com o Docker Desktop. [Teste do marketplace pessoal](tests/test_personal.py) e [ensaio de montagem](acceptance/workspace_mount.py).

O [aceite em dois checkouts](acceptance/personal_fixture.py) abre chats Local em um perfil descartável. Cada consulta usa a mesma chave e lê um arquivo homônimo. O verificador compara as respostas e as filas, repete o upgrade duas vezes e confere o índice e a ausência de uma instalação local. O provedor ACP desse ensaio é sintético. Para reproduzir com a imagem criada por `build`, use o executável do Desktop obtido acima.

```powershell
python -B -X utf8 acceptance/personal_fixture.py --codex "$cueDesktop" --image cue-service:local
```

A captura suporta repositórios comuns e sem commits, índice, alterações locais, arquivos novos e conteúdo binário. Links, submódulos e entradas de índice não suportadas recebem diagnóstico. Os limites são 2 MiB por arquivo, 12 mil arquivos e 48 MiB de conteúdo codificado por captura. O serviço filtra nomes sensíveis e padrões de credenciais. [Testes de acesso ao projeto](tests/test_workspace.py).
