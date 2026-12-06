"""Summarize ACP observations without persisting tool inputs or outputs."""
import posixpath
import re
import shlex

from .antigravity import safe_identifier
from .workspace import sensitive, valid_relative_path

TOOLS = {"read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode", "other"}
STATUSES = {"pending", "in_progress", "completed", "failed", "cancelled"}
GIT_READS = {"status", "diff", "log", "show", "ls-files", "ls-tree", "rev-parse", "blame"}
MAX_EVENTS = 4000


def tracked_path(value, allowed):
    if not isinstance(value, str):
        return None
    if value.startswith("/project/"):
        value = value[len("/project/"):]
    elif value.startswith("./"):
        value = value[2:]
    if valid_relative_path(value) and allowed(value) and not sensitive(value.encode("utf-8")):
        return value
    return None


def reported_paths(update):
    locations = update.get("locations")
    locations = locations if isinstance(locations, list) else []
    paths = [item.get("path") for item in locations[:50] if isinstance(item, dict)]
    args = update.get("rawInput")
    if isinstance(args, dict):
        for key, value in args.items():
            if isinstance(key, str) and key.replace("_", "").lower() in ("path", "filepath", "absolutepath", "targetfile"):
                paths.append(value)
    return paths


def raw_paths(update, allowed):
    return sorted({clean for item in reported_paths(update) if (clean := tracked_path(item, allowed))})


def git_reads(update):
    args = update.get("rawInput")
    if not isinstance(args, dict):
        return set()
    command = next((value for key, value in args.items() if isinstance(key, str) and
                    key.replace("_", "").lower() in ("command", "commandline")
                    and isinstance(value, str)), "")
    if not command or len(command) > 32768:
        return set()
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return set()
    if len(words) >= 2 and posixpath.basename(words[0]) == "git" and words[1] in GIT_READS:
        return {words[1]}
    return set()


def execution_failure(update):
    output = update.get("rawOutput")
    if isinstance(output, dict):
        if output.get("error"):
            return True
        output = output.get("output")
    if isinstance(output, str) and output.startswith(("Command failed to run:", "Encountered error in tool")):
        return True
    blocks = update.get("content")
    if isinstance(blocks, list):
        for block in blocks:
            content = block.get("content") if isinstance(block, dict) else None
            text = content.get("text") if isinstance(content, dict) else None
            if isinstance(text, str) and text.startswith(("Command failed to run:", "Encountered error in tool")):
                return True
    return False


class Evidence:
    def __init__(self, result, allowed, emit):
        self.result, self.allowed, self.emit = result, allowed, emit
        self.calls = {}
        self.opened, self.listed, self.git = set(), set(), set()
        self.received = 0

    def __call__(self, update):
        typ = update["sessionUpdate"]
        if typ == "usage_update":
            used, size = update.get("used"), update.get("size")
            if type(used) is int and type(size) is int and 0 <= used <= size <= 100_000_000:
                self.result["context_usage"] = {"used": used, "size": size}
            return
        if typ in ("plan", "compaction_update"):
            name = "planning" if typ == "plan" else "context_compaction"
            if self.received < MAX_EVENTS:
                self.received += 1
                self.emit({"action": name})
            return
        if typ not in ("tool_call", "tool_call_update"):
            return
        identifier = safe_identifier(update.get("toolCallId"))
        if not identifier or self.received >= MAX_EVENTS:
            self.result["observations_limited"] = True
            return
        current = self.calls.setdefault(identifier, {"number": len(self.calls) + 1, "kind": "other", "operation": None,
                                                     "paths": set(), "git": set(), "status": None})
        kind, name = safe_identifier(update.get("kind")), safe_identifier(update.get("name"))
        if kind in TOOLS:
            current["kind"] = kind
        if name:
            # Names advertised by native tools can be displayed; never echo a title.
            normalized = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()
            family = next((part for part in ("read", "list", "grep", "search", "glob", "command", "terminal")
                           if part in normalized), None)
            current["operation"] = family
        current["paths"].update(raw_paths(update, self.allowed))
        current["git"].update(git_reads(update))
        status = update.get("status")
        if status == "completed" and execution_failure(update):
            status = "failed"
        if not isinstance(status, str) or status not in STATUSES or status == current["status"]:
            return
        current["status"] = status
        self.received += 1
        detail = {"action": "native_tool", "call": current["number"],
                  "kind": current["kind"], "status": status}
        if status == "completed":
            paths = sorted(current["paths"])[:50]
            operation = current["operation"]
            if operation == "list":
                self.listed.update(paths)
            elif current["kind"] == "read" and operation not in ("grep", "search", "glob"):
                self.opened.update(paths)
                if paths:
                    detail["read_targets"] = paths
            if current["git"]:
                self.git.update(current["git"])
                detail["git"] = sorted(current["git"])
        self.result.update(opened=sorted(self.opened), list_targets=sorted(self.listed),
                           git_operations=sorted(self.git),
                           git_used=bool(self.git), observed_tools=len(self.calls))
        self.emit(detail)
