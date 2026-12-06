"""ACP v1 over stdio. The provider owns tools, context and prompt execution."""
import asyncio
import json
import re

from . import __version__

MAX_FRAME = 8 * 1024**2
MAX_REPORT = 1024**2
CONTROL_TIMEOUT = 120
IDLE_TIMEOUT = 300
TURN_TIMEOUT = 3600
PERMISSION_TIMEOUT = 300
MAX_BAD_FRAMES = 3

MESSAGES = {
    "authentication": "Login do Google necessário no perfil do Cue (setup_cue.py login).",
    "provider_unavailable": "Provedor Antigravity indisponível.",
    "provider_error": "O provedor encerrou a operação com erro.",
    "context_limit": "O provedor atingiu o limite de contexto ou de saída do modelo.",
    "transport": "O transporte ACP foi interrompido.",
    "frame_limit": "Uma mensagem ACP excedeu o limite de transporte do Cue.",
    "syntax": "O provedor enviou mensagens ACP com sintaxe inválida.",
    "structure": "O provedor enviou mensagens ACP incompatíveis.",
    "incomplete_frame": "O processo encerrou com um fragmento ACP incompleto.",
    "process_exit": "O processo ACP encerrou antes de confirmar a operação.",
    "idle_timeout": "O ACP ficou sem progresso pelo prazo de inatividade do Cue.",
    "deadline": "O turno atingiu o prazo total do Cue.",
    "empty": "O ACP concluiu o turno sem um parecer textual.",
}


class ACPError(ValueError):
    def __init__(self, category):
        super().__init__(MESSAGES[category])
        self.category = category


def safe_identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:/+-]{1,160}", value) else None


def safe_agent_info(info):
    if not isinstance(info, dict):
        return None
    version = safe_identifier(info.get("version"))
    return {"version": version} if version else None


