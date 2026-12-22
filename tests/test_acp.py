import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from mlx_worker import acp


class AgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "hello.txt"
        self.file.write_text("hello world")
        self.events = []
        self.agent = acp.Agent(["local"], self.root, self.events.append)
        self.agent.handle({"method": "session/new", "id": 1})
        self.sid = self.events.pop()["result"]["sessionId"]

    def test_stdio(self):
        request = {"jsonrpc": "2.0", "method": "initialize", "id": 1}
        output = subprocess.check_output(
            ["bin/mlx-worker-acp", "--model", "local"], text=True,
            input=json.dumps(request) + "\n")
        self.assertEqual(json.loads(output)["result"]["protocolVersion"], 1)

    def test_read_boundary(self):
        (self.root / "link").symlink_to(self.file)
        (self.root / ".hidden").write_text("secret")
        self.assertEqual(json.loads(acp.document(self.root, "list_files", {})), ["hello.txt"])
        for name in ("link", ".hidden", "../hello.txt", str(self.file), "a/b", ""):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                acp.document(self.root, "read_file", {"name": name})
        self.file.write_bytes(b"x" * 262145)
        with self.assertRaises(ValueError):
            acp.document(self.root, "read_file", {"name": self.file.name})

    def test_reject_unavailable_tools(self):
        for root in (self.root, None):
            self.agent.root = root
            name = "shell" if root else "list_files"
            self.agent.run_tool(self.sid, {"id": "a", "function": {"name": name}})
            self.assertEqual(self.events[-1]["params"]["update"]["status"], "failed")

    @patch("mlx_worker.client.completion")
    def test_read_and_follow_up(self, complete):
        call = {"id": "x", "type": "function", "function": {
            "name": "read_file", "arguments": '{"name":"hello.txt"}'}}
        messages = [{"role": "assistant", "tool_calls": [call]},
                    {"role": "assistant", "content": "hello"},
                    {"role": "assistant", "content": "again"}]
        complete.side_effect = [{"choices": [{"message": m}]} for m in messages]
        for prompt in ("read", "repeat"):
            self.assertEqual(self.agent.turn(self.sid, prompt, threading.Event()), "end_turn")
        body = complete.call_args.args[0]
        self.assertEqual(body["model"], "local")
        self.assertEqual(body["messages"][3]["content"], "hello world")
        updates = [e["params"]["update"]["sessionUpdate"] for e in self.events]
        self.assertEqual(updates, ["tool_call", "tool_call_update",
                                   "agent_message_chunk", "agent_message_chunk"])

    @patch("mlx_worker.client.completion")
    def test_cancel(self, complete):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(self.agent.turn(self.sid, "stop", cancel), "cancelled")
        complete.assert_not_called()

    def test_cannot_select_unconfigured_model(self):
        self.agent.handle({"id": 2, "method": "session/set_model",
                           "params": {"sessionId": self.sid, "modelId": "other"}})
        self.assertIn("error", self.events[-1])

    def test_stdio_model_menu(self):
        requests = [
            {"jsonrpc": "2.0", "method": "initialize", "id": 1},
            {"jsonrpc": "2.0", "method": "session/new", "id": 2},
        ]
        output = subprocess.check_output(
            ["bin/mlx-worker-acp", "--model", "/models/first", "--model", "org/second"],
            text=True, input="".join(json.dumps(r) + "\n" for r in requests))
        models = json.loads(output.splitlines()[-1])["result"]["models"]
        self.assertEqual(models["currentModelId"], "/models/first")
        self.assertEqual(models["availableModels"], [
            {"modelId": "/models/first", "name": "first"},
            {"modelId": "org/second", "name": "second"},
        ])

    @patch("mlx_worker.client.completion")
    def test_model_selection_is_per_session(self, complete):
        complete.return_value = {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
        agent = acp.Agent(["first", "second"], self.root, self.events.append)

        def new_session():
            agent.handle({"id": 1, "method": "session/new"})
            return self.events.pop()["result"]["sessionId"]

        a, b = new_session(), new_session()
        agent.handle({"id": 2, "method": "session/set_model",
                      "params": {"sessionId": a, "modelId": "second"}})
        self.assertEqual(self.events.pop()["result"], {})
        for sid in (a, b, a):
            agent.turn(sid, "test", threading.Event())
        self.assertEqual([call.args[0]["model"] for call in complete.call_args_list],
                         ["second", "first", "second"])

    @patch("mlx_worker.client.completion")
    def test_cancel_during_inference(self, complete):
        started = threading.Event()
        release = threading.Event()

        def wait_for_cancel(body):
            started.set()
            release.wait(3)
            return {"choices": [{"message": {"role": "assistant", "content": "late"}}]}

        complete.side_effect = wait_for_cancel
        params = {"sessionId": self.sid, "prompt": [acp.text("hello")]}
        self.agent.handle({"id": 5, "method": "session/prompt", "params": params})
        self.assertTrue(started.wait(2))
        self.agent.handle({"id": 6, "method": "session/set_model",
                           "params": {"sessionId": self.sid, "modelId": "local"}})
        self.assertIn("error", self.events.pop())
        self.agent.handle({"method": "session/cancel", "params": {"sessionId": self.sid}})
        release.set()
        self.assertEqual(self.events, [{"id": 5, "result": {"stopReason": "cancelled"}}])
        self.assertNotIn(self.sid, self.agent.pending)
