"""Consulte o Antigravity a partir da raiz do projeto em análise."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys


GIT_READ = ("git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false")
GIT_DIFF = (*GIT_READ, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv")
COMPLETE_MARKER = "[CUE_REVIEW_COMPLETE]"
PARTIAL_MARKER = "[CUE_REVIEW_PARTIAL]"
DIAGNOSTIC_LIMIT = 2048


def commit_id(reference, env):
    if not reference.strip():
        raise ValueError("Informe uma referência Git com valor.")
    command = [*GIT_READ, "rev-parse", "--verify", "--end-of-options", f"{reference}^{{commit}}"]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            write_diagnostic(exc.stderr)
        raise ValueError(f"Não foi possível consultar o Git para resolver {reference!r}: {exc}") from exc
    write_diagnostic(result.stderr)
    object_id = result.stdout.strip()
    if result.returncode or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", object_id):
        raise ValueError(f"Referência Git local inválida: {reference!r}.")
    return object_id.decode("ascii")


def review_commands(paths, base, target, env):
    quoted_paths = []
    for path in paths:
        if os.name == "nt":
            path = path.replace("\\", "/")
        if (
            not path.strip()
            or path.startswith("/")
            or ".." in path.split("/")
            # Use um argumento entre aspas duplas compatível com os terminais do agy.
            or any(not char.isprintable() or char in '"$\x60%!^\\:“”„‟‘’‚‛' for char in path)
        ):
            raise ValueError(f"Caminho de revisão inválido: {path!r}. Use um caminho relativo literal.")
        normalized = "/".join(part for part in path.split("/") if part not in ("", "."))
        quoted_paths.append(f'"{normalized}"' if normalized else ".")
    pathspecs = ("--", *(quoted_paths or ["."]))

    if base is not None:
        revisions = (commit_id(base, env), commit_id("HEAD" if target is None else target, env))
        commands = (
            (*GIT_DIFF, "--stat", *revisions, *pathspecs),
            (*GIT_DIFF, *revisions, *pathspecs),
        )
    else:
        commands = (
            (*GIT_READ, "--literal-pathspecs", "status", "--short", "--untracked-files=all", *pathspecs),
            (*GIT_DIFF, "--stat", *pathspecs),
            (*GIT_DIFF, "--cached", "--stat", *pathspecs),
            (*GIT_DIFF, *pathspecs),
            (*GIT_DIFF, "--cached", *pathspecs),
        )
    return [" ".join(command) for command in commands]


def write_diagnostic(data):
    if isinstance(data, str):
        data = data.encode("utf-8", errors="backslashreplace")
    if data:
        sys.stderr.buffer.write(data)
        if not data.endswith(b"\n"):
            sys.stderr.buffer.write(b"\n")


def report_reply(result, review):
    write_diagnostic(result.stderr)
    failure_code = result.returncode or 1
    try:
        reply = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        reply = None
    if not isinstance(reply, dict):
        write_diagnostic("agy não devolveu um objeto JSON válido.")
        if result.stdout:
            write_diagnostic("Trecho da saída do agy:")
            write_diagnostic(result.stdout[:DIAGNOSTIC_LIMIT].decode("utf-8", errors="replace"))
        return failure_code

    conversation = reply.get("conversation_id")
    has_id = isinstance(conversation, str) and bool(conversation.strip())
    status = reply.get("status")
    error = reply.get("error")
    if result.returncode or error or status != "SUCCESS":
        reason = error or (f"status {status or 'ausente'}" if status != "SUCCESS" else
                           f"código de saída {result.returncode}")
        details = f" Conversa {conversation}." if has_id else ""
        write_diagnostic(f"Consulta ao agy falhou ({reason}).{details}")
        return failure_code
    if not has_id:
        write_diagnostic("Resposta inválida do agy. Falta o ID da conversa.")
        return failure_code

    response = reply.get("response")
    if not isinstance(response, str) or not response.strip():
        write_diagnostic(f"agy não devolveu uma resposta em texto. Conversa {conversation}.")
        return failure_code

    output = {"conversation_id": conversation, "response": response}
    if review:
        marker = response.lstrip().splitlines()[0].strip().strip("*\x60").strip()
        if marker == PARTIAL_MARKER:
            output["partial"] = True
        elif marker != COMPLETE_MARKER:
            output["verification_unconfirmed"] = True
    sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
    return 0


def main():
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pedido", help="Objetivo, fontes e entrega esperada")
    parser.add_argument("--conversation", metavar="ID", help="ID da conversa a retomar")
    parser.add_argument("--review", action="store_true", help="Revisão com Git somente leitura")
    parser.add_argument("--path", action="append", default=[], metavar="CAMINHO", help="Escopo relativo da revisão")
    parser.add_argument("--base", metavar="REF", help="Referência Git local de origem da comparação")
    parser.add_argument("--target", metavar="REF", help="Referência Git local de destino (padrão: HEAD)")
    parser.add_argument("--model", metavar="ID", help="Modelo do agy (veja agy models)")
    parser.add_argument(
        "--timeout",
        type=int,
        default=900,
        metavar="SEGUNDOS",
        help="Prazo da consulta em segundos (padrão: %(default)s)",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout precisa ser maior que zero.")
    if not args.review and (args.path or args.base is not None or args.target is not None):
        parser.error("--path, --base e --target exigem --review.")
    if args.target is not None and args.base is None:
        parser.error("--target exige --base.")

    agy = shutil.which("agy")
    if agy is None:
        sys.exit("agy não encontrado no PATH.")

    prompt = args.pedido
    settings = None
    env = None
    if args.review:
        env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
        try:
            commands = review_commands(args.path, args.base, args.target, env)
        except ValueError as exc:
            parser.error(str(exc))
        git_commands = "\n".join(commands)
        scope = "as mudanças locais" if args.base is None else "os dois commits da comparação"
        prompt += (
            "\n\nFaça a revisão em modo somente leitura e devolva o parecer nesta conversa, "
            "sem criar artefatos de planejamento ou aguardar aprovação. "
            f"Para consultar {scope} no Git, execute separadamente apenas os comandos necessários "
            "da lista abaixo, copiando cada linha literalmente. Respeite o escopo dos comandos "
            "também ao abrir as fontes com as ferramentas de leitura.\n"
            f"{git_commands}\n"
            f"Na primeira linha do parecer, escreva apenas {COMPLETE_MARKER} se concluiu as "
            f"verificações necessárias, ou {PARTIAL_MARKER} se alguma ficou pendente. "
            "No parecer parcial, diga qual verificação faltou e entregue os achados que puder sustentar."
        )
        settings = {
            "agentMode": "",
            "toolPermission": "request-review",
            "permissions": {
                "allow": [f"command({command})" for command in commands],
                "deny": ["write_file(*)"],
            },
        }

    command = [agy, "-p", prompt, "--output-format", "json", "--print-timeout", f"{args.timeout}s"]
    if settings is not None:
        command.extend(["--settings", json.dumps(settings, ensure_ascii=False)])
    if args.model is not None:
        command.extend(["--model", args.model])
    if args.conversation is not None:
        command.extend(["--conversation", args.conversation])
    try:
        # Deixe o agy devolver o próprio diagnóstico antes do limite do subprocesso.
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=args.timeout + 30
        )
    except subprocess.TimeoutExpired as exc:
        write_diagnostic(exc.stderr)
        write_diagnostic(f"agy ultrapassou {exc.timeout:g} segundos sem encerrar.")
        if not exc.stdout:
            return 124
        result = subprocess.CompletedProcess(command, 124, exc.stdout, b"")
    except OSError as exc:
        write_diagnostic(f"Não foi possível executar agy: {exc}")
        return 1
    return report_reply(result, args.review)


if __name__ == "__main__":
    sys.exit(main())
