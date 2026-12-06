# Cue Antigravity

Cue lets Codex Desktop delegate an objective to Google Antigravity. The CLI runs a native ACP turn with Git, ripgrep and the authorized project files in an isolated workspace. Cue records activity, runs the registered verification when requested, and returns a report. Use `text_only` for a critique of supplied text.

Cue 0.5.0 installs once in your personal Codex profile. Open any supported local Git checkout in that profile to use it. Each checkout has its own queue, history and patch proposals. One Antigravity login serves the profile.

## Give this to your local agent

Paste this prompt into an agent that can run PowerShell, Git and Docker on your Windows machine. A web-only chat can guide you through the same commands.

```text
Install Cue Antigravity from https://github.com/alexandrefortes/cue in my personal Codex Desktop profile. Clone the repository into a separate source folder, read its README and OPERACAO.md, check the prerequisites, build the images and run the personal installer. Preserve my files and other plugins. If Cue is already installed per project, inventory those installations and show me the roots before migrating anything.

Give me the interactive login command so I can sign in myself. Verify Cue in a fresh Local chat opened at my intended Git checkout using the native info and list tools. Show the confirmed root, plugin and service versions, and a known queue ID if the checkout has history. If the host refuses a check, tell me which one. Only configure a test runner if I ask for project tests.
```

## Install on Windows

Use PowerShell 7, Git, Python 3.11 or newer, Node.js 24 on the Desktop process's `PATH`, Codex Desktop with its plugin CLI and Docker Desktop running Linux containers. The first build downloads container images and Google's Antigravity CLI. Run these commands from a separate Cue source checkout.

```powershell
git clone https://github.com/alexandrefortes/cue.git
Set-Location cue
python -B setup_cue.py build
python -B setup_cue.py install
python -B setup_cue.py login
```

Complete the Google sign-in in your own terminal. Keep the login code and tokens there. The installer uses `CODEX_HOME` when set and otherwise uses your home directory's `.codex`. It registers the local marketplace `cue-personal` and enables `cue-antigravity@cue-personal`. If several Codex executables are installed, pass the Desktop binary using `--codex`. For a Microsoft Store installation:

```powershell
$CueDesktop = Join-Path (Get-AppxPackage OpenAI.Codex).InstallLocation 'app\resources\codex.exe'
python -B setup_cue.py install --codex "$CueDesktop"
```

## Verify the active checkout

Open the Git root as a trusted **Local** project in Codex Desktop and start a new chat. Ask “Call Cue's native `info` and `list`. Show the checkout root, loaded package, versions and queue IDs.”

Look for the intended root, `0.5.0` in both version fields, and the shared cache under `plugins/cache/cue-personal/cue-antigravity/0.5.0` in your Codex profile. Cue obtains the checkout from the host's session and starts its Docker service on first use. On a checkout with history, match a known task ID. On a fresh checkout, the queue can be empty.

The supported checkout has a local `.git` directory. If a chat has several workspace roots or an ephemeral chat does not identify its root, open a fresh Local chat for the intended checkout. The [two-checkout acceptance test](acceptance/personal_fixture.py) exercises the native Desktop connection with a disposable profile, two files with the same name, and two consecutive upgrades.

## Add a test when you need one

Source reviews and Git checks can run before a test runner is configured. For tests and code-change proposals, start a development container that bind-mounts the checkout's Git root. Its image must include `/bin/sh`, `tar`, the test command and its dependencies. Use an image without implicit Docker `VOLUME` declarations.

```powershell
$ProjectRoot = (Resolve-Path -LiteralPath (Read-Host 'Checkout Git root')).Path
python -B setup_cue.py targets --root "$ProjectRoot"
$TestArgv = Read-Host 'Test command as a JSON array, e.g. ["python","-m","pytest","-q"]'
python -B setup_cue.py configure --root "$ProjectRoot" --test-json "$TestArgv"
```

If several containers match, add `--container` and `--directory` to `configure` with the values from `targets`. Cue stores the test settings in the personal profile for this checkout. To request evidence, ask, for example, “Use Cue to check Git and run the registered test. Give me the finding, its source and the exit code.” A failing test counts as a run.

## Upgrade, migrate or uninstall

After obtaining the new Cue sources, run `python -B setup_cue.py build` and `python -B setup_cue.py upgrade` once. For custom image tags, pass the same `--service-image` and `--provider-image` values to both commands. Start a fresh Local chat to verify the new versions.

For an older per-project installation, first run `python -B setup_cue.py inventory-legacy` and record that checkout's task IDs. Run `python -B setup_cue.py migrate-legacy --root "$ProjectRoot"` for the intended checkout and compare its queue afterward. Legacy volumes stay available. The optional `import-login --root "$ProjectRoot"` imports the account credential from that specific legacy project only with the account owner's explicit authorization.

To remove the personal plugin, run `python -B setup_cue.py uninstall` and open a fresh chat. The account volume, checkout state and test preferences survive removal. The older `uninstall --root "$ProjectRoot"` command removes only that checkout's legacy installation. See the [operations guide in Portuguese](OPERACAO.md).

## Docker security

The Cue service is trusted infrastructure. It mounts the checkout read-write at `/workspace`, its state volume at `/state`, and the Docker engine socket at `/var/run/docker.sock`. The socket gives the controller authority to create containers and mount host files. Install a distribution you trust on a machine and engine you control.

| Component | Access |
| --- | --- |
| Antigravity provider | Uses a private home for the checkout and connects to the model. A helper with networking disabled synchronizes the login credential with the personal account. Project mode gives the CLI a filtered copy at `/project` with real Git metadata and no host checkout or Docker socket mount. Investigation mounts it read-only. Development makes only the project copy editable. Text mode has no project mount. |
| Native terminal | Runs in the Antigravity Linux terminal sandbox with network access disabled for commands. The Cue container drops capabilities and uses a restricted seccomp profile that supports nested user namespaces. The task policy is mounted read-only. |
| Registered test | Runs in a disposable copy as UID/GID 65534, without host, account or socket mounts. The container drops Linux capabilities, uses a read-only root filesystem and has a 1 GiB memory limit, 180-process limit and 180-second execution timeout. Networking is off by default. A dedicated test network requires a signed one-time authorization. |
| Proposed changes | Cue requires a test run of the final edited copy. Before applying a proposal, it rechecks affected files and Git index entries. Conflicts leave the proposal available for review. |

The Git copy preserves authorized working files, the index and HEAD ancestry. If the policy excludes an object, the projected history can have different commit IDs. `.agents/` and `.codex/` are available recursively and protected from writes. Cue asks the agent to read relevant project instructions as text, with automatic hook and MCP discovery disabled. Ignored files outside the two configuration trees require a concrete reference. Configure further exclusions with `configure --root "$ProjectRoot" --exclude-path relative/path`. [Operational limits and recovery](OPERACAO.md) · [Offline tests](tests/test_native.py)
