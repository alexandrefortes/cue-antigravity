# Cue Antigravity

Cue lets Codex Desktop delegate a review to Google Antigravity. Antigravity opens the relevant sources, checks Git or runs the project's test when requested. Codex receives a compact report. For a critique of supplied text, use `text_only`.

Cue 0.4.2 installs once in your personal Codex profile. Open any supported local Git checkout in that profile to use it. Each checkout has its own queue, history and patch proposals. One Antigravity login serves the profile.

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

Look for the intended root, `0.4.2` in both version fields, and the shared cache under `plugins/cache/cue-personal/cue-antigravity/0.4.2` in your Codex profile. Cue obtains the checkout from the host's session and starts its Docker service on first use. On a checkout with history, match a known task ID. On a fresh checkout, the queue can be empty.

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
| Antigravity provider | Mounts a private home for the active checkout and uses the network to reach the model. A helper with networking disabled synchronizes only the login credential with the personal account. Conversation files stay in that checkout's provider home. The provider has no checkout mount or Docker socket. In project mode, the service can send source excerpts, Git diffs and test output. In text-only mode, it sends the supplied text and that session's history. |
| Registered test | Runs in a disposable copy as UID/GID 65534, without host, account or socket mounts. The container drops Linux capabilities, uses a read-only root filesystem and has a 1 GiB memory limit, 180-process limit and 180-second execution timeout. Networking is off by default. A dedicated test network requires a signed one-time authorization. |
| Proposed changes | Cue requires a test run of the final edited copy. Before applying a proposal, it rechecks affected files and Git index entries. Conflicts leave the proposal available for review. |

In project mode, Antigravity can read eligible files under the checkout's root `.agents/` and `.codex/`. Both trees are read-only to proposals. Ignored files need a concrete reference. Use `configure --root "$ProjectRoot" --exclude-path relative/path` to omit private material from reads, Git evidence and test copies. Review what your tests print and what secrets your test image contains. [Workspace policy tests](tests/test_workspace.py) and [Docker mount checks](acceptance/workspace_mount.py) cover sensitive files, exclusions and filesystem links.
