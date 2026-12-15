import json
import unittest
from unittest.mock import patch

from langchain_core.messages import HumanMessage, SystemMessage

from jobs_auto_apply.claude_chat import ClaudeChat


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode()


class ClaudeChatTest(unittest.TestCase):
    def test_sends_system_and_user_to_configured_endpoint(self):
        env = {"ANTHROPIC_BASE_URL": "https://proxy.example", "ANTHROPIC_AUTH_TOKEN": "t"}
        with patch.dict("os.environ", env), patch("urllib.request.urlopen", return_value=_Response()) as send:
            reply = ClaudeChat("claude-opus-5-5", max_tokens=64).invoke(
                [SystemMessage(content="rules"), HumanMessage(content="question")]
            )
        request = send.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(reply.content, "ok")
        self.assertEqual(request.full_url, "https://proxy.example/v1/messages")
        self.assertEqual(request.get_header("Authorization"), "Bearer t")
        self.assertEqual(body["system"], "rules")
        self.assertEqual(body["messages"], [{"role": "user", "content": "question"}])

    def test_identity_numbers_are_not_sent(self):
        env = {"ANTHROPIC_AUTH_TOKEN": "t"}
        with patch.dict("os.environ", env), patch("urllib.request.urlopen", return_value=_Response()) as send:
            ClaudeChat("m", max_tokens=8).invoke([HumanMessage(content="PAN ABCDE1234F UAN 100000000000")])
        body = json.loads(send.call_args.args[0].data)
        self.assertEqual(body["messages"][0]["content"], "PAN [redacted] UAN [redacted]")


if __name__ == "__main__":
    unittest.main()
