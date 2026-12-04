"""Exercise routing at the stdio boundary without contacting Docker or a real Codex profile."""
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RoutingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name).resolve()
        self.profile = self.scratch / "profile"
        version = json.loads((ROOT/"plugin/plugin.json").read_text(encoding="utf8"))["version"]
        self.cache = self.profile/"plugins/cache/cue-personal/cue-antigravity"/version
        self.runtime = self.cache/"runtime"
        self.runtime.mkdir(parents=True)
        shutil.copyfile(ROOT/"plugin/bridge.mts", self.cache/"bridge.mts")
        (self.runtime/"host.json").write_text(json.dumps({"python":sys.executable, "profile":str(self.profile)}))
        self.log = self.profile/"runtime-calls"
        (self.runtime/"setup_cue.py").write_text(
            "import json,sys\nfrom pathlib import Path\n"
            "profile = Path(sys.argv[sys.argv.index('--profile') + 1])\n"
            "root = sys.argv[sys.argv.index('--root') + 1]\n"
            "with (profile/'runtime-calls').open('a',encoding='utf8') as f: print(root,file=f)\n"
            "print(json.dumps(dict(project='0'*24, root=root, service='invalid-fixture')))\n",
            encoding='utf8')
        self.a, self.b = (self.scratch/name for name in ("A","B"))
        for workspace in (self.a, self.b):
            workspace.mkdir()
            subprocess.run(["git","init","-q",str(workspace)],check=True)
        (self.a/"subdir").mkdir()
        self.ta, self.tb = str(uuid.uuid4()), str(uuid.uuid4())
        self.db = sqlite3.connect(self.profile/"state_5.sqlite")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, archived INTEGER)")
        self.db.executemany("INSERT INTO threads VALUES (?,?,0)", [(self.ta,str(self.a)),(self.tb,str(self.b))])
        self.db.commit()
        self.seq = 0
        self.process = subprocess.Popen(["node",str(self.cache/"bridge.mts")], cwd=self.cache,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf8")
        self.addCleanup(self.close)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(4)
        self.process.stdout.close()
        self.process.stderr.close()

    def send(self, packet):
        self.process.stdin.write(json.dumps({"jsonrpc":"2.0", **packet})+"\n")
        self.process.stdin.flush()

    def ask(self, method, params, roots=()):
        self.seq += 1
        self.send({"id":self.seq,"method":method,"params":params})
        while True:
            line = self.process.stdout.readline()
            if not line:
                self.fail("Bridge exited: "+self.process.stderr.read()[-1200:])
            message = json.loads(line)
            if message.get("method") == "roots/list":
                self.send({"id":message["id"],"result":{"roots":[{"uri":p.as_uri()} for p in roots]}})
                continue
            self.assertEqual(self.seq,message["id"])
            return message["result"]

    def init(self, roots=False):
        self.ask("initialize", {"capabilities":{"roots":{}} if roots else {}, "protocolVersion":"2025-06-18"})

    def meta(self, root, thread):
        return {"threadId":thread, "sessionId":thread, "x-codex-turn-metadata":{
            "thread_id":thread, "session_id":thread, "turn_id":str(uuid.uuid4()), "workspaces":{str(root):{}}}}

    def call(self, meta=None, roots=(), args=None):
        res = self.ask("tools/call", {"name":"info", "arguments":args or {}, "_meta":meta or {}}, roots)
        # Invalid fixture container IDs must never reach the engine.
        self.assertTrue(res["isError"])
        return res["content"][0]["text"]

    def seen(self):
        return self.log.read_text(encoding="utf8").splitlines() if self.log.exists() else []

    def test_each_call_resolves_its_own_host_turn(self):
        self.init()
        self.assertIn("info",[s["name"] for s in self.ask("tools/list",{})["tools"]])
        self.assertEqual([],self.seen())
        self.call(self.meta(self.a/"subdir", self.ta))
        self.call(self.meta(self.b, self.tb))
        self.call(self.meta(self.a, self.ta))
        self.assertEqual([str(self.a), str(self.b), str(self.a)], self.seen())

    def test_direct_call_uses_only_exact_persisted_thread(self):
        self.init()
        self.call({"threadId":self.tb})
        self.call({"threadId":self.ta})
        self.assertIn("confirmou",self.call({"threadId":str(uuid.uuid4())}))
        self.db.execute("UPDATE threads SET archived=1 WHERE id=?", (self.ta,))
        self.db.commit()
        self.assertIn("confirmou",self.call({"threadId":self.ta}))
        self.assertEqual([str(self.b),str(self.a)],self.seen())

    def test_model_arguments_cache_cwd_and_ambiguous_metadata_cannot_select(self):
        self.init()
        self.call()
        self.call({"threadId":self.tb},args={"root":str(self.a)})
        self.call(args={"_meta":self.meta(self.a,self.ta)})
        self.call({"threadId":self.tb, "sessionId":self.ta})
        meta = self.meta(self.a,self.ta)
        meta["x-codex-turn-metadata"]["turn_id"] = [str(uuid.uuid4())]
        self.call(meta)
        meta = self.meta(self.a,self.ta)
        meta["x-codex-turn-metadata"]["workspaces"][str(self.b)] = {}
        self.call(meta)
        self.assertEqual([],self.seen())

    def test_roots_must_be_unique_and_agree_with_turn_or_index(self):
        self.init(roots=True)
        self.call(roots=[self.a])
        self.call(self.meta(self.a,self.ta),roots=[self.b])
        self.call({"threadId":self.tb},roots=[self.a])
        self.call(roots=[self.a,self.b])
        self.call(roots=[])
        self.assertEqual([str(self.a)],self.seen())


if __name__ == "__main__":
    unittest.main()
