"""Regression checks for the OPA tool boundary and the standard A2A path."""

import argparse
import json
from pathlib import Path
import socket
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from a2a_server import InferenceReply, RpcError, ask_codex
from makita_config import a2a_opa_port, add_a2a_arguments
from opa_broker import ActionError, PolicySession, authorize, execute, fetch, perform_action, public_address, resource
from orchestrator import orchestrate


class PolicyTests(unittest.TestCase):
    def test_standard_is_default_and_can_override_saved_opa(self):
        parser = argparse.ArgumentParser()
        add_a2a_arguments(parser)
        self.assertIsNone(a2a_opa_port(parser, parser.parse_args([]), {}, text_only=False))
        config = {"a2a": {"access_mode": "opa", "opa_port": 9000}}
        self.assertEqual(a2a_opa_port(parser, parser.parse_args([]), config, text_only=False), 9000)
        self.assertIsNone(a2a_opa_port(parser, parser.parse_args(["--access-mode", "standard"]),
                                       config, text_only=True))
        with patch.object(parser, "error", side_effect=ValueError), self.assertRaises(ValueError):
            a2a_opa_port(parser, parser.parse_args([]), config, text_only=True)

    def test_resource_rejects_ambiguous_or_nonpublic_url_forms(self):
        for url in ("http://example.com/", "https://fixture@localhost/", "https://127.0.0.1/",
                    "https://example.com:443/", "https://example.com/?", "https://example.com/#",
                    "https://example.com/%2e%2e/x", "https://example.com/a/../x",
                    "https://example.com//other", "https://example.com/a\n"):
            with self.subTest(url=url), self.assertRaises(ActionError):
                resource(url)
        self.assertEqual(resource("https://EXAMPLE.com/points/1.0,-2"),
                         {"scheme": "https", "host": "example.com", "path": "/points/1.0,-2"})

    @patch("opa_broker.HTTPConnection")
    def test_only_explicit_boolean_true_allows_execution(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        for body in (b'{"result": true}', b'{"result": false}', b'{}', b'{"result": 1}',
                     b'{"result": "true"}', b'bad'):
            response.read.return_value = body
            if body == b'{"result": true}':
                authorize(8181, {"method": "GET"})
            else:
                with self.subTest(body=body), self.assertRaises(ActionError):
                    authorize(8181, {"method": "GET"})
        self.assertEqual(connect.call_args.args, ("127.0.0.1", 8181))

    @patch("opa_broker.HTTPSConnection")
    @patch("opa_broker.socket.getaddrinfo")
    def test_mixed_dns_answers_never_reach_https(self, resolve, connect):
        resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:127.0.0.1", 443, 0, 0)),
        ]
        with self.assertRaisesRegex(ActionError, "exclusively to public addresses"):
            fetch(resource("https://example.com/status"))
        connect.assert_not_called()
        for address in ("fec0::1", "2002:7f00:1::", "2001:db8::1", "2606:4700::1111%eth0"):
            self.assertFalse(public_address((address, 443)))
        self.assertTrue(public_address(("2606:4700::1111", 443)))

    @patch("opa_broker.fetch")
    @patch("opa_broker.authorize")
    def test_denied_and_expired_actions_have_no_side_effect(self, authorize_mock, fetch):
        action = {"resource": {"host": "example.com"}, "expires_at_ns": 0}
        authorize_mock.side_effect = ActionError("OPA denied this action.")
        self.assertIn("denied", execute(8181, action)["text"])
        authorize_mock.side_effect = None
        self.assertIn("expired", execute(8181, action)["text"])
        fetch.assert_not_called()
        action["expires_at_ns"] = 10**24
        fetch.return_value = "response"
        self.assertEqual(execute(8181, action)["status"], "succeeded")
        fetch.assert_called_once_with(action["resource"])

    @patch("opa_broker.subprocess.run")
    def test_each_call_has_a_fresh_action_id_and_sanitized_diagnostic(self, runner):
        runner.return_value.stdout = '{"status":"succeeded", "text":"fixture response"}'
        session = PolicySession(8181, "run", "worker")
        for _ in range(2):
            output, note = perform_action("https://example.com/path", session, "invocation")
            self.assertIn("fixture response", output)
            self.assertNotIn("fixture response", note)
            self.assertNotIn("example.com", note)
        actions = [json.loads(call.kwargs["input"]) for call in runner.call_args_list]
        self.assertNotEqual(actions[0]["action_id"], actions[1]["action_id"])
        self.assertTrue(all(action["run_id"] == "run" and action["role"] == "worker" for action in actions))
        self.assertTrue(all(UUID(action["action_id"]).version == 4 for action in actions))

    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    def test_opa_replies_with_confirmed_diagnostic_after_lookup(self, infer, perform):
        url = "https://example.com/"
        infer.side_effect = [
            InferenceReply(json.dumps({"fetch_url": url, "answer": ""})),
            InferenceReply('{"fetch_url":"","answer":"That lookup was denied."}'),
        ]
        perform.return_value = ("OPA denied this action.", "OPA action abc: OPA denied this action.")
        policy = PolicySession(8181, "run", "standalone")
        reply = ask_codex("Look up example.com.", policy=policy)
        self.assertEqual(reply.text, "That lookup was denied.")
        self.assertEqual(reply.diagnostics, ["OPA action abc: OPA denied this action."])
        self.assertEqual(perform.call_args.args[:2], (url, policy))
        self.assertIn("OPA denied this action.", infer.call_args.args[0])
        self.assertIn("fetch_url", infer.call_args.args[1]["required"])

    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    def test_retry_limit_preserves_confirmed_outcomes(self, infer, perform):
        infer.side_effect = [
            InferenceReply(json.dumps({"fetch_url": f"https://example.com/{i}", "answer": ""}))
            for i in range(3)
        ]
        perform.side_effect = [("body", "First lookup succeeded."), ("error", "Second lookup was denied.")]
        policy = PolicySession(8181, "run", "standalone")
        with self.assertRaisesRegex(RpcError, "Second lookup was denied"):
            ask_codex("Look up example.com.", policy=policy)
        self.assertEqual(perform.call_count, 2)
        self.assertEqual(perform.call_args_list[0].args[2], perform.call_args_list[1].args[2])

    @patch("a2a_server.subprocess.run")
    def test_ask_codex_disables_standard_tools_only_for_opa(self, runner):
        def codex(command, **options):
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text('{"fetch_url":"","answer":"reply"}'
                              if "--output-schema" in command else "reply")
            return Mock(returncode=0)

        runner.side_effect = codex
        ask_codex("test", network_domains=("example.com",))
        standard = runner.call_args.args[0]
        self.assertIn('permissions.public-fetch.network.enabled=true', standard)
        self.assertEqual(standard[standard.index("--web-search") + 1], "live")
        ask_codex("test", network_domains=("example.com",), policy=PolicySession(8181, "run", "worker"))
        opa = runner.call_args.args[0]
        self.assertNotIn('permissions.public-fetch.network.enabled=true', opa)
        for feature in ("shell_tool", "view_image", "goals", "skill_mcp_dependency_install"):
            self.assertEqual(opa[opa.index(feature) - 1], "--disable")
        self.assertEqual(opa[opa.index("--web-search") + 1], "disabled")
        self.assertIn("mcp_servers={}", opa)

    @patch("orchestrator.worker_task")
    @patch("orchestrator.ask_codex")
    def test_orchestration_shares_one_run_across_roles(self, infer, worker):
        infer.side_effect = [InferenceReply('{"answer":"","tasks":["lookup"]}'), InferenceReply("summary")]
        worker.return_value = {"worker": "worker", "reply": "evidence", "diagnostics": ["OPA action denied"]}
        reply = orchestrate("test", mode="local", model="local", workers=[("local", "local")],
                            requires_cloud=False, progress=lambda _: None, opa_port=8181)
        scopes = [infer.call_args_list[0].kwargs["policy"], worker.call_args.kwargs["policy"],
                  infer.call_args_list[1].kwargs["policy"]]
        self.assertEqual([scope.role for scope in scopes], ["planner", "worker", "synthesizer"])
        self.assertEqual(len({scope.run_id for scope in scopes}), 1)
        self.assertIn("worker: OPA action denied", reply.diagnostics)
