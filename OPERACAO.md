# Operar o cue no Windows

O projeto usa o Codex desktop, Node 24 no Windows, Python 3.11 ou superior para instalação e Docker Desktop com engine Linux. A ponte MCP usa TypeScript executado pelo Node. O serviço, o controlador Docker e o adaptador ACP usam Python e a biblioteca padrão. O SQLite fica em um volume Docker local. O pacote funciona com o VS Code fechado.

## Instalar em um projeto

Na raiz deste repositório, execute em PowerShell 7. O primeiro build consulta os registros das imagens e o instalador oficial do Google.

```powershell
python -B setup_cue.py build
python -B setup_cue.py targets --root F:\projetos\exemplo
python -B setup_cue.py install --root F:\projetos\exemplo --test-json '["python","-m","pytest","-q"]'
python -B setup_cue.py login --root F:\projetos\exemplo
```

Para atualizar uma instalação 0.3.0, abra o checkout da distribuição 0.3.1 do Cue e execute em PowerShell 7. Informe a raiz do projeto que já usa o plugin.

```powershell
$projeto = (Resolve-Path -LiteralPath (Read-Host 'Raiz Git do projeto com Cue')).Path
docker build --target service -t cue-service:0.3.1 .
$cueDesktop = Join-Path (Get-AppxPackage OpenAI.Codex).InstallLocation 'app\resources\codex.exe'
python -B setup_cue.py upgrade --root "$projeto" --service-image cue-service:0.3.1 --codex "$cueDesktop"
```

Depois do upgrade, abra um chat Local novo na raiz do projeto e chame o `info` nativo do Cue. Confira o projeto, o caminho de `loaded_package` e os campos `bridge_version` e `service_version`. Ambos devem mostrar `0.3.1`.

A atualização aguarda uma nova tentativa se encontrar tarefa ativa, patch em aplicação ou limpeza pendente. Ao trocar o serviço, o instalador mantém uma reserva de escrita no SQLite até o serviço anterior parar. O volume de estado, a fila, as propostas e o perfil autenticado continuam vinculados ao mesmo projeto. O serviço substituído fica parado e identificado por `cue-rollback-<projeto>-<id>`. Para instalar uma imagem já aceita por ID, use `--service-image sha256:…`.

O destino suportado tem um contêiner ativo com a raiz Git do projeto montada por bind. Havendo mais de uma opção, use os valores de `--container` e `--directory` retornados por `targets`. A incorporação requer acesso de escrita ao workspace. O teste usa a imagem exata do serviço escolhido. Ela precisa oferecer `/bin/sh`, `tar`, o executável do teste e suas dependências. Dependências presentes apenas na camada gravável do contêiner de desenvolvimento ou em volumes adicionais exigem preparar a imagem do projeto.

Quando `targets` devolve `[]`, confira se o serviço do projeto está em execução e monta a raiz Git. Se o projeto ainda precisa de Docker, prepare uma imagem com as dependências declaradas e inicie o serviço antes de instalar. O comando de teste é aquele cadastrado em `--test-json`.

Para um acervo grande que a suíte de testes dispensa, use `install --exclude-path nuvem/parte.bin`, junto com os demais argumentos. Repita a opção para cada arquivo ou diretório e use caminhos relativos literais com `/`. A instalação guarda os caminhos no serviço. Eles ficam fora das consultas de Git, das cópias de teste e das alterações propostas pelo agente.

O instalador prepara o pacote em uma área privada do Git, verifica os arquivos e o publica em `plugins/cue-antigravity/`. O catálogo usa `"path": "./plugins/cue-antigravity"`. O vínculo da máquina fica fora do índice por uma regra exata em `.git/info/exclude`. A ativação é local em `.codex/config.toml`. Uma instalação nova procura primeiro `.agents/plugins/marketplace.json` e depois `.claude-plugin/marketplace.json`.

Na migração da 0.2.3, `install`, `refresh-plugin` e `upgrade` localizam o catálogo pelo binding de `.cue-plugin/`. Mantêm a identidade, a posição e os metadados da entrada. O instalador remove os arquivos antigos reconhecidos pelos bytes de distribuição e informa os caminhos preservados. Repita o comando após uma interrupção. O argumento `--codex` pede a reconciliação ao app-server do Desktop. Uma ativação global preexistente precisa ser corrigida no perfil antes da atualização.