class Antigravity:
    def __init__(self, process, *, cwd="/session", update=None, approve=None, diagnostic=None):
        self.p, self.cwd = process, cwd
        self.update = update or (lambda _: None)
        self.approve = approve
        self.diagnostic = diagnostic or (lambda _: None)
        self.seq = 0
        self.session = None
        self.version = None
        self.options = {}
        self.capabilities = {}
        self.chunks = []
        self.stop = None
        self.report_size = 0
        self.fragment_count = 0
        self.truncated = False
        self.total_errors = 0
        self.consecutive_errors = 0
        self.permission_ids = set()
        self.in_prompt = False

    def read_options(self, result):
        if "configOptions" not in result:
            return
        if not isinstance(result["configOptions"], list):
            raise ACPError("structure")
        self.options = {
            opt["category"]: opt for opt in result["configOptions"]
            if isinstance(opt, dict) and opt.get("type") == "select"
            and opt.get("category") in ("model", "thought_level")
            and safe_identifier(opt.get("id")) and safe_identifier(opt.get("currentValue"))
        }

    @property
    def selection(self):
        return {key: self.options[category]["currentValue"]
                for key, category in (("model", "model"), ("effort", "thought_level"))
                if category in self.options}

    async def configure(self, model, effort):
        for category, value in (("model", model), ("thought_level", effort)):
            if value is None:
                continue
            option = self.options.get(category, {})
            choices = []
            for choice in option.get("options", []):
                if not isinstance(choice, dict):
                    continue
                if safe_identifier(choice.get("value")):
                    choices.append(choice["value"])
                choices.extend(item["value"] for item in choice.get("options", [])
                               if isinstance(item, dict) and safe_identifier(item.get("value")))
            if value not in choices:
                raise ValueError(f"{category} indisponível nesta sessão. Opções: {', '.join(choices) or 'nenhuma'}")
            if option.get("currentValue") != value:
                self.read_options(await self.call("session/set_config_option", {
                    "sessionId": self.session, "configId": option["id"], "value": value,
                }))
        requested = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
        if not requested.items() <= self.selection.items():
            raise ValueError("O provedor não confirmou o modelo ou esforço solicitado")

    async def send(self, obj):
        try:
            self.p.stdin.write((json.dumps({"jsonrpc": "2.0", **obj}) + "\n").encode())
            await self.p.stdin.drain()
        except (BrokenPipeError, ConnectionError, OSError) as exc:
            raise ACPError("transport") from exc

    def invalid(self, category, raw, method, position=None):
        self.total_errors += 1
        self.consecutive_errors += 1
        self.diagnostic({
            "category": category, "operation": self.seq, "method": method,
            "consecutive_errors": self.consecutive_errors, "total_errors": self.total_errors,
            "bytes": len(raw), "position": position, "fragments": self.fragment_count,
        })
        if self.consecutive_errors >= MAX_BAD_FRAMES:
            raise ACPError(category)

    def valid_envelope(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return False
        if "method" in msg:
            return (isinstance(msg["method"], str) and isinstance(msg.get("params", {}), dict)
                    and ("id" not in msg or type(msg["id"]) in (str, int)))
        return (type(msg.get("id")) in (int, str) and ("result" in msg) != ("error" in msg)
                and isinstance(msg.get("result", msg.get("error")), dict))

    async def read(self, method, timeout):
        try:
            async with asyncio.timeout(timeout):
                raw = await self.p.stdout.readuntil(b"\n")
        except asyncio.LimitOverrunError as exc:
            raise ACPError("frame_limit") from exc
        except asyncio.IncompleteReadError as exc:
            raise ACPError("incomplete_frame" if exc.partial else "process_exit") from exc
        except TimeoutError as exc:
            raise ACPError("idle_timeout") from exc
        except (ConnectionError, OSError) as exc:
            raise ACPError("transport") from exc
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self.invalid("syntax", raw, method, getattr(exc, "pos", getattr(exc, "start", None)))
            return None
        except (RecursionError, ValueError):
            self.invalid("structure", raw, method)
            return None
        if not self.valid_envelope(msg):
            self.invalid("structure", raw, method)
            return None
        msg["_wire_size"] = len(raw)
        return msg

    @staticmethod
    def provider_error(error):
        code = error.get("code")
        message = str(error.get("message", ""))[:1024].lower()
        if code == -32000 or re.search(r"authentication|unauthenticated|sign in|login required", message):
            return ACPError("authentication")
        if re.search(r"context (?:window|length|limit)|resource exhausted.*token|too many tokens", message):
            return ACPError("context_limit")
        if code in (429, 502, 503, 504) or re.search(r"unavailable|quota|rate.limit|overloaded", message):
            return ACPError("provider_unavailable")
        return ACPError("provider_error")

    async def permission(self, msg, arg):
        rid = msg["id"]
        if rid in self.permission_ids:
            raise ACPError("structure")
        self.permission_ids.add(rid)
        outcome = {"outcome": "cancelled"}
        try:
            async with asyncio.timeout(PERMISSION_TIMEOUT):
                if self.in_prompt and arg.get("sessionId") == self.session and self.approve:
                    options = arg.get("options")
                    if isinstance(options, list):
                        options = [opt for opt in options if isinstance(opt, dict)
                                   and safe_identifier(opt.get("optionId"))]
                        approved = await self.approve(arg)
                        wanted = "allow_once" if approved else "reject_once"
                        match = next((option["optionId"] for option in options if option.get("kind") == wanted), None)
                        if match is not None:
                            outcome = {"outcome": "selected", "optionId": match}
        except (asyncio.CancelledError, TimeoutError):
            await self.send({"id": rid, "result": {"outcome": outcome}})
            raise
        await self.send({"id": rid, "result": {"outcome": outcome}})

    async def notification(self, msg, method):
        arg = msg.get("params", {})
        if "id" in msg:
            if msg["method"] == "session/request_permission":
                await self.permission(msg, arg)
            else:
                await self.send({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported client method"}})
            return True
        if msg["method"] != "session/update" or method != "session/prompt" or arg.get("sessionId") != self.session:
            return True
        update = arg.get("update")
        if not isinstance(update, dict) or not isinstance(update.get("sessionUpdate"), str):
            return False
        if update["sessionUpdate"] == "agent_message_chunk":
            content = update.get("content")
            if not isinstance(content, dict):
                return False
            if content.get("type") == "text":
                if not isinstance(content.get("text"), str):
                    return False
                self.message(content["text"])
        else:
            if update["sessionUpdate"] == "config_option_update":
                self.read_options(update)
            self.update(update)
        return True

    def message(self, text):
        encoded = text.encode("utf-8", "surrogatepass")
        room = max(0, MAX_REPORT - self.report_size)
        self.report_size += len(encoded)
        self.fragment_count += 1
        if not text:
            return
        if len(encoded) <= room:
            self.chunks.append(text)
        else:
            self.truncated = True
            if room:
                self.chunks.append(encoded[:room].decode("utf-8", "ignore"))

    @property
    def report(self):
        return "".join(self.chunks).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").strip()

    async def call(self, method, params):
        self.seq += 1
        rid = self.seq
        is_turn = method == "session/prompt"
        idle = IDLE_TIMEOUT if is_turn else CONTROL_TIMEOUT
        try:
            async with asyncio.timeout(TURN_TIMEOUT if is_turn else CONTROL_TIMEOUT + 1):
                await self.send({"id": rid, "method": method, "params": params})
                deadline = asyncio.get_running_loop().time() + idle
                while True:
                    msg = await self.read(method, max(0, deadline - asyncio.get_running_loop().time()))
                    if msg is None:
                        continue
                    if "method" in msg:
                        if not await self.notification(msg, method):
                            self.invalid("structure", range(msg["_wire_size"]), method)
                            continue
                        arg = msg.get("params", {})
                        update = arg.get("update")
                        if (msg["method"] == "session/request_permission" or
                                (msg["method"] == "session/update" and arg.get("sessionId") == self.session and
                                 isinstance(update, dict) and update.get("sessionUpdate") in {
                                     "agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update",
                                     "plan", "usage_update", "compaction_update",
                                 })):
                            deadline = asyncio.get_running_loop().time() + idle
                    elif type(msg["id"]) is int and msg["id"] == rid:
                        self.consecutive_errors = 0
                        if "error" in msg:
                            raise self.provider_error(msg["error"])
                        return msg["result"]
                    self.consecutive_errors = 0
        except TimeoutError as exc:
            raise ACPError("deadline") from exc

    async def start(self, previous):
        init = await self.call("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "cue", "version": __version__},
        })
        if init.get("protocolVersion") != 1 or not isinstance(init.get("agentCapabilities", {}), dict):
            raise ACPError("structure")
        self.capabilities = init.get("agentCapabilities", {})
        self.version = safe_agent_info(init.get("agentInfo"))
        params = {"cwd": self.cwd, "mcpServers": []}
        if previous:
            if not self.capabilities.get("loadSession"):
                raise ValueError("CLI sem suporte a carregar sessão")
            result = await self.call("session/load", {**params, "sessionId": previous})
            if result.get("sessionId", previous) != previous:
                raise ValueError("Identidade de sessão divergente na continuação")
            self.session = previous
        else:
            result = await self.call("session/new", params)
            self.session = result.get("sessionId")
        if not isinstance(self.session, str) or not 0 < len(self.session) <= 256:
            raise ACPError("structure")
        self.read_options(result)
        return self.session

    async def turn(self, text):
        self.in_prompt = True
        result = await self.call("session/prompt", {
            "sessionId": self.session, "prompt": [{"type": "text", "text": text}],
        })
        self.in_prompt = False
        self.stop = safe_identifier(result.get("stopReason"))
        if self.stop not in ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"):
            raise ACPError("structure")
        if self.stop == "end_turn" and not self.report:
            raise ACPError("empty")
        return self.report

    async def cancel(self):
        self.approve = None
        await self.send({"method": "session/cancel", "params": {"sessionId": self.session}})
        try:
            async with asyncio.timeout(2):
                while True:
                    msg = await self.read("session/prompt", 2)
                    if msg and "method" in msg:
                        await self.notification(msg, "session/prompt")
                    elif msg and msg["id"] == self.seq:
                        if msg.get("result", {}).get("stopReason") == "cancelled":
                            self.stop = "cancelled"
                        break
        except (ACPError, TimeoutError):
            pass
        self.in_prompt = False

    async def close(self):
        if self.p.returncode is not None:
            return
        try:
            if self.session and self.in_prompt:
                await self.cancel()
            elif self.session and "close" in (self.capabilities.get("sessionCapabilities") or {}):
                try:
                    async with asyncio.timeout(2):
                        await self.call("session/close", {"sessionId": self.session})
                except (ACPError, TimeoutError):
                    pass
            self.p.stdin.close()
            await asyncio.wait_for(self.p.wait(), 2)
        except (ACPError, OSError, TimeoutError):
            if self.p.returncode is None:
                self.p.kill()
                await self.p.wait()
