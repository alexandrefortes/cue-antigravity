# Operar o Cue no Windows

A versão 0.4.2 distribui `cue-antigravity@cue-personal` no marketplace pessoal do Codex Desktop. A instalação e o login são feitos uma vez por perfil. A fila, o SQLite, as propostas e o serviço Docker correspondem ao checkout confirmado pelo chat. Dois projetos de mesmo nome em pastas diferentes têm identidades distintas.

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

Confira a raiz e a identidade em `info`, as versões `bridge_version` e `service_version` e o caminho de `loaded_package`. Na 0.4.2, a cópia carregada fica em `plugins/cache/cue-personal/cue-antigravity/0.4.2` dentro do perfil. Em um checkout com histórico, compare os IDs devolvidos por `list` com os anteriormente registrados. Uma fila vazia é esperada em um projeto novo. A presença do nome da ferramenta ou uma execução de `bridge.mts` no terminal não confirma o roteamento do chat.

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
python -B setup_cue.py build --service-image cue-service:0.4.2 --provider-image cue-antigravity:0.4.2
python -B setup_cue.py upgrade --service-image cue-service:0.4.2 --provider-image cue-antigravity:0.4.2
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
| `consult` | Ferramenta usual para segunda opinião ou economia de contexto. Envie `key`, `goal`, `expected` e `scope`. Aguarda a conclusão ou a próxima aprovação. Entrega até 4.000 caracteres de parecer, o estado, o ID, a seleção confirmada e, quando houver, a referência de proposta. Um parecer cortado inclui `truncated`. |
| `models` | Consulta a CLI autenticada do perfil pessoal e lista identificadores de modelos e os esforços disponíveis para cada um. Passe `model` e `effort` como argumentos opcionais de `consult` ou `delegate`. Uma escolha incompatível resulta em erro explícito. |
| `delegate`, `await_result` | Use a primeira para iniciar tarefas paralelas e receber seus IDs imediatamente. A segunda aguarda a conclusão de um ID e entrega o parecer compacto. Uma continuação usa `previous`. Repetir a mesma operação com os mesmos argumentos e chave reencontra a tarefa original. |
| `list`, `status`, `wait` | Listar, consultar uma operação pendente ou esperar novos eventos a partir de um cursor. Cada espera dura até 15 segundos. |
| `result` | Ler o parecer identificado com a tarefa, a sessão, as diferenças Git e o registro do teste, inclusive a saída e o código de término. |
| `cancel` | Cancelar uma tarefa na fila ou interromper sua execução. A limpeza tem estado próprio. |
| `patch` | `inspect` resume caminhos, tamanhos, hashes, modos e prévias. `full: true` devolve os dados integrais em base64. `apply` compara o índice e os arquivos antes de incorporar. `discard` descarta uma proposta pendente. `resume` requer decisão explícita depois de inspecionar o diário de uma incorporação interrompida. |
| `decision` | Entregar uma decisão assinada e vinculada ao ID, à sessão, à operação e aos argumentos exibidos. |

Ao delegar uma revisão, investigação ou síntese, o Codex envia objetivo, referências e evidência esperada em uma única consulta. O Antigravity examina as fontes e confere as referências. O Codex responde a partir do parecer e pode pedir um complemento pontual. Quando a pessoa pede também a avaliação do Codex, ele reaproveita a análise que já fez ou forma a sua antes da comparação.

PDFs com camada de texto são extraídos em um contêiner temporário sem rede, volumes, perfil de conta ou socket do Docker. A leitura identifica páginas físicas. O leitor não executa OCR. Aplicam-se os limites de tamanho do snapshot.

O serviço registra o ouvinte antes de consultar o estado persistido e o desperta quando a tarefa termina ou precisa de aprovação. A espera do serviço dura até 15 minutos. Um cliente pode impor prazo menor ou acordar o executor intermediário. Quando a conexão se perde, a mesma chave de `consult` ou o ID em `await_result` permite retomar. Fechar o app preserva a tarefa no serviço. A entrega ao chat exige uma conexão do host.

Em `access: "project"` (padrão), a descoberta, a leitura e a evidência Git cobrem recursivamente `.agents/` e `.codex/` na raiz registrada. Isso inclui o catálogo `.agents/plugins/marketplace.json`, a ativação em `.codex/config.toml`, agentes, skills e novos subdiretórios. Essas árvores são de leitura. Continuam valendo as exclusões explícitas, os filtros de credenciais e a fronteira de links e montagens. Arquivos ignorados exigem uma referência concreta no pedido, em `references` ou no material já lido. Nas recusas de acesso, os eventos identificam a regra e o caminho relativo válido.

A distribuição pessoal fica no perfil do Codex, fora do checkout. Em um checkout que ainda contém a cópia antiga sob `plugins/cue-antigravity/`, apenas os arquivos de distribuição com referência concreta podem ser lidos. O `binding.json` local é privado. Para plugins irmãos valem as regras normais do projeto.

O Antigravity lê texto por trechos e PDFs por página física. A leitura registra a versão do arquivo e sua entrada no índice. O serviço confere as versões ao continuar e ao preparar edições ou a cópia de teste.

Use `required_evidence: ["git"]`, `["test"]` ou `["git", "test"]` quando o pedido exigir essas verificações. Uma proposta alterada exige teste da versão final. O parecer compacto inclui modalidade, seleção do provedor, contagem de arquivos abertos, uso do Git, testes, códigos de saída e truncamento. Um teste que termina em falha registra seu código. Os logs, as diferenças e os caminhos ficam em `result`.

Use `access: "text_only"` com `scope: "investigate"` para analisar o texto enviado. O serviço aceita apenas a resposta textual do provedor. A sessão funciona com o alvo de desenvolvimento parado. Uma réplica com `previous` herda a modalidade. Para mudar o acesso, abra uma nova sessão. Em caso de recusa do host, informe-a à pessoa.

Cada teste executa com UID 65534, diretório gravável temporário, rede desligada por padrão e sem montagens da conta, do host ou do socket Docker. O provedor solicita ações estruturadas ao serviço. [Contrato do turno ACP](https://agentclientprotocol.com/protocol/v1/prompt-turn)

Os escopos `propose` e `fix` permitem editar uma cópia isolada. O chat escolhe quando incorporar de acordo com o pedido da pessoa. Ao detectar conflito, o serviço informa os caminhos e conserva a proposta. Uma interrupção durante a incorporação deixa o estado `interrupted` e um diário com os caminhos do original e do temporário. Inspecione o diário e compare o conteúdo antes de solicitar `resume`. A operação verifica novamente o índice e os caminhos já aplicados.

## Aprovar uma operação fora do escopo

O Cue aceita uma chave pública OpenSSH de dispositivo FIDO2 em `configure --root "$projeto" --signer <chave-publica>`. A credencial do proprietário deve suportar presença e verificação de usuário. Para liberar rede de testes, registre também uma rede bridge dedicada com `--network <nome>`. O pedido exibido inclui o comando, a rede e a impressão digital da cópia que será testada.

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