Para retirar a integração de um projeto, execute `python -B setup_cue.py uninstall --root <projeto> --codex <executável-do-Desktop>`. O comando pode ser repetido. Preserva os volumes de estado e perfil, as personalizações e os plugins vizinhos. Encerra os serviços atuais e de rollback vinculados àquela raiz. Para conferir a operação, abra uma sessão Local nova no projeto.

No Codex, abra a raiz como projeto confiável. No seletor de plugins, procure **Cue Antigravity**. A configuração do repositório habilita o plugin nesse projeto. A consulta ao diretório geral do Desktop pode mostrá-lo como disponível quando a pasta do projeto está fora do contexto. [Ativação de plugins por repositório](https://developers.openai.com/plugins/build/plugins#enable-or-disable-a-plugin-for-a-repo)

Os novos contêineres do Cue mostram a pasta, a função e a identidade do projeto, como `cue-exemplo-service-<id>`. Testes e adaptadores incluem também o ID da tarefa. O identificador diferencia projetos com pastas de mesmo nome. A ponte localiza o serviço pelos rótulos de projeto e função, inclusive em instalações anteriores.

O login abre a CLI oficial no terminal da pessoa. Complete o fluxo do Google ali. O volume `cue-<projeto>-profile` guarda a conta. O serviço mantém os dados em `cue-<projeto>-state`. Um segundo projeto recebe outros volumes. Use `upgrade` para trocar a imagem do serviço e conservar a associação atual. Para mudar o alvo Docker, conclua as tarefas, remova apenas o contêiner de serviço identificado pelo instalador e repita `install`. [Login via ACP](https://antigravity.google/docs/ide/extensions/acp/#authentication)

## Investigar e corrigir

Para conferir a conexão, selecione **Codex**, abra o projeto em **Local**, mencione **Cue Antigravity** e peça “Liste as tarefas deste projeto”. O histórico do turno deve mostrar a chamada MCP `list`. Uma resposta `[]` significa que a fila está vazia. A execução manual de `docker ps` ou de `node bridge.mts` pelo terminal usa outra permissão e não verifica esse caminho.

No chat do projeto, peça “Use o Cue para investigar a falha. Confira o Git, execute o teste cadastrado e traga o arquivo, a linha e o código de saída.” Para continuar, peça “Use a mesma sessão e proponha uma correção”.

| Operação | Uso |
| --- | --- |
| `info` | Informa a identidade do projeto, a montagem registrada, as versões e o diretório da ponte carregada. Confirme a fila por um ID conhecido com `list`. |
| `consult` | Ferramenta usual para segunda opinião ou economia de contexto. Envie `key`, `goal`, `expected` e `scope`. Aguarda a conclusão ou a próxima aprovação. Entrega até 4.000 caracteres de parecer, o estado, o ID, a seleção confirmada e, quando houver, a referência de proposta. Um parecer cortado inclui `truncated`. |
| `models` | Consulta a CLI autenticada do projeto e lista identificadores de modelos e os esforços disponíveis para cada um. Passe `model` e `effort` como argumentos opcionais de `consult` ou `delegate`. Uma escolha incompatível resulta em erro explícito. |
| `delegate`, `await_result` | Use a primeira para iniciar tarefas paralelas e receber seus IDs imediatamente. A segunda aguarda a conclusão de um ID e entrega o parecer compacto. Uma continuação usa `previous`. Repetir a mesma operação com os mesmos argumentos e chave reencontra a tarefa original. |
| `list`, `status`, `wait` | Listar, consultar uma operação pendente ou esperar novos eventos a partir de um cursor. Cada espera dura até 15 segundos. |
| `result` | Ler o parecer identificado com a tarefa, a sessão, as diferenças Git e o registro do teste, inclusive a saída e o código de término. |
| `cancel` | Cancelar uma tarefa na fila ou interromper sua execução. A limpeza tem estado próprio. |
| `patch` | `inspect` resume caminhos, tamanhos, hashes, modos e prévias. `full: true` devolve os dados integrais em base64. `apply` compara o índice e os arquivos antes de incorporar. `discard` descarta uma proposta pendente. `resume` requer decisão explícita depois de inspecionar o diário de uma incorporação interrompida. |
| `decision` | Entregar uma decisão assinada e vinculada ao ID, à sessão, à operação e aos argumentos exibidos. |

Ao delegar uma revisão, investigação ou síntese, o Codex envia objetivo, referências e evidência esperada em uma única consulta. O Antigravity examina as fontes e confere as referências. O Codex responde a partir do parecer e pode pedir um complemento pontual. Quando a pessoa pede também a avaliação do Codex, ele reaproveita a análise que já fez ou forma a sua antes da comparação.

PDFs com camada de texto são extraídos em um contêiner temporário sem rede, volumes, perfil de conta ou socket do Docker. A leitura identifica páginas físicas. O leitor não executa OCR. Aplicam-se os limites de tamanho do snapshot.

O serviço registra o ouvinte antes de consultar o estado persistido e o desperta quando a tarefa termina ou precisa de aprovação. A espera do serviço dura até 15 minutos. Um cliente pode impor prazo menor ou acordar o executor intermediário. Quando a conexão se perde, a mesma chave de `consult` ou o ID em `await_result` permite retomar. Fechar o app preserva a tarefa no serviço; a entrega ao chat exige uma conexão do host.

Em `access: "project"` (padrão), a descoberta, a leitura e a evidência Git cobrem recursivamente `.agents/` e `.codex/` na raiz registrada. Isso inclui o catálogo `.agents/plugins/marketplace.json`, a ativação em `.codex/config.toml`, agentes, skills e novos subdiretórios. Essas árvores são de leitura. Continuam valendo as exclusões explícitas, os filtros de credenciais e a fronteira de links e montagens. Arquivos ignorados exigem uma referência concreta no pedido, em `references` ou no material já lido. Nas recusas de acesso, os eventos identificam a regra e o caminho relativo válido.

Para revisar o próprio pacote instalado, cite o arquivo distribuído pelo caminho completo relativo à raiz, como `plugins/cue-antigravity/bridge.mts` ou `plugins/cue-antigravity/skills/investigar/SKILL.md`. O serviço reconhece os arquivos da distribuição da sua versão. O `binding.json` gerado pelo instalador é privado. O pacote fica fora da descoberta, dos diffs Git e das propostas de escrita. Para os plugins irmãos valem as regras normais do projeto.

O Antigravity lê texto por trechos e PDFs por página física. A leitura registra a versão do arquivo e sua entrada no índice. O serviço confere as versões ao continuar e ao preparar edições ou a cópia de teste.

Use `required_evidence: ["git"]`, `["test"]` ou `["git", "test"]` quando o pedido exigir essas verificações. Uma proposta alterada exige teste da versão final. O parecer compacto inclui modalidade, seleção do provedor, contagem de arquivos abertos, uso do Git, testes, códigos de saída e truncamento. Um teste que termina em falha registra seu código. Os logs, as diferenças e os caminhos ficam em `result`.

Use `access: "text_only"` com `scope: "investigate"` para analisar o texto enviado. O serviço aceita apenas a resposta textual do provedor. A sessão funciona com o alvo de desenvolvimento parado. Uma réplica com `previous` herda a modalidade. Para mudar o acesso, abra uma nova sessão. Em caso de recusa do host, informe-a à pessoa.

Cada teste executa com UID 65534, diretório gravável temporário, rede desligada por padrão e sem montagens da conta, do host ou do socket Docker. O provedor solicita ações estruturadas ao serviço. [Contrato do turno ACP](https://agentclientprotocol.com/protocol/v1/prompt-turn)

Os escopos `propose` e `fix` permitem editar uma cópia isolada. O chat escolhe quando incorporar de acordo com o pedido da pessoa. Ao detectar conflito, o serviço informa os caminhos e conserva a proposta. Uma interrupção durante a incorporação deixa o estado `interrupted` e um diário com os caminhos do original e do temporário. Inspecione o diário e compare o conteúdo antes de solicitar `resume`. A operação verifica novamente o índice e os caminhos já aplicados.

## Aprovar uma operação fora do escopo

O protótipo aceita uma chave pública OpenSSH de dispositivo FIDO2 em `install --signer <chave-publica>`. A credencial do proprietário deve suportar presença e verificação de usuário. Para liberar rede de testes, registre também uma rede bridge dedicada com `--network <nome>`. O pedido exibido inclui o comando, a rede e a impressão digital da cópia que será testada.

Leia o pedido no chat. Em um terminal seu, execute o comando abaixo. O utilitário exibe os argumentos que vai assinar e solicita `allow` ou `deny`. A assinatura é verificada pelo serviço e consumida uma única vez. Uma continuação, outro pedido ou outra escolha altera os bytes assinados.

```powershell
python -B setup_cue.py decide --root F:\projetos\exemplo --task <id-da-tarefa> --identity-file <identidade-fido2>
```

Sem chave registrada, as operações comuns de investigação e proposta continuam disponíveis. Uma ação extra que depende de assinatura recebe diagnóstico. O projeto não inclui chave privada. O teste automatizado cobre recusa de decisão inválida, expiração e consumo único. O aceite com dispositivo físico e a experiência de confirmação na interface gráfica continuam pendentes.

## Reconectar e reproduzir o aceite

Depois de reabrir o projeto, use `list`, `status` e `result`. O serviço continua executando enquanto o Docker estiver ativo. No reinício, um turno em andamento passa a `uncertain`, com as evidências já gravadas. A limpeza pendente procura recursos pela identidade do projeto e da tarefa. Propostas permanecem no SQLite mesmo depois que o contêiner temporário desaparece.

```powershell
python -B -X utf8 -m unittest discover -s tests -v
python -B setup_cue.py build
$cueDesktop = Join-Path (Get-AppxPackage OpenAI.Codex).InstallLocation 'app\resources\codex.exe'
python -B -X utf8 acceptance/docker_check.py --codex $cueDesktop
python -B -X utf8 acceptance/native_check.py --codex $cueDesktop
python -B -X utf8 acceptance/workspace_mount.py
```

A suíte Docker cria seus próprios projetos, volumes e processos. A prova nativa usa o app-server do Desktop, o `agy` oficial e respostas de modelo em loopback. O teste exige que o chat receba uma mensagem final. O ensaio de junções cria links nativos do Windows, confirma que o marcador externo é alcançável na montagem e testa a fronteira no serviço.

Para repetir o aceite da 0.3.1, use a distribuição e a imagem correspondentes à 0.3.0 como ponto de partida. O primeiro comando compara a fila e as respostas nativas de `info` antes e depois do upgrade em um perfil temporário do Desktop. O segundo exercita leitura, estados Git e recusas na montagem real.

```powershell
python -B -X utf8 acceptance/release_upgrade.py --codex "$cueDesktop" --baseline "$fontes030" --previous-image "$imagem030" --image cue-service:0.3.1
python -B -X utf8 acceptance/workspace_mount.py --image cue-service:0.3.1
```

Para reproduzir a migração, guarde a distribuição 0.2.3 e o ID da imagem anterior antes do build. Passe-os ao verificador junto com a imagem candidata, preferencialmente pelo digest local. O verificador cria A, B e C em um único perfil temporário do Codex.

```powershell
python -B -X utf8 acceptance/migration_check.py --codex $cueDesktop --baseline $fontes023 --previous-image $imagemAnterior --image $imagemCandidata
```

Para conferir somente o projeto já migrado, use `acceptance/project_session.py --codex <executável> --root <raiz> --expected-ids <lista.json>`. A lista contém os IDs registrados antes da operação. O verificador abre uma sessão Local, chama o MCP pelo app-server e compara os arquivos instalados com a cópia efetivamente carregada. Depois de uma desinstalação, omita `--expected-ids` e informe o nome do vizinho em `--neighbor`.

A captura suporta repositórios comuns e sem commits, índice, alterações locais, arquivos novos e conteúdo binário. Um link, submódulo, índice dividido ou em conflito exige diagnóstico. O limite atual é de 2 MiB por arquivo, 12 mil arquivos e 48 MiB de conteúdo codificado por captura. O serviço filtra nomes sensíveis e formatos conhecidos de segredo. Use `--exclude-path` para excluir material privado específico do projeto. [Testes de acesso ao projeto](tests/test_workspace.py)
