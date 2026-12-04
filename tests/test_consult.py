import asyncio
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock

from cue.antigravity import Antigravity
from cue.service import Service
from cue.store import Store


def options(model, efforts):
    return {"configOptions": [
        {"id": "model", "type": "select", "category": "model", "currentValue": model,
         "options": [{"value": "first"}, {"value": "second"}]},
        {"id": "thought_level", "type": "select", "category": "thought_level",
         "currentValue": efforts[0], "options": [{"value": e} for e in efforts]},
    ]}


class CompactConsultation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:", "test")
        self.addCleanup(self.store.db.close)
        self.service = Service(self.store, Path("."), Mock())

    async def test_reverse_completion_retry_and_approval(self):
        svc, store = self.service, self.store
        args = {"scope": "investigate", "goal": "independent review", "expected": "brief"}
        first_args = dict(args, key="one")
        first = asyncio.create_task(svc.dispatch("consult", first_args))
        second = asyncio.create_task(svc.dispatch("consult", dict(args, key="two")))
        await asyncio.sleep(0)
        one, two = store.claim(), store.claim()
        store.event(one, {"action": "git"})
        store.finish(two, "completed", {"git": "private diff", "tests": [{"output": "long log"}],
                                        "report": "b" * 5000, "selection": {"model": "second"}})
        reply = await asyncio.wait_for(second, 1)
        self.assertEqual(reply, {"task": two, "state": "completed", "report": "b" * 4000,
                                 "access": "project", "truncated": True, "files_opened": None,
                                 "git_used": True, "tests_run": 1, "test_exit_codes": [None],
                                 "selection": {"model": "second", "effort": None}})
        self.assertFalse(first.done())
        operation = store.permission(one, {"action": "test", "network": "test-network"})
        self.assertEqual((await first)["approval"], operation)
        store.finish(one, "failed", {"report": "human decision pending at shutdown"})
        retry = await svc.dispatch("consult", first_args)
        self.assertEqual(retry, await svc.dispatch("await_result", {"task": one}))
        self.assertEqual(retry["state"], "failed")
        self.assertEqual(store.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)
        self.assertFalse(svc.listeners)

    async def test_model_selected_before_model_specific_effort(self):
        acp = Antigravity(None)
        acp.session = "test"
        acp.read_options(options("first", ["max"]))
        acp.call = AsyncMock(side_effect=[(options("second", ["low", "high"]), ""),
                                         (options("second", ["high", "low"]), "")])
        await acp.configure("second", "high")
        self.assertEqual(acp.selection, {"model": "second", "effort": "high"})
        self.assertEqual([x.args[1]["configId"] for x in acp.call.await_args_list],
                         ["model", "thought_level"])
        with self.assertRaisesRegex(ValueError, "indisponível"):
            await acp.configure("second", "max")
        acp.call = AsyncMock(return_value=(options("second", ["high", "low"]), ""))
        with self.assertRaisesRegex(ValueError, "não confirmou"):
            await acp.configure("second", "low")
