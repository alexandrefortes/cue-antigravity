"""ACP v1 stdio adapter. Only matching, completed prompt turns can publish text."""
import asyncio
import json
from . import __version__


class InvalidAction(ValueError):
    """The provider completed the ACP turn but did not emit an action."""


class Antigravity:
    def __init__(self, process):
        self.p = process
        self.seq = 0
        self.session = None
        self.version = None
        self.options = {}

    def read_options(self, result):
        self.options = {
            opt["category"]: opt for opt in result.get("configOptions", [])
            if opt.get("type") == "select" and opt.get("category") in ("model", "thought_level")
        }

    @property
    def selection(self):
        return {key: self.options[category]["currentValue"]
                for key, category in (("model", "model"), ("effort", "thought_level"))
                if category in self.options}

    async def configure(self, model, effort):
        # The model determines which thinking levels the server offers.
        for category, value in (("model", model), ("thought_level", effort)):
            if value is None:
                continue
            option = self.options.get(category, {})
            choices = [v.get("value") for v in option.get("options", [])]
            if value not in choices:
                raise ValueError(f"{category} indisponível nesta sessão. Opções: {', '.join(choices) or 'nenhuma'}")
            if option.get("currentValue") != value:
                updated, _ = await self.call("session/set_config_option", {
                    "sessionId": self.session, "configId": option["id"], "value": value,
                })
                self.read_options(updated)
        requested = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
        if not requested.items() <= self.selection.items():
            raise ValueError("O provedor não confirmou o modelo ou esforço solicitado")

    async def send(self, obj):
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", **obj}) + "\n").encode())
        await self.p.stdin.drain()

    async def call(self, method, params):
        self.seq += 1
        rid = self.seq
        await self.send({"id": rid, "method": method, "params": params})
        chunks = []
        size = 0
        async with asyncio.timeout(300):
            while raw := await self.p.stdout.readline():
                msg = json.loads(raw)
                if msg.get("jsonrpc") != "2.0":
                    raise ValueError("Mensagem ACP inválida")
                if "method" in msg:
                    arg = msg.get("params", {})
                    if "id" in msg:
                        # Native tools run in the account container. All project actions go through
                        # the typed action loop and the isolated runner, including approved actions.
                        if msg["method"] == "session/request_permission":
                            await self.send(
                                {"id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}}
                            )
                        else:
                            await self.send(
                                {
                                    "id": msg["id"],
                                    "error": {
                                        "code": -32601,
                                        "message": "Unsupported client operation",
                                    },
                                }
                            )
                    elif (
                        method == "session/prompt"
                        and msg["method"] == "session/update"
                        and arg.get("sessionId") == self.session
                    ):
                        update = arg.get("update", {})
                        content = update.get("content", {})
                        if (
                            update.get("sessionUpdate") == "agent_message_chunk"
                            and content.get("type") == "text"
                        ):
                            size += len(content["text"])
                            if size > 256000:
                                raise ValueError("Resposta ACP acima do limite")
                            chunks.append(content["text"])
                elif type(msg.get("id")) is int and msg["id"] == rid:
                    if "error" in msg:
                        err = msg["error"]
                        if err.get("code") == -32000 or "auth" in str(err.get("message", "")).lower():
                            raise ValueError(
                                "Login do Google necessário no perfil deste projeto (setup_cue.py login)"
                            )
                        raise ValueError(f"Falha ACP em {method} (código {err.get('code')})")
                    return msg["result"], "".join(chunks)
        raise ValueError("ACP encerrou antes da resposta final")

    async def start(self, previous):
        init, _ = await self.call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "cue", "version": __version__},
            },
        )
        if init.get("protocolVersion") != 1:
            raise ValueError("Versão ACP incompatível")
        self.version = init.get("agentInfo")
        params = {"cwd": "/session", "mcpServers": []}
        if previous:
            if not init.get("agentCapabilities", {}).get("loadSession"):
                raise ValueError("CLI sem suporte a carregar sessão")
            result, _ = await self.call("session/load", {**params, "sessionId": previous})
            if result.get("sessionId", previous) != previous:
                raise ValueError("Identidade de sessão divergente na continuação")
            self.session = previous
        else:
            result, _ = await self.call("session/new", params)
            self.session = result["sessionId"]
        if not isinstance(self.session, str) or not self.session:
            raise ValueError("Sessão ACP ausente")
        self.read_options(result)
        return self.session

    async def turn(self, text):
        result, body = await self.call(
            "session/prompt", {"sessionId": self.session, "prompt": [{"type": "text", "text": text}]}
        )
        if result.get("stopReason") != "end_turn" or not body.strip():
            raise ValueError("Turno ACP sem resposta final confirmada")
        body = body.strip()
        if body.startswith("\x60\x60\x60") and body.endswith("\x60\x60\x60"):
            body = body[3:-3].strip().removeprefix("json").strip()
        try:
            value = json.loads(body)
        except json.JSONDecodeError as exc:
            raise InvalidAction("Ação JSON inválida") from exc
        if not isinstance(value, dict):
            raise InvalidAction("Ação estruturada inválida")
        return value

    async def close(self):
        if self.p.returncode is None:
            try:
                if self.session:
                    await self.send({"method": "session/cancel", "params": {"sessionId": self.session}})
                self.p.stdin.close()
                await asyncio.wait_for(self.p.wait(), 1)
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                if self.p.returncode is None:
                    self.p.kill()
                    await self.p.wait()
