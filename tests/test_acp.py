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
        self.agent = acp.Agent("local", self.root, self.events.append)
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

    def test_cannot_switch_model(self):
        self.agent.handle({"id": 2, "method": "session/set_model",
                           "params": {"sessionId": self.sid, "modelId": "other"}})
        self.assertIn("error", self.events[-1])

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
        self.agent.handle({"method": "session/cancel", "params": {"sessionId": self.sid}})
        release.set()
        self.assertEqual(self.events, [{"id": 5, "result": {"stopReason": "cancelled"}}])
        self.assertNotIn(self.sid, self.agent.pending)
