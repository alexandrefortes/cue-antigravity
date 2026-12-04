# Cue Antigravity

Cue lets Codex Desktop ask Google Antigravity to investigate a local project. Antigravity can read the source, check Git and run the project's registered test in Docker. Codex receives a short report with the evidence you asked for. A text-only consultation works with just the text you send.

## Give this to your local agent

Paste this prompt into an agent that can run PowerShell and Docker on your Windows machine. A ChatGPT conversation with only web or cloud access can explain the setup. Installation and verification need access to your machine and Codex Desktop.

```text
Install Cue Antigravity from https://github.com/alexandrefortes/cue. Ask me which local Git project should receive Cue and which test command it should run if either is unclear. Keep the Cue checkout separate from my target project.

Read the README and OPERACAO.md. Check the prerequisites, build the images, identify the running container that mounts my project's Git root, and run the project-scoped installer. Preserve my changes and other plugins. Use the installer's optional --codex argument to reconcile the project catalog if needed. Avoid global plugin activation, including codex plugin add.

Give me the interactive login command when it is time to sign in. After I finish, verify the installation in a fresh Codex Desktop Local chat opened at my target root. Use Cue's native info and list tools, compare the registered project and task IDs, and report any check the host prevented.
```

## What the target project needs

- Windows with Codex Desktop, Git, Node.js 24 on the Desktop process's `PATH`, Python 3.11 or newer, and Docker Desktop running Linux containers.
- A local Git root with a `.git` directory. A running development container must bind-mount that exact root. Cue needs write access to apply a proposed patch.
- A test command that works in the development **image**. Cue starts a separate container from that image for each test. Include `/bin/sh`, `tar`, the test runner and its dependencies in the image. Cue requires an image without implicit `VOLUME` declarations. Supply the command as a JSON array with one string per argument, such as `["python","-m","pytest","-q"]` for a project that uses pytest.

## Install from PowerShell

Clone this repository into its own folder. Open PowerShell 7 in that **Cue checkout**, where `setup_cue.py` lives. For `$ProjectRoot`, enter the absolute path to the **project that will use Cue**.

```powershell
$ProjectRoot = (Resolve-Path -LiteralPath (Read-Host 'Target project Git root')).Path
python -B setup_cue.py build
python -B setup_cue.py targets --root "$ProjectRoot"
```

The first build downloads container images and the official Antigravity CLI. If `targets` returns `[]`, start the project's development container and check its bind mount. If several entries match, add `--container` and `--directory` to the install command using the values for the intended target.

```powershell
$TestArgv = Read-Host 'Test command as a JSON array'
python -B setup_cue.py install --root "$ProjectRoot" --test-json "$TestArgv"
```

Cue installs at `plugins/cue-antigravity/` under the target root. Its catalog entry uses `./plugins/cue-antigravity`, and the installer configures activation in the project's `.codex/config.toml`. To ask Desktop to refresh its cache during installation, append `--codex "$CueDesktop"` to the install command. For a Microsoft Store installation, set the variable first with this command.

```powershell
$CueDesktop = Join-Path (Get-AppxPackage OpenAI.Codex).InstallLocation 'app\resources\codex.exe'
```

**Sign in yourself** in an interactive terminal, from the Cue checkout. Complete the Google login in the CLI. Cue keeps the authenticated profile and task history in separate Docker volumes for this project.

```powershell
python -B setup_cue.py login --root "$ProjectRoot"
```

## Verify in Codex Desktop

Open the target root as a trusted project and start a **new Local chat**. Ask “Use Cue Antigravity's native MCP tools to call `info` and `list`. Show the registered project, loaded package and task IDs.”

Check the tool calls in the chat. The project identity in `info` should match `plugins/cue-antigravity/binding.json` in the target root. The loaded package can be in the Desktop cache. A fresh project's queue can be empty. On an existing installation, compare the task IDs with the ones recorded before installation. If the host blocks a call, report that verification as pending.

## Upgrade from 0.3.0

From the Cue 0.3.1 checkout, build the service image and upgrade the target project. Use the `$ProjectRoot` and `$CueDesktop` values from the installation steps above.

```powershell
docker build --target service -t cue-service:0.3.1 .
python -B setup_cue.py upgrade --root "$ProjectRoot" --service-image cue-service:0.3.1 --codex "$CueDesktop"
```

In a new Local chat, call `info` and check that both `bridge_version` and `service_version` report `0.3.1`.

## Docker security

**The Cue service is trusted infrastructure.** It mounts the registered Git root read-write at `/workspace`, its project state volume at `/state`, and the Docker engine socket at `/var/run/docker.sock`. That socket gives the controller authority to create containers and mount host files. Install a copy of Cue you trust on a machine and Docker engine you control.

| Component | What it can access |
| --- | --- |
| Antigravity provider | Has network access to reach the model and mounts this project's login profile. The project folder and Docker socket are absent. In project mode, the service sends requested evidence such as source excerpts, Git diffs and test output to the provider. In text-only mode, the service sends the supplied text and its session history. |
| Registered test | Runs against a disposable copy in `/work` as UID/GID 65534. The live project, account profile and Docker socket are absent. The root filesystem is read-only, all Linux capabilities are dropped, and the test has a 1 GiB memory limit, a 180-process limit and a 180-second execution timeout. Networking is off by default. A test can use a dedicated, preconfigured network only after a one-time FIDO2 authorization for that test command and snapshot. |
| Patch application | Proposed edits stay in the isolated copy until an authorized `patch apply` call. Cue requires a test run of the final proposed version and records the exit code. Before writing, the service checks the affected files and Git index entries. It reports conflicts and keeps the proposal for review. |

Use `--exclude-path` during installation for private material that should stay out of project evidence and test copies. Cue filters known credential paths and patterns. Review what your own tests print and what secrets your project image contains. The [Docker integration checks](acceptance/docker_check.py) and [Windows link and junction checks](acceptance/workspace_mount.py) show how the isolation is tested.

In project mode, the reviewer can discover, read and inspect Git changes throughout the checkout's root `.agents/` and `.codex/` directories. Both are read-only to proposals. Credential filters, explicit exclusions and checkout boundaries still apply. Ignored files need a concrete reference. To review Cue itself, supply the exact path of a distributed file such as `plugins/cue-antigravity/plugin.json`. The generated `binding.json` stays private.

For migration, upgrade, uninstall and approval procedures, see the [operations guide in Portuguese](OPERACAO.md). The [test suite](tests/) and [acceptance scripts](acceptance/) are available alongside the installer.
