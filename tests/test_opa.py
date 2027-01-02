# Contains regression tests for OPA authorization, brokered lookups, and agentMakita's inference and request flows.
"""Regression checks for the OPA tool boundary and the agentMakita entry points."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import quote_plus, urljoin
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric import ec

from worker_identity import SECOND, LookupLimits, WorkerIdentity, issue_token, public_pem
from a2a_server import (
    CHAT, PUBLIC_PLANNING, InferenceReply, PlannerChat, RpcError, _ask_codex, ask_codex, dispatch, main as listener_main,
    memory_key_path, prepare_memory, topic_changed, valid_chat_name, write_private,
)
from makita_config import (
    LIMIT_FIELDS, add_opa_argument, child_limits, configure_limits, load_config, local_model, opa_port,
    shared_defaults, validate,
)
from opa_broker import (
    QUERY_DENIED, SEARCH_DENIED, SEARCH_LIMITED, ActionError, PolicyDenied, PolicySession, authorize, destination_countries,
    execute, fetch, perform_action, policy_query, public_address, resolve_public, resource, search_results, stock_symbols,
    with_policy_notice,
)
from orchestrator import PLAN_SCHEMA, main as orchestrator_main, orchestrate, orchestrator_card, request_timeout, worker_task
from run_agent import main as one_off_main
from send_a2a import main as send_main

FAKE_CODEX_KEY = "-".join(("test", "codex"))
FAKE_OPENAI_KEY = "-".join(("test", "openai"))

FAKE_BRAVE_KEY = "-".join(("test", "brave"))
SEARCH_URL = ("https://api.search.brave.com/res/v1/web/search?q=python+documentation"
              "&result_filter=web&text_decorations=false&count=10")
EMPTY_SEARCH_MESSAGE = "Brave Search returned no web results. Country filtering had no results to evaluate."
SYMBOL_URL = "https://query1.finance.yahoo.com/v1/finance/search?q=Anthropic&quotesCount=10&newsCount=0&listsCount=0"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search?name=S%C3%A3o%20Paulo%2C%20Brazil&count=10&language=en"
CURRENT_URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=-23.5475&longitude=-46.63611"
    "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&timezone=auto"
)
NYC_SOURCES = {
    "nyc_emergency_alerts_and_public_safety": urljoin(
        "https://a858-nycnotify.nyc.gov/Home/", "RecentMessages?lang=en",
    ),
    "nyc_subway_service_status": "https://api.subwaynow.app/api/routes",
    "us_active_weather_alerts": "https://api.weather.gov/alerts/active?point=40.7143,-74.0060",
    "air_quality_current_estimates": (
        "https://air-quality-api.open-meteo.com/v1/air-quality?latitude=40.71427&longitude=-74.00597"
        "&current=us_aqi,pm2_5,pm10&timezone=auto"
    ),
}


def assignment(task, *caps):
    return {"task": task, "requires_lookup": bool(caps), "capabilities": list(caps)}


def plan(*tasks, answer=""):
    return InferenceReply(json.dumps({"answer": answer, "tasks": list(tasks)}))


def search_body(*rows):
    return json.dumps({"type": "search", "web": {"results": list(rows)}})


def citation(url, title="Title", description="Snippet"):
    return {"url": url, "title": title, "description": description}


class RuntimeLimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("makita_config._runtime_limits", {}))

    def test_validation_and_nested_deadlines(self):
        for section, keys in LIMIT_FIELDS.items():
            for key in keys:
                with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                    validate({section: {key: True}})
        for section, key, value in (
            ("inference", "one_off_timeout_seconds", 0),
            ("research", "max_geocoding_results", 11),
            ("research", "lookup_timeout_seconds", 4),
            ("infrastructure", "lm_studio_port", 65536),
            ("infrastructure", "location_process_timeout_seconds", 30),
            ("infrastructure", "service_poll_interval_seconds", 31),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                configure_limits({section: {key: value}})

    def test_configured_deadlines_and_child_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.toml"
            path.write_text(
                "[inference]\nplanner_timeout_seconds = 27\nsynthesizer_timeout_seconds = 18\n"
                "[orchestrator]\nworker_startup_timeout_seconds = 7\nworker_stop_timeout_seconds = 2\n"
                "[a2a]\nrequest_timeout_buffer_seconds = 0\nmax_request_kib = 24\n"
                "[research]\nopa_timeout_seconds = 1\n[infrastructure]\nlm_studio_port = 2345\n"
            )
            configure_limits(load_config(argparse.ArgumentParser(), argparse.Namespace(config=path)))
        self.assertEqual(request_timeout(200), 254)
        self.assertEqual(request_timeout(10), 180)
        child = child_limits()
        self.assertEqual(child["a2a"]["max_request_kib"], 24)
        self.assertEqual(child["research"]["opa_timeout_seconds"], 1)
        self.assertEqual(child["infrastructure"], {"lm_studio_port": 2345})
        self.assertNotIn("inference", child)
        self.assertTrue(all(type(v) is int for section in child.values() for v in section.values()))

    def test_memory_thresholds(self):
        configure_limits({"memory": {"topic_min_keyword_length": 2, "topic_min_keywords": 3,
                                     "topic_max_shared_keywords": 1, "max_chat_name_length": 4}})
        self.assertTrue(topic_changed("ai tools today", "ny weather today"))
        self.assertFalse(topic_changed("ai tools today", "weather today"))
        self.assertTrue(valid_chat_name("chat"))
        self.assertFalse(valid_chat_name("chats"))
        self.assertFalse(valid_chat_name("../a"))

    @patch("a2a_server.source_guidance")
    @patch("a2a_server._ask_codex", return_value=InferenceReply('{"answer":"done"}'))
    def test_standalone_without_lookups(self, infer, guidance):
        configure_limits({"research": {"standalone_max_lookup_attempts": 0},
                          "inference": {"standalone_timeout_seconds": 43}})
        ask_codex("Test", policy=PolicySession(8181, "run", "standalone"))
        guidance.assert_not_called()
        self.assertNotIn("fetch_url", infer.call_args.args[1]["properties"])
        self.assertAlmostEqual(infer.call_args.kwargs["timeout"], 43, delta=1)

    @patch("opa_broker.policy_query", return_value=[])
    def test_search_limits(self, policy):
        configure_limits({"research": {"max_search_results": 1, "max_search_title_chars": 2,
                                       "max_search_snippet_chars": 3}})
        row = citation("https://example.org/page")
        self.assertEqual(json.loads(search_results(search_body(row, row), 8181))["search_results"],
                         [{"title": "Ti", "snippet": "Sni", "url": row["url"]}])

    @unittest.skipUnless(shutil.which("opa"), "requires OPA")
    def test_policy_authorizes_advertised_counts(self):
        counts = {"max_search_results": 3, "max_stock_candidates": 4, "max_geocoding_results": 5}
        for original, field, count in ((SEARCH_URL, "count", 3), (SYMBOL_URL, "quotesCount", 4),
                                       (GEOCODE_URL, "count", 5)):
            replacement = f"{field}={count}"
            for url in (original, original.replace(f"{field}=10", replacement)):
                with self.subTest(url=url):
                    payload = {"role": "standalone", "method": "GET", "tool": "fetch_public_url_with_query",
                               "resource": resource(url), "expires_at_ns": time.time_ns() + 60 * SECOND,
                               "result_counts": counts}
                    result = subprocess.run(
                        ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw",
                         "[data.makita.allow, data.makita.sources] with data.makita_allow_any_domain as false"],
                        input=json.dumps(payload), text=True, capture_output=True, check=True,
                        cwd=Path(__file__).resolve().parents[1],
                    )
                    allowed, catalog = json.loads(result.stdout)
                    self.assertEqual(allowed, url != original)
                    self.assertIn(replacement, json.dumps(catalog))

    @patch("orchestrator.source_catalog", return_value={"nyc_subway_service_status": [{}]})
    @patch("orchestrator._ask_codex")
    @patch("orchestrator.worker_task")
    def test_plan_revision_count(self, worker, hosted, catalog):
        hosted.return_value = plan({"task": "Check news", "requires_lookup": True, "capabilities": []},
                                   answer="partial")
        for revisions in (0, 2):
            with self.subTest(revisions=revisions):
                configure_limits({"orchestrator": {"max_plan_revisions": revisions}})
                hosted.reset_mock()
                orchestrate("Check news", model="local", workers=["local"] * 5, cloud_model="hosted",
                            public_planning=True, cloud_api_key=FAKE_CODEX_KEY, progress=Mock())
                self.assertEqual(hosted.call_count, revisions + 1)
                worker.assert_not_called()


class ConversationTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("pathlib.Path.home", return_value=Path(home)))
        self.enterContext(patch("orchestrator.source_catalog", return_value={}))
        self.worker = self.enterContext(patch("orchestrator.worker_task", return_value={
            "worker": "first", "reply": "evidence", "diagnostics": ["worker-only note"],
        }))
        self.runner = self.enterContext(patch("a2a_server.subprocess.run", side_effect=self.codex))
        self.key = memory_key_path()
        self.key.parent.mkdir(parents=True, mode=0o700)
        write_private(self.key, os.urandom(32))
        self.identifier = "a" * 32
        self.outputs = []

    def codex(self, command, **options):
        home = Path(options["env"]["CODEX_HOME"])
        if "--ephemeral" not in command:
            thread = "01234567-89ab-cdef-0123-456789abcdef"
            session = home / "sessions/2027/01/01" / f"rollout-2027-01-01T00-00-00-{thread}.jsonl"
            if "resume" in command:
                self.assertEqual(command[-3:], ["resume", thread, "-"])
                self.assertEqual(session.read_text(), "saved turn")
                self.assertNotIn("--no-read-memories", command)
                self.assertIn("memories.use_memories=false", command)
                self.assertIn("shell_tool", command)
                self.assertEqual(command[command.index("-C") + 1], options["cwd"])
            else:
                self.assertFalse(session.exists())
                session.parent.mkdir(parents=True)
            session.write_text("saved turn")
            event = {"type": "thread.started", "thread_id": thread}
            options["stdout"].write((json.dumps(event) + "\n").encode())
        Path(command[command.index("--output-last-message") + 1]).write_text(self.outputs.pop(0))
        return Mock(returncode=0)

    def turn(self, prompt, *outputs, new=False, cloud=False, encryption=True, **options):
        self.outputs = list(outputs)
        return orchestrate(prompt, model="local", workers=["test"], progress=lambda _: None,
                           chat=(8766, self.identifier, new), public_planning=cloud, encryption=encryption,
                           cloud_model="hosted", cloud_api_key=FAKE_CODEX_KEY if cloud else None, **options)

    def test_memory_settings(self):
        defaults = shared_defaults()["memory"]
        for field in ("inactivity_timeout_seconds", "max_age_seconds", "max_exchanges"):
            self.assertEqual(defaults[field], 0)
            for value in (-1, 0.5, True, "0"):
                with self.assertRaisesRegex(ValueError, field):
                    validate({"memory": {field: value}})
        self.assertIs(defaults["detect_topic_changes"], False)
        self.assertIs(defaults["named_conversations"], True)
        for field in ("detect_topic_changes", "named_conversations"):
            with self.assertRaisesRegex(ValueError, field):
                validate({"memory": {field: 1}})

    def test_automatic_limits_across_calls(self):
        for field, limit, boundary in (("inactivity_timeout_seconds", 10, 115),
                                       ("max_age_seconds", 10, 110), ("max_exchanges", 2, 106)):
            settings = {field: limit}
            with self.subTest(field=field), patch("a2a_server.time_ns") as clock:
                clock.return_value = 100 * 10**9
                self.turn("first", plan(answer="one").text, new=True, memory_settings=settings)
                clock.return_value = 105 * 10**9
                self.turn("second", plan(answer="two").text, memory_settings=settings)
                self.assertIn("resume", self.runner.call_args.args[0])
                path = PlannerChat(8766, False, self.identifier, False).path
                before = path.read_bytes()
                clock.return_value = boundary * 10**9
                with self.assertRaisesRegex(RpcError, "valid delegation plan"):
                    self.turn("third", "bad plan", memory_settings=settings)
                self.assertEqual(path.read_bytes(), before)
                self.turn("retry", plan(answer="three").text, memory_settings=settings)
                self.assertNotIn("resume", self.runner.call_args.args[0])
                self.assertNotIn("second", self.runner.call_args.kwargs["input"])
                state = PlannerChat(8766, False, self.identifier, False).previous
                self.assertEqual(state["exchanges"], 1)
                self.assertEqual(state["created_ns"], clock.return_value)

    def test_legacy_chat_uses_file_time_and_one_exchange(self):
        self.turn("first", plan(answer="one").text, encryption=False)
        chat = PlannerChat(8766, False, self.identifier, False, encryption=False)
        legacy = {k: chat.previous[k] for k in ("thread", "file", "rollout", "prompt", "answer")}
        chat.path.write_text(json.dumps(legacy))
        os.utime(chat.path, (100, 100))
        with patch("a2a_server.time_ns", return_value=110 * 10**9):
            chat = PlannerChat(8766, False, self.identifier, False, encryption=False)
            self.assertEqual(chat.previous["exchanges"], 1)
            self.assertTrue(chat.reset_reason("new", {"max_age_seconds": 10}))
            self.assertIsNone(chat.reset_reason("new", {"inactivity_timeout_seconds": 11}))
            self.turn("second", plan(answer="two").text, encryption=False)
        self.assertIn("resume", self.runner.call_args.args[0])
        self.assertEqual(json.loads(chat.path.read_text())["exchanges"], 2)

    def test_new_chat_can_replace_an_incompatible_session(self):
        self.turn("first", plan(answer="one").text, encryption=False)
        chat = PlannerChat(8766, False, self.identifier, False, encryption=False)
        chat.path.write_text(json.dumps(dict(chat.previous, file="old-layout")))
        with self.assertRaisesRegex(RpcError, "Cannot read"):
            self.turn("blocked", encryption=False)
        self.turn("fresh", plan(answer="new").text, new=True, encryption=False)
        self.assertNotIn("resume", self.runner.call_args.args[0])

    def test_topic_detection_opt_in_and_followups(self):
        self.turn("Compare mountain bikes", plan(answer="one").text)
        self.turn("Draft picnic invitations", plan(answer="two").text)
        self.assertIn("resume", self.runner.call_args.args[0])
        for prompt, resume in (("Make that more formal", True), ("PICNIC menu ideas", True),
                               ("Explain lunar eclipses", False), ("Why?", True)):
            self.turn(prompt, plan(answer="ok").text, memory_settings={"detect_topic_changes": True})
            self.assertEqual("resume" in self.runner.call_args.args[0], resume)

    def test_named_archive_is_independent_and_resume_is_transactional(self):
        archive = ("archive", "draft")
        resume = ("resume", "draft")
        with self.assertRaisesRegex(RpcError, "no active"):
            self.turn("archive", named_chat=archive)
        self.turn("original", plan(answer="saved reply").text)
        active = PlannerChat(8766, False, self.identifier, False)
        data = active.path.read_bytes()
        self.turn("archive", named_chat=archive)
        self.assertEqual(active.path.read_bytes(), data)
        saved = PlannerChat(8766, False, self.identifier, False, archive="draft")
        snapshot = saved.path.read_bytes()
        with self.assertRaisesRegex(RpcError, "archive"):
            PlannerChat(8766, False, saved.path.stem, True)
        self.assertNotIn(b"saved reply", snapshot)
        self.assertNotEqual(data, snapshot)
        self.assertEqual(self.runner.call_count, 1)
        self.turn("unrelated", plan(answer="other reply").text, new=True)
        data = active.path.read_bytes()
        with self.assertRaisesRegex(RpcError, "already exists"):
            self.turn("archive", named_chat=archive)
        with self.assertRaisesRegex(RpcError, "No such"):
            self.turn("follow-up", named_chat=resume, cloud=True)
        with self.assertRaisesRegex(RpcError, "disabled"):
            self.turn("follow-up", named_chat=resume, memory_settings={"named_conversations": False})
        with self.assertRaisesRegex(RpcError, "valid delegation plan"):
            self.turn("follow-up", "bad plan", named_chat=resume)
        self.assertEqual(active.path.read_bytes(), data)
        self.turn("follow-up", plan(answer="continued").text, named_chat=resume,
                  memory_settings={"max_exchanges": 1})
        self.assertIn("resume", self.runner.call_args.args[0])
        self.assertIn("saved reply", self.runner.call_args.kwargs["input"])
        self.assertNotIn("other reply", self.runner.call_args.kwargs["input"])
        self.assertEqual(snapshot, saved.path.read_bytes())
        self.assertEqual(PlannerChat(8766, False, self.identifier, False).previous["exchanges"], 1)
        self.turn("again", plan(answer="ok").text)
        self.assertIn("continued", self.runner.call_args.kwargs["input"])

    @patch("a2a_client.HTTPConnection")
    def test_cli_archive_and_resume_via_a2a(self, connection):
        http = connection.return_value
        card = Mock(status=200)
        card.read.return_value = json.dumps(orchestrator_card(8766)).encode()
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "application/json"

        def answer(prompt, **options):
            return orchestrate(prompt, model="local", workers=["test"], progress=lambda _: None, **options)

        def read_reply():
            request = json.loads(http.request.call_args.args[2])
            result = dispatch(request["method"], request["params"], answer, chat_port=8766)
            return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()

        response.read.side_effect = read_reply
        self.outputs = [plan(answer=text).text for text in ("initial reply", "other answer", "continued")]
        config = Path.home() / "fixture.toml"
        config.write_text("")
        args = ["send_a2a.py", "--config", str(config), "--local", "--no-progress"]
        for flags in (["initial"], ["--archive-chat", "draft"], ["--new-chat", "new"],
                      ["--resume-chat", "draft", "continue"]):
            http.getresponse.side_effect = [card, response]
            with patch("sys.argv", args + flags), redirect_stdout(StringIO()):
                self.assertEqual(send_main(), 0)
        self.assertEqual(self.runner.call_count, 3)
        self.assertIn("initial reply", self.runner.call_args.kwargs["input"])
        self.assertNotIn("other answer", self.runner.call_args.kwargs["input"])
        for flags in (["--archive-chat", "../unsafe"], ["--archive-chat", "draft", "prompt"],
                      ["--resume-chat", "draft", "--new-chat", "new"]):
            with patch("sys.argv", args + flags), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                send_main()
        older = orchestrator_card(8766)
        del older["capabilities"]["extensions"][0]["params"]
        card.read.return_value = json.dumps(older).encode()
        http.getresponse.side_effect = [card]
        with patch("sys.argv", args + ["--archive-chat", "saved"]), redirect_stderr(StringIO()):
            self.assertEqual(send_main(), 1)
        self.assertEqual(http.request.call_args.args[0], "GET")
        config.write_text("[memory]\nnamed_conversations = false\n")
        with patch("sys.argv", args + ["--resume-chat", "draft", "next"]), redirect_stderr(StringIO()):
            self.assertEqual(send_main(), 1)

    def test_encrypted_snapshots_are_randomized_and_bound_to_the_route_and_id(self):
        self.assertTrue(shared_defaults()["memory"]["encryption"])
        with self.assertRaisesRegex(ValueError, "memory.encryption"):
            validate({"memory": {"encryption": "false"}})
        for turn in range(2):
            self.turn("sensitive request", plan(answer="hidden reply").text)
            chat = PlannerChat(8766, False, self.identifier, False)
            self.assertEqual(chat.path.suffix, ".enc")
            self.assertFalse(chat.path.with_suffix(".json").exists())
            data = chat.path.read_bytes()
            for marker in (b"saved turn", b"sensitive request", b"hidden reply"):
                self.assertNotIn(marker, data)
            if turn:
                self.assertNotEqual(data, first)
            first = data
        for route in ((8767, False, self.identifier), (8766, True, self.identifier), (8766, False, "b" * 32)):
            write_private(PlannerChat(*route, False).path, data)
            with self.assertRaisesRegex(RpcError, "Cannot read"):
                PlannerChat(*route, True)

    def test_missing_or_changed_key_never_replaces_saved_history(self):
        self.turn("first", plan(answer="reply").text)
        chat = PlannerChat(8766, False, self.identifier, False)
        data = chat.path.read_bytes()
        self.key.unlink()
        with patch("a2a_server.confirm_memory") as confirm, self.assertRaisesRegex(SystemExit, "Restore"):
            prepare_memory(shared_defaults())
        confirm.assert_not_called()
        with self.assertRaisesRegex(RpcError, "Cannot load"):
            self.turn("second")
        self.assertFalse(self.key.exists())
        write_private(self.key, os.urandom(32))
        with self.assertRaisesRegex(RpcError, "Cannot read"):
            self.turn("reset", new=True)
        chat.pending = chat.previous
        with self.assertRaisesRegex(RpcError, "Could not save"):
            chat.commit("changed", "answer")
        self.assertEqual(chat.path.read_bytes(), data)
        self.assertEqual(self.runner.call_count, 1)

    def test_key_setup_requires_terminal_and_private_regular_file(self):
        self.key.unlink()
        with patch("a2a_server.sys.stdin.isatty", return_value=False), self.assertRaisesRegex(SystemExit, "terminal"):
            prepare_memory(shared_defaults())
        self.assertFalse(self.key.exists())
        write_private(self.key, b"invalid")
        with self.assertRaises(ValueError):
            prepare_memory(shared_defaults())
        self.key.chmod(0o644)
        with self.assertRaises(PermissionError):
            prepare_memory(shared_defaults())
        target = self.key.rename(self.key.with_suffix(".other"))
        target.chmod(0o600)
        self.key.symlink_to(target)
        with self.assertRaises(OSError):
            prepare_memory(shared_defaults())

    def test_migration_verifies_before_removal_and_can_retry(self):
        self.key.unlink()
        self.turn("legacy request", plan(answer="legacy reply").text, encryption=False)
        plain = PlannerChat(8766, False, self.identifier, False, encryption=False).path
        self.assertFalse(self.key.exists())
        original = plain.read_bytes()
        write_private(self.key, os.urandom(32))
        with self.assertRaisesRegex(RpcError, "Plaintext"):
            self.turn("second")
        with patch("a2a_server.confirm_memory", side_effect=SystemExit), self.assertRaises(SystemExit):
            prepare_memory(shared_defaults())
        self.assertFalse(plain.with_suffix(".enc").exists())
        with patch("a2a_server.confirm_memory"), patch("a2a_server.unseal", return_value=b"bad"), \
                self.assertRaisesRegex(SystemExit, "preserved"):
            prepare_memory(shared_defaults())
        self.assertEqual(plain.read_bytes(), original)
        with patch("a2a_server.confirm_memory"):
            prepare_memory(shared_defaults())
        self.assertFalse(plain.exists())
        self.assertEqual(PlannerChat(8766, False, self.identifier, False).previous, json.loads(original))
        self.turn("second", plan(answer="done").text)
        self.assertIn("resume", self.runner.call_args.args[0])

    def test_opt_out_never_decrypts_existing_history_into_plaintext(self):
        self.turn("original", plan(answer="private reply").text)
        self.turn("other", plan(answer="other reply").text, encryption=False)
        self.assertNotIn("resume", self.runner.call_args.args[0])
        with patch("a2a_server.confirm_memory") as confirm:
            prepare_memory(shared_defaults())
        self.assertEqual(confirm.call_count, 2)
        chat = PlannerChat(8766, False, self.identifier, False)
        self.assertEqual(chat.previous["answer"], "private reply")
        archive, = (p for p in chat.path.parent.glob("*.enc") if p != chat.path)
        self.assertEqual(PlannerChat(8766, False, archive.stem, False).previous["answer"], "other reply")
        self.assertFalse(chat.path.with_suffix(".json").exists())

    def test_resume_uses_final_answer_and_separates_routes(self):
        delegated = plan(assignment("draft")).text
        self.turn("first request", delegated, json.dumps({"answer": "first final"}))
        chat = PlannerChat(8766, False, self.identifier, False)
        self.assertEqual(chat.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(PlannerChat(8767, False, self.identifier, False).previous)
        self.assertFalse(PlannerChat(8766, False, "b" * 32, False).previous)
        self.turn("public", plan(answer="public result").text, cloud=True)
        self.assertNotIn("resume", self.runner.call_args.args[0])
        self.assertNotIn("first final", self.runner.call_args.kwargs["input"])
        self.worker.return_value = {"worker": "second", "reply": "new evidence"}
        self.turn("shorten", delegated, json.dumps({"answer": "short"}))
        planner, synthesis = self.runner.call_args_list[-2:]
        self.assertIn("resume", planner.args[0])
        self.assertIn("--ephemeral", synthesis.args[0])
        for call in (planner, synthesis):
            self.assertIn("first final", call.kwargs["input"])
            self.assertNotIn("worker-only note", call.kwargs["input"])
            self.assertNotIn("public result", call.kwargs["input"])
        self.assertEqual(PlannerChat(8766, False, self.identifier, False).previous["answer"], "short")

    def test_failed_turn_preserves_snapshot_and_reset_can_replace_it(self):
        self.turn("original", plan(answer="original result").text)
        path = PlannerChat(8766, False, self.identifier, False).path
        before = path.read_bytes()
        for new in (True, False):
            with self.assertRaisesRegex(RpcError, "valid delegation plan"):
                self.turn("failed", "bad plan", new=new)
            self.assertEqual(path.read_bytes(), before)
        self.turn("fresh", plan(answer="replacement").text, new=True)
        self.assertNotIn("resume", self.runner.call_args.args[0])
        self.assertNotIn("original result", self.runner.call_args.kwargs["input"])
        self.assertEqual(PlannerChat(8766, False, self.identifier, False).previous["answer"], "replacement")

    def test_reject_invalid_metadata_and_unsafe_session_path(self):
        params = {"message": {"messageId": "1", "role": "ROLE_USER", "parts": [{"text": "test"}]}}
        for port, item in ((None, {"id": self.identifier}), (8766, {"id": "../chat"}),
                           (8766, {"id": self.identifier, "new": "false"}),
                           (8766, {"id": self.identifier, "archive": "../bad"}),
                           (8766, {"id": self.identifier, "resume": None}),
                           (8766, {"id": self.identifier, "archive": "a", "resume": "b"}),
                           (8766, {"id": self.identifier, "resume": "a", "new": True})):
            with self.assertRaisesRegex(RpcError, "chat metadata"):
                dispatch("SendMessage", dict(params, metadata={CHAT: item}), self.fail, chat_port=port)
        self.turn("first", plan(answer="reply").text)
        path = PlannerChat(8766, False, self.identifier, False).path
        with self.assertRaises(ValueError):
            PlannerChat.parse(json.dumps(dict(PlannerChat(8766, False, self.identifier, False).previous,
                                              file="../other")).encode())
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(RpcError, "Cannot read"):
            self.turn("second")
        self.assertEqual(self.runner.call_count, 1)

    def test_local_research_uses_only_the_current_request(self):
        self.turn("private context", plan(answer="private result").text)
        with patch("orchestrator.source_catalog", return_value={"place_geocoding": []}), \
                patch("a2a_server.select_capabilities", return_value=[]):
            self.turn("locate Rome", plan(assignment("private context", "place_geocoding")).text,
                      plan(assignment("Rome", "place_geocoding")).text, json.dumps({"answer": "done"}))
        planner, lookup, synthesis = self.runner.call_args_list[-3:]
        self.assertIn("private context", planner.kwargs["input"])
        self.assertNotIn("private context", lookup.kwargs["input"])
        self.assertIn("--ephemeral", lookup.args[0])
        self.assertEqual(self.worker.call_args.args[1], "Rome")
        self.assertIn("private result", synthesis.kwargs["input"])


class PolicyTests(unittest.TestCase):
    def worker_fixture(self, task="test", run_id="run", caps=None):
        key = ec.generate_private_key(ec.SECP256R1())
        if caps is None:
            caps = ["place_geocoding", "weather_current_conditions", "weather_point_metadata", "quote"]
        token = issue_token(key, run_id, task, caps, time.time_ns() + 120 * SECOND,
                            limits=LookupLimits(2, len(caps)))
        return WorkerIdentity.verify(token, public_pem(key), run_id), public_pem(key)

    def worker_policy(self, command, caps=None):
        identity, public_key = self.worker_fixture(caps=caps)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = Path(directory.name) / "verification.json"
        data.write_text(json.dumps({"makita_worker_public_key": public_key}))
        command.extend(["--data", str(data)])
        return {"run_id": identity.run_id, "invocation_id": identity.invocation_id,
                "worker_token": identity.token, "action_id": "lookup"}


    # Check OPA port defaults and overrides, including compatibility with legacy settings.
    def test_opa_is_always_configured(self):
        parser = argparse.ArgumentParser()
        add_opa_argument(parser)
        self.assertEqual(opa_port(parser, parser.parse_args([]), {}), 8181)
        config = {"a2a": {"access_mode": "standard", "web_search": "live",
                          "shell_network_domains": ["example.com"], "opa_port": 9000}}
        validate(config)
        self.assertEqual(opa_port(parser, parser.parse_args([]), config), 9000)
        self.assertEqual(opa_port(parser, parser.parse_args(["--opa-port", "9001"]), config), 9001)

    # Verify that an unavailable policy service blocks the fetch.
    @patch("opa_broker.fetch")
    @patch("opa_broker.HTTPConnection")
    def test_unavailable_opa_blocks_lookup(self, connect, fetch_mock):
        connect.return_value.request.side_effect = ConnectionRefusedError
        action = {"resource": resource("https://example.com/"), "expires_at_ns": 10**24}
        self.assertIn("OPA decision unavailable", execute(8181, action)["text"])
        fetch_mock.assert_not_called()

    # Verify that the standalone listener still creates an OPA session with legacy access settings.
    @patch("a2a_server.ask_codex", return_value=InferenceReply("reply"))
    @patch("a2a_server.serve")
    @patch("a2a_server.load_config", return_value={
        "a2a": {"access_mode": "standard", "opa_port": 9000, "max_https_response_kib": 256},
    })
    def test_standalone_loads_policy_even_with_old_access_setting(self, load, serve, infer):
        with patch("sys.argv", ["a2a_server.py"]):
            listener_main()
        serve.call_args.args[1]("test")
        policy = infer.call_args.kwargs["policy"]
        self.assertEqual((policy.port, policy.role), (9000, "standalone"))
        self.assertEqual(policy.max_https_response_kib, 256)

    # Verify that the one-off CLI passes the requested OPA port to its standalone session.
    @patch("run_agent.read_windows_location")
    @patch("run_agent.ask_codex", return_value=InferenceReply("reply"))
    @patch("run_agent.load_config", return_value={"a2a": {"max_https_response_kib": 512}})
    def test_one_off_skips_location_for_other_prompts_or_when_disabled(self, load, infer, location):
        for flags, prompt in (
            ([], "Summarize this task"),
            (["--use-current-location"], 'Translate "where am I?" into French'),
            (["--use-current-location"], "Tell me current weather in Seattle"),
            (["--no-use-current-location"], "Where am I?"),
        ):
            argv = ["run_agent.py", "--opa-port", "9001", *flags, prompt]
            with self.subTest(argv=argv), patch("sys.argv", argv), redirect_stdout(StringIO()):
                self.assertEqual(one_off_main(), 0)
                policy = infer.call_args.kwargs["policy"]
                self.assertEqual((policy.port, policy.role), (9001, "standalone"))
                self.assertEqual(policy.max_https_response_kib, 512)
                self.assertEqual(infer.call_args.args[0], prompt)
        location.assert_not_called()

    @patch("a2a_server.source_guidance")
    @patch("a2a_server.subprocess.run")
    @patch("run_agent.load_config", return_value={})
    @patch("run_agent.read_windows_location", return_value=(1.25, -2.5))
    def test_one_off_device_location_stays_in_local_inference(self, location, load, infer, guidance):
        def codex(command, **options):
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text("reply")
            return Mock(returncode=0)

        infer.side_effect = codex
        for args in (["tell my current location"], ["--use-current-location", "Where am I?"]):
            with self.subTest(args=args), patch("sys.argv", ["run_agent.py", *args]), redirect_stdout(StringIO()):
                self.assertEqual(one_off_main(), 0)
                prompt = infer.call_args.kwargs["input"]
                self.assertIn("latitude 1.25, longitude -2.5", prompt)
                self.assertIn("report the latitude and longitude directly", prompt)
        self.assertEqual(location.call_count, 2)
        guidance.assert_not_called()

    # Check that malformed and ambiguous URLs are rejected and valid hostnames are normalized.
    def test_resource_rejects_ambiguous_or_nonpublic_url_forms(self):
        for url in ("http://example.com/", "https://fixture@localhost/", "https://127.0.0.1/",
                    "https://example.com:443/", "https://example.com/?", "https://example.com/#",
                    "https://example.com/%2e%2e/x", "https://example.com/a/../x",
                    "https://example.com//other", "https://example.com/a\n",
                    "https://example.com/?name=two words", "https://example.com/?name=%ZZ",
                    "https://example.com/?name=place#other", "https://example.com/?name=place\t"):
            with self.subTest(url=url), self.assertRaises(ActionError):
                resource(url)
        self.assertEqual(resource("https://EXAMPLE.com/points/1.0,-2"),
                         {"scheme": "https", "host": "example.com", "path": "/points/1.0,-2"})

    @patch("opa_broker.HTTPConnection")
    def test_opa_decision_limit_remains_64_kib(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = BytesIO(b'{"result":true}'.ljust(65537)).read
        with self.assertRaisesRegex(ActionError, "OPA decision exceeded 64 KiB"):
            policy_query(8181, "allow", {})
        response.read.assert_called_once_with(65537)

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    @patch("opa_broker.policy_query", return_value=[])
    @patch("opa_broker.HTTPSConnection")
    def test_https_response_limit_before_parsing(self, connect, query):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        for url, content_type, payload in (
            ("https://example.com/", "text/plain", b"text"),
            (SEARCH_URL, "application/json", search_body(citation("https://example.com/")).encode()),
        ):
            response.headers.get_content_type.return_value = content_type
            for limit, options in ((1024, {}), (2, {"max_https_response_kib": 2})):
                with self.subTest(url=url, limit=limit):
                    body = payload.ljust(limit * 1024)
                    response.read.side_effect = BytesIO(body).read
                    result = fetch(resource(url), [], opa_port=8181, **options)
                    if url == SEARCH_URL:
                        self.assertEqual(json.loads(result)["search_results"][0]["url"], "https://example.com/")
                    else:
                        self.assertEqual(result, body.decode())
                    response.read.side_effect = BytesIO(body + b" ").read
                    with self.assertRaisesRegex(ActionError, f"Public HTTPS response exceeded {limit} KiB"):
                        fetch(resource(url), [], opa_port=8181, **options)
                    response.read.assert_called_with(len(body) + 1)

    # Check that the HTTPS request preserves the query string reviewed by OPA.
    @patch("opa_broker.HTTPSConnection")
    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    def test_fetch_preserves_the_authorized_query(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = b"{}"
        target = resource(GEOCODE_URL)
        self.assertEqual(target["query"], GEOCODE_URL.split("?", 1)[1])
        self.assertEqual(fetch(target, [], opa_port=8181), "{}")
        self.assertEqual(connect.return_value.request.call_args.args,
                         ("GET", f"/v1/search?{target['query']}"))
        self.assertNotIn("X-Subscription-Token", connect.return_value.request.call_args.kwargs["headers"])

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    @patch("opa_broker.policy_query", return_value=["IR"])
    @patch("opa_broker.HTTPSConnection")
    def test_search_returns_citations_without_following_links(self, connect, query):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = search_body(
            citation("https://docs.python.org/", "Python & docs", "Read the  manual."),
            citation("https://news.example.IR/"), citation("javascript:ignore()"),
            citation("https://@example.org/"), None, {"title": "Missing URL"},
            citation("https://www.python.org/", "Python", "Home page"),
        ).encode()
        results = json.loads(fetch(resource(SEARCH_URL), [], opa_port=9000))
        self.assertEqual(results["opa_excluded"], 1)
        query.assert_called_once_with(9000, "search_blocked_countries", {})
        self.assertEqual(results["search_results"], [
            {"title": "Python & docs", "url": "https://docs.python.org/", "snippet": "Read the manual."},
            {"title": "Python", "url": "https://www.python.org/", "snippet": "Home page"},
        ])
        connect.assert_called_once()
        connect.return_value.request.assert_called_once()
        request = connect.return_value.request.call_args
        self.assertEqual(request.args, ("GET", SEARCH_URL.removeprefix("https://api.search.brave.com")))
        self.assertEqual(request.kwargs["headers"]["X-Subscription-Token"], FAKE_BRAVE_KEY)
        self.assertEqual(request.kwargs["headers"]["Accept"], "application/json")
        self.assertNotIn(FAKE_BRAVE_KEY, str(results))

    @patch("opa_broker.HTTPSConnection")
    @patch.dict(os.environ, {}, clear=True)
    def test_search_requires_private_key_before_sending_request(self, connect):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key"
            with patch("opa_broker.BRAVE_KEY_PATH", path):
                with self.assertRaisesRegex(ActionError, "requires BRAVE_API_KEY"):
                    fetch(resource(SEARCH_URL), [], opa_port=9000)
                path.write_text(FAKE_BRAVE_KEY + "\n")
                path.chmod(0o644)
                with self.assertRaisesRegex(ActionError, "owner-only"):
                    fetch(resource(SEARCH_URL), [], opa_port=9000)
                path.chmod(0o600)
                with patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY + "\nheader"}):
                    with self.assertRaisesRegex(ActionError, "single-line"):
                        fetch(resource(SEARCH_URL), [], opa_port=9000)
                connect.return_value.request.assert_not_called()
                connect.return_value.getresponse.return_value.status = 401
                with self.assertRaisesRegex(ActionError, "rejected API access"):
                    fetch(resource(SEARCH_URL), [], opa_port=9000)
                headers = connect.return_value.request.call_args.kwargs["headers"]
                self.assertEqual(headers["X-Subscription-Token"], FAKE_BRAVE_KEY)

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    @patch("opa_broker.policy_query", return_value=[])
    @patch("opa_broker.HTTPSConnection")
    def test_search_provider_errors_are_specific_and_redacted(self, connect, query):
        response = connect.return_value.getresponse.return_value
        response.read.return_value = FAKE_BRAVE_KEY.encode()
        for status in (202, 302, 401, 403, 422, 429, 500):
            response.status = status
            with self.subTest(status=status), self.assertRaisesRegex(ActionError, f"HTTP {status}") as error:
                fetch(resource(SEARCH_URL), [], opa_port=9000)
            self.assertNotIn(FAKE_BRAVE_KEY, str(error.exception))
        response.read.assert_not_called()
        response.status = 200
        response.headers.get_content_type.return_value = "text/html"
        with self.assertRaisesRegex(ActionError, "non-JSON"):
            fetch(resource(SEARCH_URL), [], opa_port=9000)
        response.headers.get_content_type.return_value = "application/json"
        for body, reason in (
            ("<html>", "invalid JSON"), ("{}", "invalid JSON"), ('{"web": {"results": null}}', "invalid JSON"),
            ('{"type": "search", "query": {}}', "no web results"), (search_body(), "no web results"),
            (search_body({}), "without usable citations"), ("x" * (1024 * 1024 + 1), "exceeded"),
            (search_body(citation("https://example.org", FAKE_BRAVE_KEY)), "sensitive content"),
        ):
            response.read.return_value = body.encode()
            with self.subTest(reason=reason), self.assertRaisesRegex(ActionError, reason) as error:
                fetch(resource(SEARCH_URL), [], opa_port=9000)
            self.assertNotIn(FAKE_BRAVE_KEY, str(error.exception))

    @patch("opa_broker.policy_query")
    @patch("opa_broker.resolve_public")
    @patch("opa_broker.fetch")
    def test_search_query_country_check_precedes_dns_and_fetch(self, fetch_mock, resolve, query):
        for terms, code in (
            ("temu.cn", "CN"), ('site:"shop.TEMU.CN" details', "CN"), ("site:cn", "CN"),
            ("site:.cn", "CN"), ("example。中国", "CN"), ("example.xn--fiqs8s", "CN"),
            ("news.example.ir", "IR"), ("example.kp", "KP"), ("site:example.ru", "RU"),
            ("example.tr.", "TR"), ("sources example.ua", "UA"), ("example.ca", "CA"),
        ):
            with self.subTest(terms=terms):
                query.side_effect = [True, [code]]
                target = resource(SEARCH_URL.replace("python+documentation", quote_plus(terms)))
                result = execute(9000, {"role": "worker", "resource": target, "expires_at_ns": 10**24})
                self.assertEqual(result["status"], "denied")
                self.assertIn(QUERY_DENIED, result["text"])
                self.assertIn("country=" + code, result["text"])
                query.assert_called_with(9000, "search_blocked_countries", {})
        for invalid in (None, ["cn"], ActionError("offline")):
            query.side_effect = [True, invalid]
            result = execute(9000, {"resource": resource(SEARCH_URL), "expires_at_ns": 10**24})
            self.assertEqual(result["status"], "blocked or failed")
            self.assertIn("Search request withheld", result["text"])
            self.assertIn("Search request withheld", with_policy_notice("Answer", ["OPA action id: " + result["text"]]))
        resolve.assert_not_called()
        fetch_mock.assert_not_called()

    @patch("opa_broker.policy_query")
    @patch("opa_broker.resolve_public", return_value=[])
    @patch("opa_broker.destination_countries", return_value=["US"])
    @patch("opa_broker.fetch", return_value="fixture")
    def test_search_query_uses_only_live_country_domains(self, fetch_mock, countries, resolve, query):
        for terms, blocked in (("temu.com China cn", ["CN"]), ("example.cn.org example.cnn", ["CN"]),
                               ("temu.cn", ["IR"]), ("temu.cn", [])):
            with self.subTest(terms=terms, blocked=blocked):
                query.side_effect = [True, blocked, True, ["general_web_search"]]
                target = resource(SEARCH_URL.replace("python+documentation", quote_plus(terms)))
                result = execute(8181, {"role": "standalone", "resource": target, "expires_at_ns": 10**24})
                self.assertEqual(result["status"], "succeeded")
                fetch_mock.assert_called_with(target, [], opa_port=8181, max_https_response_kib=None)

    @patch("opa_broker.policy_query")
    @patch("opa_broker.socket.getaddrinfo")
    def test_search_filters_whole_results_before_limit_without_dns(self, resolve, query):
        query.return_value = ["CN", "IR", "KP", "RU", "TR", "UA"]
        rows = [
            citation(f"https://news.example.{suffix}/")
            for suffix in ("cn", "IR", "kp", "ru", "tr", "ua", "xn--mgba3a4f16a", "xn--p1ai",
                           "xn--fiqs8s", "xn--j1amh")
        ]
        body = search_body(
            *rows, citation("https://example.org/a", "See example.ir"),
            citation("https://example.org/b", description="Link to https://example.gov.ir/ here"),
            citation("https://example.org/?next=https%3A%2F%2Fexample.ir", "Redirect"),
            citation("https://news.ir.example.org/", "Iran coverage", "Allowed article"),
        )
        results = json.loads(search_results(body, 8181))
        self.assertEqual(results["opa_excluded"], 13)
        self.assertEqual(results["search_results"], [
            {"title": "Iran coverage", "url": "https://news.ir.example.org/", "snippet": "Allowed article"}
        ])
        resolve.assert_not_called()

    @patch("opa_broker.policy_query")
    def test_search_uses_live_country_policy_and_fails_closed(self, query):
        row = citation("https://example.ca/")
        body = search_body(row)
        for countries in (None, True, "CA", [None], ["ca"], ["CAN"]):
            query.return_value = countries
            with self.subTest(countries=countries), self.assertRaisesRegex(ActionError, "country policy unavailable"):
                search_results(body, 8181)
        query.return_value = ["CA"]
        with self.assertRaisesRegex(PolicyDenied, "OPA country policy blocked all usable results.*blocked=1, returned=0"):
            search_results(body, 8181)
        query.return_value = []
        self.assertEqual(len(json.loads(search_results(search_body(*[row] * 11), 8181))["search_results"]), 10)
        query.side_effect = ActionError("OPA decision endpoint returned HTTP 401.")
        with self.assertRaisesRegex(ActionError, "Reload OPA"):
            search_results(body, 8181)

    @patch("opa_broker.policy_query")
    @patch("opa_broker.HTTPSConnection")
    @patch("opa_broker.resolve_public", return_value=[])
    @patch("opa_broker.destination_countries", return_value=["US"])
    @patch("a2a_server._ask_codex")
    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    def test_search_outcomes_reach_worker_and_redacted_diagnostics(self, infer, countries, resolve, connect, query):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        blocked = citation("https://example.ir/", "Hidden title", "Hidden snippet")
        allowed = citation("https://example.org/", "Allowed title", None)
        action = {"role": "standalone", "resource": resource(SEARCH_URL), "expires_at_ns": 10**24}
        for rows, decisions, status, detail, notice in (
            ([blocked], [["IR"]], "denied", "blocked=1, returned=0", "no usable content because OPA"),
            ([blocked, allowed], [["IR"], ["general_web_search"]], "succeeded", "blocked=1, returned=1",
             "OPA country policy blocked some results in one search"),
            ([], [], "blocked or failed", EMPTY_SEARCH_MESSAGE, ""),
            ([allowed], [None], "blocked or failed", "Search results withheld", "OPA country policy unavailable"),
        ):
            with self.subTest(detail=detail):
                response.read.return_value = search_body(*rows).encode()
                query.reset_mock()
                query.side_effect = [True, ["IR"], True, *decisions]
                result = execute(8181, action)
                self.assertEqual(result["status"], status)
                infer.side_effect = [
                    InferenceReply(json.dumps({"answer": "", "fetch_url": SEARCH_URL})),
                    InferenceReply('{"answer":"Evidence limited.","fetch_url":""}'),
                ]
                with patch("opa_broker.subprocess.run", return_value=Mock(stdout=json.dumps(result))):
                    reply = ask_codex("Search.", policy=PolicySession(8181, "run", "standalone"), catalog={})
                prompt = infer.call_args.args[0]
                note, = reply.diagnostics
                self.assertIn(detail, note)
                self.assertNotIn("python+documentation", note)
                self.assertNotIn(FAKE_BRAVE_KEY, prompt + note + str(query.call_args_list))
                self.assertNotIn("Hidden", prompt + note)
                self.assertNotIn("example.ir", prompt + note)
                self.assertEqual("Allowed title" in prompt, status == "succeeded")
                if "blocked=" in detail:
                    self.assertIn("OPA country policy blocked", prompt)
                    self.assertIn("host=api.search.brave.com, capability=general_web_search", note)
                if notice:
                    self.assertIn(notice, reply.text)
                else:
                    self.assertIn(EMPTY_SEARCH_MESSAGE, prompt)
                    self.assertEqual([call.args[1] for call in query.call_args_list],
                                     ["allow", "search_blocked_countries", "allow_destinations"])
                    self.assertEqual(reply.text, "Evidence limited.")

    def test_policy_summary_distinguishes_full_partial_and_empty_searches(self):
        notes = [
            f"OPA action abc: {SEARCH_DENIED}",
            f"OPA action def: {EMPTY_SEARCH_MESSAGE}",
            f"OPA action ghi: {SEARCH_LIMITED}",
            f"OPA action jkl: {SEARCH_LIMITED}",
        ]
        answer = with_policy_notice("Evidence limited.", notes)
        self.assertIn("One search returned no usable content because OPA", answer)
        self.assertIn("blocked some results in 2 other searches", answer)
        self.assertEqual(with_policy_notice(answer, notes), answer)

    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_search_country_endpoint_exposes_only_the_configured_list(self):
        command = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw"]
        for method, expected in (("POST", True), ("GET", False)):
            request = {"method": method, "path": ["v1", "data", "makita", "search_blocked_countries"]}
            query = ('[data.system.authz.allow, data.makita.search_blocked_countries] '
                     'with data.makita_blocked_destination_countries as ["CA"]')
            result = subprocess.run([*command, query], input=json.dumps(request), text=True,
                                    capture_output=True, check=True, cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(json.loads(result.stdout), [expected, ["CA"]])

    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_search_switch_controls_discovery_and_both_authorization_stages(self):
        base = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw"]
        command = base.copy()
        context = self.worker_policy(command, ["general_web_search"])

        def evaluate(role, url=SEARCH_URL, *, disabled=False, allow_any=True, country="US"):
            prefix = "worker_" if role == "worker" else ""
            query = (f"[data.makita.{prefix}allow, data.makita.{prefix}allow_destinations, "
                     "object.keys(data.makita.sources), data.makita.denial.reason]")
            if disabled:
                query += (" with data.makita_sources.brave_search.enabled as false"
                          " with data.makita_allow_any_domain as false")
            elif not allow_any:
                query += " with data.makita_allow_any_domain as false"
            action = {
                "resource": resource(url),
                "tool": "fetch_public_url_with_query" if "?" in url else "fetch_public_url", "role": role,
                "method": "GET", "destination_countries": [country], "expires_at_ns": time.time_ns() + 60 * SECOND,
            }
            if role == "worker":
                action.update(context)
            result = subprocess.run([*command, query], input=json.dumps(action),
                                    cwd=Path(__file__).resolve().parents[1], check=True, text=True, capture_output=True)
            return json.loads(result.stdout)

        for role in ("worker", "standalone"):
            allowed, destinations, catalog, _ = evaluate(role)
            self.assertTrue(allowed and destinations)
            self.assertIn("general_web_search", catalog)
            allowed, destinations, remaining, reason = evaluate(role, disabled=True)
            self.assertFalse(allowed or destinations)
            self.assertEqual(reason, "disabled")
            self.assertEqual(set(remaining), set(catalog) - {"general_web_search"})
        self.assertEqual(evaluate("standalone", GEOCODE_URL, disabled=True)[:2], [True, True])
        self.assertEqual(evaluate("worker", country="RU")[:2], [True, False])
        self.assertEqual(evaluate("synthesizer")[-1], "role")
        self.assertEqual(evaluate("synthesizer")[:2], [False, False])
        for url in (SEARCH_URL + "&more=1", SEARCH_URL.replace("count=10", "count=20"),
                    *(SEARCH_URL.replace("python+documentation", q) for q in ("", "x" * 201, "test%26more%3D1")),
                    GEOCODE_URL):
            with self.subTest(url=url):
                self.assertEqual(evaluate("worker", url, allow_any=False)[:2], [False, False])
        self.assertEqual(evaluate("worker", "https://docs.python.org/3/library/urllib.parse.html")[:2], [True, True])
        self.assertEqual(evaluate("worker", "https://docs.python.org/?q=python")[:2], [True, True])
        blocked_query = ('[data.makita.worker_allow, data.makita.worker_allow_destinations, '
                         'data.makita.denial.reason] with data.makita_blocked_domains as ["example.com"]')
        blocked_action = {
            "resource": resource("https://shop.example.com/page"), "tool": "fetch_public_url",
            "role": "worker", "method": "GET", "destination_countries": ["US"],
            "expires_at_ns": time.time_ns() + 60 * SECOND, **context,
        }
        blocked = subprocess.run([*base, blocked_query], input=json.dumps(blocked_action),
                                 cwd=Path(__file__).resolve().parents[1], check=True, text=True, capture_output=True)
        self.assertEqual(json.loads(blocked.stdout), [False, False, "blocked_domain"])
        malformed_blocklist = ('[data.makita.worker_allow, data.makita.worker_allow_destinations, '
                               'data.makita.denial.reason] with data.makita_blocked_domains as "example.com"')
        unlisted_action = {**blocked_action, "resource": resource("https://docs.python.org/page")}
        malformed = subprocess.run([*base, malformed_blocklist], input=json.dumps(unlisted_action),
                                   cwd=Path(__file__).resolve().parents[1], check=True, text=True, capture_output=True)
        self.assertEqual(json.loads(malformed.stdout), [False, False, "domain_blocklist"])
        disabled_any = ('[data.makita.worker_allow, data.makita.worker_allow_destinations] '
                        'with data.makita_allow_any_domain as false')
        disabled_action = {**blocked_action, "resource": resource("https://docs.python.org/3/")}
        disabled = subprocess.run([*base, disabled_any], input=json.dumps(disabled_action),
                                  cwd=Path(__file__).resolve().parents[1], check=True, text=True, capture_output=True)
        self.assertEqual(json.loads(disabled.stdout), [False, False])
        command = base.copy()
        context = self.worker_policy(command, ["place_geocoding"])
        self.assertEqual(evaluate("worker")[:2], [False, False])

    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_stock_quotes_accept_one_ticker_per_request_without_web_search(self):
        templates = [
            "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=1d",
            "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
            "?symbols={ticker}&requestMethod=itv&exthrs=1&output=json",
        ]
        base = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw"]
        command = base.copy()
        context = self.worker_policy(command, ["stock_quote"])

        def check(target, expected, role="worker"):
            prefix = "worker_" if role == "worker" else ""
            query = (f"[data.makita.{prefix}allow, data.makita.{prefix}allow_destinations, data.makita.sources] "
                     "with data.makita_sources.brave_search.enabled as false "
                     "with data.makita_allow_any_domain as false")
            action = {
                "resource": resource(target), "role": role, "method": "GET",
                "tool": "fetch_public_url_with_query", "destination_countries": ["US"],
                "expires_at_ns": time.time_ns() + 60 * SECOND,
            }
            if role == "worker":
                action.update(context)
            result = subprocess.run([*command, query], input=json.dumps(action),
                                    cwd=Path(__file__).resolve().parents[1], check=True, text=True, capture_output=True)
            allowed, destinations, catalog = json.loads(result.stdout)
            self.assertEqual([allowed, destinations], [expected, expected], target)
            self.assertNotIn("general_web_search", catalog)
            self.assertEqual([entry["url_template"] for entry in catalog["stock_quote"]], templates)

        for template in templates:
            for ticker in ("AMZN", "GOOGL", "AAPL", "META", "BRK-B", "BRK.B", "7203.T"):
                check(template.format(ticker=ticker), True)
            check(template.format(ticker="MSFT"), True, role="standalone")
            for ticker in ("AAPL,META", "AAPL..B", "AAPL-", "aapl", "A" * 11):
                check(template.format(ticker=ticker), False)
            check(template.format(ticker="AAPL") + "&extra=1", False)
        check(templates[0].format(ticker="AAPL/META"), False)
        check(templates[1].format(ticker="AAPL%2CMETA"), False)
        check(SEARCH_URL, False)
        check(SYMBOL_URL, False)

        command = base.copy()
        context = self.worker_policy(command, ["stock_symbol_lookup"])
        check(SYMBOL_URL, True)
        check(SYMBOL_URL.replace("Anthropic", "Amazon+Inc"), True, role="standalone")
        for invalid in (SYMBOL_URL + "&other=1", SYMBOL_URL.replace("newsCount=0", "newsCount=1"),
                        SYMBOL_URL.replace("Anthropic", "A" * 81), SEARCH_URL, templates[0].format(ticker="ANT")):
            check(invalid, False)

        command = base.copy()
        context = self.worker_policy(command, ["stock_symbol_lookup", "stock_quote"])
        check(SYMBOL_URL, True)
        check(templates[0].format(ticker="ANT"), True)
        check(SEARCH_URL, False)

        command = base.copy()
        context = self.worker_policy(command, ["place_geocoding"])
        for template in templates:
            check(template.format(ticker="AAPL"), False)

    def test_symbol_results_are_bounded_equity_candidates(self):
        equity = {"quoteType": "EQUITY", "symbol": "ANT", "longname": "Anthropic, PBC", "exchange": "NMS"}
        data = {"quotes": [equity, dict(equity, quoteType="FUTURE"), dict(equity, symbol="BAD?"),
                           dict(equity, longname="Daily Leveraged ETF"), dict(equity, exchange=None),
                           dict(equity, symbol="ANT.T", exchange="JPX")], "news": ["irrelevant"]}
        self.assertEqual(stock_symbols(json.dumps(data)), [
            {"symbol": "ANT", "name": "Anthropic, PBC", "exchange": "NMS"},
            {"symbol": "ANT.T", "name": "Anthropic, PBC", "exchange": "JPX"},
        ])
        for invalid in ("{}", "bad response", '{"quotes":{}}'):
            with self.assertRaises(ActionError):
                stock_symbols(invalid)

    @patch("opa_broker.subprocess.run")
    @patch("a2a_server._ask_codex")
    def test_worker_requires_symbol_evidence_before_quote(self, infer, runner):
        def response(url="", answer=""):
            return InferenceReply(json.dumps({"fetch_url": url, "answer": answer}))

        def success(data):
            return Mock(stdout=json.dumps({"status": "succeeded", "text": json.dumps(data)}))

        catalog = {"stock_symbol_lookup": [{}], "stock_quote": [{}]}
        match = {"symbol": "ANT", "name": "Anthropic, PBC", "exchange": "NMS"}
        for ticker, matches, count in (("ANT", [match], 2), ("META", [match], 1), ("ANT", [], 1)):
            with self.subTest(ticker=ticker, matches=matches):
                runner.reset_mock()
                identity, _ = self.worker_fixture(caps=list(catalog))
                self.assertTrue(identity.claim_task("test"))
                session = PolicySession(8181, "run", "worker", identity)
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=1d"
                infer.side_effect = [response(SYMBOL_URL), response(url), response(answer="worker summary")]
                runner.side_effect = [success({"equities": matches}), success({"price": 1})]
                reply = ask_codex("test", policy=session, catalog=catalog)
                self.assertEqual(runner.call_count, count)
                self.assertIn(SYMBOL_URL, reply.text)
                self.assertIn("Anthropic, PBC" if matches else "Listing unverified", reply.text)
                if not matches:
                    self.assertNotIn("worker summary", reply.text)
                if count == 1:
                    self.assertIn("returned equity symbol", reply.diagnostics[-1])
                    self.assertNotIn("worker summary", reply.text)
                else:
                    self.assertIn(url, reply.text)
                    self.assertIn("worker summary", reply.text)

    @patch("opa_broker.subprocess.run")
    @patch("a2a_server._ask_codex")
    def test_ambiguous_listing_leaves_quote_unverified(self, infer, runner):
        catalog = {"stock_symbol_lookup": [{}], "stock_quote": [{}]}
        identity, _ = self.worker_fixture(caps=list(catalog))
        self.assertTrue(identity.claim_task("test"))
        matches = [{"symbol": symbol, "name": "Alphabet", "exchange": "NMS"} for symbol in ("GOOG", "GOOGL")]
        runner.return_value.stdout = json.dumps({"status": "succeeded", "text": json.dumps({"equities": matches})})
        infer.side_effect = [
            InferenceReply(json.dumps({"fetch_url": SYMBOL_URL.replace("Anthropic", "Alphabet"), "answer": ""})),
            InferenceReply(json.dumps({"fetch_url": "", "answer": "Pick a class."})),
        ]
        reply = ask_codex("test", policy=PolicySession(8181, "run", "worker", identity), catalog=catalog)
        runner.assert_called_once()
        self.assertIn("No quote retrieved", reply.text)
        self.assertIn('"GOOG"', reply.text)
        self.assertIn('"GOOGL"', reply.text)

    # Check that only a JSON boolean true from OPA grants permission.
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

    @patch("opa_broker.resolve_public")
    @patch("opa_broker.policy_query")
    def test_explanation_cannot_authorize_or_echo_private_values(self, query, resolve):
        action = {"role": "standalone", "resource": resource("https://example.com/private?key=redacted")}
        for detail in (True, None, ActionError("private"), {"reason": "private", "capabilities": ["key=redacted"]}):
            query.side_effect = [False, detail]
            result = execute(8181, action)
            self.assertEqual(result["status"], "denied")
            self.assertIn("host=example.com, capability=unknown, reason=policy explanation unavailable", result["text"])
            self.assertNotIn("private", result["text"])
            self.assertNotIn("redacted", result["text"])
            query.assert_called_with(8181, "denial", action)
        resolve.assert_not_called()

    # Verify that mixed public and nonpublic DNS results are rejected before HTTPS.
    @patch("opa_broker.HTTPSConnection")
    @patch("opa_broker.socket.getaddrinfo")
    def test_mixed_dns_answers_never_reach_https(self, resolve, connect):
        resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:127.0.0.1", 443, 0, 0)),
        ]
        with self.assertRaisesRegex(ActionError, "exclusively to public addresses"):
            resolve_public("example.com")
        connect.assert_not_called()
        for address in ("fec0::1", "2002:7f00:1::", "2001:db8::1", "2606:4700::1111%eth0"):
            self.assertFalse(public_address((address, 443)))
        self.assertTrue(public_address(("2606:4700::1111", 443)))

    # Verify that denied, expired, and destination-blocked actions stop before fetching.
    @patch("opa_broker.fetch")
    @patch("opa_broker.destination_countries")
    @patch("opa_broker.resolve_public")
    @patch("opa_broker.authorize")
    def test_denied_and_expired_actions_have_no_side_effect(self, authorize_mock, resolve, countries, fetch):
        action = {"resource": {"host": "example.com"}, "expires_at_ns": 0}
        authorize_mock.side_effect = ActionError("OPA denied this action.")
        self.assertIn("denied", execute(8181, action)["text"])
        authorize_mock.side_effect = None
        self.assertIn("expired", execute(8181, action)["text"])
        resolve.assert_not_called()
        fetch.assert_not_called()
        action["expires_at_ns"] = 10**24
        countries.return_value = ["US"]
        authorize_mock.side_effect = [None, ActionError("OPA denied the resolved destinations.")]
        self.assertIn("denied the resolved destinations", execute(8181, action)["text"])
        fetch.assert_not_called()
        authorize_mock.side_effect = None
        fetch.return_value = "response"
        with patch("opa_broker.policy_query", side_effect=ActionError("explanation unavailable")):
            result = execute(8181, action, max_https_response_kib=128)
        self.assertEqual(result, {"status": "succeeded", "text": "response", "capabilities": None})
        authorize_mock.assert_called_with(
            8181, {**action, "destination_countries": ["US"]}, rule="allow_destinations",
        )
        fetch.assert_called_once_with(action["resource"], resolve.return_value, opa_port=8181, max_https_response_kib=128)

    # Check that the GeoIP lookup normalizes mapped IPv4 addresses and uses geolocated countries.
    def test_country_lookup_uses_geolocation_and_normalizes_mapped_addresses(self):
        reader = Mock(InvalidDatabaseError=ValueError)
        manager = reader.open_database.return_value = MagicMock()
        database = manager.__enter__.return_value
        database.get.side_effect = [
            {"country": {"iso_code": "RU"}, "registered_country": {"iso_code": "US"}},
            {"registered_country": {"iso_code": "US"}},
        ]
        addresses = [
            (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:1.1.1.1", 443, 0, 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2606:4700::1111", 443, 0, 0)),
        ]
        with patch.dict("sys.modules", {"maxminddb": reader}):
            self.assertEqual(destination_countries(addresses), ["RU", None])
            self.assertEqual([call.args[0] for call in database.get.call_args_list],
                             ["1.1.1.1", "2606:4700::1111"])
            reader.open_database.side_effect = FileNotFoundError
            with self.assertRaisesRegex(ActionError, "GeoIP database unavailable"):
                destination_countries(addresses)

    # Evaluate the Rego policy against permitted and rejected weather lookup requests.
    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_weather_policy_permits_only_configured_queries(self):
        command = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw",
                   "data.makita.allow_destinations"]
        context = self.worker_policy(command)
        query = "fetch_public_url_with_query"
        plain = "fetch_public_url"
        for url, tool, role, countries, expected in [
            (GEOCODE_URL, query, "worker", ["US"], True),
            (CURRENT_URL, query, "standalone", ["DE"], True),
            (GEOCODE_URL, query, "synthesizer", ["US"], False),
            (GEOCODE_URL, query, "worker", ["US", "RU"], False),
            (GEOCODE_URL + "&name=extra", query, "worker", ["US"], False),
            (GEOCODE_URL.replace("&count=", "%26extra%3Dvalue&count="), query, "worker", ["US"], False),
            (GEOCODE_URL, plain, "worker", ["US"], False),
            (GEOCODE_URL.split("?")[0], plain, "worker", ["US"], False),
            (CURRENT_URL + "&past_days=90", query, "worker", ["US"], False),
            ("https://api.weather.gov/points/40.7357,-74.1724?extra=1", query, "worker", ["US"], False),
        ]:
            with self.subTest(url=url, tool=tool, role=role, countries=countries):
                action = {
                    "resource": resource(url), "tool": tool, "role": role, "method": "GET",
                    "destination_countries": countries, "expires_at_ns": time.time_ns() + 60_000_000_000,
                }
                if role == "worker":
                    action.update(context)
                result = subprocess.run(command, input=json.dumps(action), cwd=Path(__file__).resolve().parents[1],
                                        check=True, text=True, capture_output=True)
                self.assertIs(json.loads(result.stdout), expected)

    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_nyc_sources_require_exact_url_and_signed_capability(self):
        for cap, url in NYC_SOURCES.items():
            command = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw",
                       "data.makita.worker_allow_destinations"]
            context = self.worker_policy(command, [cap])
            other = next(value for key, value in NYC_SOURCES.items() if key != cap)
            extra = url + ("&" if "?" in url else "?") + "extra=1"
            for target, expected in ((url, True), (other, False), (extra, False)):
                with self.subTest(cap=cap, target=target):
                    action = {
                        **context, "resource": resource(target), "role": "worker", "method": "GET",
                        "tool": "fetch_public_url_with_query" if "?" in target else "fetch_public_url",
                        "destination_countries": ["US"], "expires_at_ns": time.time_ns() + 10_000_000_000,
                    }
                    result = subprocess.run(command, input=json.dumps(action), cwd=Path(__file__).resolve().parents[1],
                                            check=True, text=True, capture_output=True)
                    self.assertIs(json.loads(result.stdout), expected)

    # Check that Rego rejects any blocked or unknown country and requires a nonempty list.
    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    def test_opa_country_policy_checks_every_destination(self):
        action = {
            "resource": resource("https://api.weather.gov/points/40.7357,-74.1724"),
            "role": "worker", "tool": "fetch_public_url", "method": "GET",
            "expires_at_ns": time.time_ns() + 60_000_000_000,
        }
        command = ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw",
                   "data.makita.allow_destinations"]
        action.update(self.worker_policy(command))
        for countries, expected in [
            (["US", "CA"], True), (["CN"], False), (["IR"], False), (["KP"], False),
            (["US", "RU"], False), (["US", "TR"], False), (["US", "UA"], False),
            (["US", None], False), ([], False), ("US", False),
        ]:
            with self.subTest(countries=countries):
                result = subprocess.run(command, input=json.dumps({**action, "destination_countries": countries}),
                                        cwd=Path(__file__).resolve().parents[1], check=True,
                                        text=True, capture_output=True)
                self.assertIs(json.loads(result.stdout), expected)

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    @patch("opa_broker.subprocess.run")
    def test_brave_key_is_scoped_to_search_broker(self, runner):
        runner.return_value.stdout = json.dumps({"status": "blocked or failed", "text": "fixture"})
        for url in (SEARCH_URL, GEOCODE_URL, SEARCH_URL.replace("api.search.brave.com", "example.org"),
                    SEARCH_URL.replace("/web/search", "/other")):
            with self.subTest(url=url):
                runner.reset_mock()
                perform_action(url, PolicySession(8181, "run", "standalone"), "invocation")
                runner.assert_called_once()
                options = runner.call_args.kwargs
                self.assertEqual("BRAVE_SEARCH_API_KEY" in options["env"], url == SEARCH_URL)
                self.assertNotIn(FAKE_BRAVE_KEY, options["input"])

    # Check that diagnostics identify the matching grant without exposing the path, query or response.
    @patch("opa_broker.subprocess.run")
    def test_each_call_has_a_fresh_action_id_and_sanitized_diagnostic(self, runner):
        runner.return_value.stdout = json.dumps({"status": "succeeded", "text": "fixture response",
                                                 "capabilities": ["stock_quote"]})
        identity, _ = self.worker_fixture(caps=["stock_quote", "stock_symbol_lookup"])
        self.assertTrue(identity.claim_task("test"))
        session = PolicySession(8181, "run", "worker", identity, max_https_response_kib=256)
        for _ in range(2):
            output, note = perform_action("https://example.com/path?q=private", session, identity.invocation_id)
            self.assertIn("fixture response", output)
            self.assertIn("https://example.com/path?q=private", output)
            self.assertNotIn("Worker grants", output)
            self.assertIn("public HTTPS GET succeeded. host=example.com, capability=stock_quote, reason=OPA allowed", note)
            self.assertIn("Worker grants=stock_quote+stock_symbol_lookup.", note)
            for sensitive in ("fixture response", "/path", "private", identity.token):
                self.assertNotIn(sensitive, note)
        actions = [json.loads(call.kwargs["input"]) for call in runner.call_args_list]
        self.assertEqual(runner.call_args.args[0][-2:], ["--max-https-response-kib", "256"])
        self.assertNotIn("max_https_response_kib", actions[0])
        self.assertNotEqual(actions[0]["action_id"], actions[1]["action_id"])
        self.assertTrue(all(action["run_id"] == "run" and action["role"] == "worker" for action in actions))
        self.assertTrue(all(UUID(action["action_id"]).version == 4 for action in actions))

    @patch("opa_broker.subprocess.run")
    def test_success_with_missing_or_malformed_approval_detail(self, runner):
        for names in (None, ["invalid\nprivate"], {"capabilities": "private"}):
            runner.return_value.stdout = json.dumps({"status": "succeeded", "text": "fixture", "capabilities": names})
            _, note = perform_action("https://example.com/", PolicySession(8181, "run", "standalone"), "invocation")
            self.assertIn("succeeded. host=example.com, capability=unknown", note)
            self.assertNotIn("private", note)
            self.assertNotIn("Worker grants", note)

    @patch("a2a_server.source_catalog")
    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    def test_text_only_roles_cannot_propose_or_execute_lookups(self, infer, perform, catalog):
        identity, _ = self.worker_fixture(caps=[])
        infer.return_value = InferenceReply('{"answer":"unverified","fetch_url":"https://example.com/"}')
        for policy in (PolicySession(1, "run", "worker", identity), PolicySession(1, "run", "synthesizer")):
            with self.subTest(role=policy.role):
                reply = ask_codex("Report evidence gaps.", policy=policy)
                self.assertEqual(reply.text, "unverified")
                prompt, schema = infer.call_args.args
                self.assertNotIn("fetch_url", schema["properties"])
                self.assertNotIn("fetch_url", prompt)
                self.assertIn("Lookups are unavailable", prompt)
        self.assertEqual(infer.call_count, 2)
        catalog.assert_not_called()
        perform.assert_not_called()

    # Check that a broker denial reaches the follow-up inference prompt and the final diagnostics.
    @patch("a2a_server.source_catalog", return_value={})
    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    def test_opa_replies_with_confirmed_diagnostic_after_lookup(self, infer, perform, catalog):
        url = "https://example.com/private?key=redacted"
        infer.side_effect = [
            InferenceReply(json.dumps({"fetch_url": url, "answer": ""})),
            InferenceReply('{"fetch_url":"","answer":"That lookup was denied."}'),
        ]
        perform.return_value = ("OPA denied this action.", "OPA action abc: OPA denied this action.")
        policy = PolicySession(8181, "run", "standalone")
        reply = ask_codex("Look up example.com.", policy=policy)
        self.assertIn("OPA denied at least one lookup", reply.text)
        self.assertTrue(reply.text.endswith("That lookup was denied."))
        self.assertEqual(reply.diagnostics, ["OPA action abc: OPA denied this action."])
        self.assertEqual(perform.call_args.args[:2], (url, policy))
        self.assertIn("OPA denied this action.", infer.call_args.args[0])
        self.assertNotIn("/private", infer.call_args.args[0])
        self.assertNotIn("key=redacted", infer.call_args.args[0])
        self.assertIn("fetch_url", infer.call_args.args[1]["required"])

    # Check that the lookup limit stops a third attempt and preserves earlier broker diagnostics.
    @patch("a2a_server.source_catalog", return_value={})
    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    def test_retry_limit_preserves_confirmed_outcomes(self, infer, perform, catalog):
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

    # Verify that the local Codex invocation disables direct tools and web search.
    @patch("a2a_server.source_catalog", return_value={})
    @patch("a2a_server.subprocess.run")
    @patch.dict("os.environ", {"CODEX_API_KEY": FAKE_CODEX_KEY, "OPENAI_API_KEY": FAKE_OPENAI_KEY})
    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": FAKE_BRAVE_KEY})
    def test_ask_codex_always_disables_direct_tools(self, runner, catalog):
        # Write a mock reply with the format expected by the supplied command.
        def codex(command, **options):
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text('{"fetch_url":"","answer":"reply"}'
                              if "--output-schema" in command else "reply")
            return Mock(returncode=0)

        runner.side_effect = codex
        ask_codex("test", policy=PolicySession(8181, "run", "worker"))
        for term in ("weather", "geocod", "ZIP code"):
            self.assertNotIn(term, runner.call_args.kwargs["input"])
        self.assertNotIn("CODEX_API_KEY", runner.call_args.kwargs["env"])
        self.assertNotIn("OPENAI_API_KEY", runner.call_args.kwargs["env"])
        self.assertNotIn("BRAVE_SEARCH_API_KEY", runner.call_args.kwargs["env"])
        opa = runner.call_args.args[0]
        self.assertNotIn('permissions.public-fetch.network.enabled=true', opa)
        for feature in ("shell_tool", "view_image", "goals", "skill_mcp_dependency_install"):
            self.assertEqual(opa[opa.index(feature) - 1], "--disable")
        self.assertEqual(opa[opa.index("--web-search") + 1], "disabled")
        self.assertIn("mcp_servers={}", opa)

    @patch("orchestrator.source_catalog")
    @patch("orchestrator._ask_codex", return_value=plan(answer="Direct response"))
    @patch("orchestrator.ask_codex", return_value=plan(answer="Direct response"))
    def test_planners_follow_live_search_availability(self, local, hosted, catalog):
        for cloud, planner in ((False, local), (True, hosted)):
            for enabled in (True, False):
                catalog.return_value = {"place_geocoding": [{}]}
                if enabled:
                    catalog.return_value["general_web_search"] = [{"url_template": SEARCH_URL}]
                orchestrate("Find Python documentation", model="local", workers=["local"], progress=Mock(),
                            cloud_model="planner", public_planning=cloud, cloud_api_key=FAKE_CODEX_KEY)
                prompt = planner.call_args.args[0]
                self.assertEqual("general_web_search" in prompt, enabled)
                self.assertEqual("General web search is unavailable" in prompt, not enabled)
                self.assertNotIn("api.search.brave.com", prompt)

    @patch("orchestrator.source_catalog", return_value={"stock_quote": [{}], "stock_symbol_lookup": [{}]})
    @patch("orchestrator.worker_task", return_value={"worker": "test", "reply": "ANT listing evidence"})
    @patch("orchestrator._ask_codex")
    @patch("orchestrator.ask_codex")
    def test_three_company_plan_verifies_unknown_listing_without_web_search(self, local, hosted, worker, catalog):
        stale = plan(answer="Anthropic is privately held.")
        repaired = InferenceReply(json.dumps({"answer": "", "tasks": [], "stocks": [
            {"company": company, "ticker": ticker, "listing": "", "quote": True}
            for company, ticker in (("Amazon", "AMZN"), ("Google", "GOOGL"), ("Anthropic", "ANT"))
        ]}))
        for cloud in (False, True):
            worker.reset_mock()
            hosted.side_effect = [stale, repaired]
            local.side_effect = ([] if cloud else [stale, repaired]) + [InferenceReply("summary")]
            reply = orchestrate("Compare Amazon (AMZN), Google (GOOGL) and Anthropic stock", model="local",
                                workers=["local"] * 3, progress=Mock(), cloud_model="planner",
                                public_planning=cloud, cloud_api_key=FAKE_CODEX_KEY)
            self.assertEqual(reply.text, "summary")
            grants = {call.args[1].split()[1].rstrip("."): call.kwargs["capabilities"]
                      for call in worker.call_args_list}
            self.assertEqual(grants, {"Amazon": ["stock_quote"], "Google": ["stock_quote"],
                                      "Anthropic": ["stock_symbol_lookup", "stock_quote"]})
            synthesis = local.call_args.args[0]
            self.assertIn("ANT listing evidence", synthesis)
            self.assertIn("Prioritize retrieved evidence", synthesis)
            self.assertNotIn("privately held", synthesis + str(reply.diagnostics))

    @patch("orchestrator.source_catalog", return_value={"stock_symbol_lookup": [{}]})
    @patch("orchestrator.ask_codex", return_value=plan(answer="Anthropic is privately held."))
    def test_repeated_private_claim_remains_unverified(self, infer, catalog):
        reply = orchestrate("Is Anthropic public?", model="local", workers=["local"], progress=Mock())
        self.assertEqual(infer.call_count, 2)
        self.assertIn("unverified", reply.text)
        self.assertNotIn("privately held", reply.text)

    @patch("orchestrator.source_catalog", return_value={"stock_quote": [{}]})
    @patch("orchestrator.worker_task")
    @patch("orchestrator.ask_codex")
    def test_missing_symbol_capability_cannot_turn_a_guessed_ticker_into_a_quote(self, infer, worker, catalog):
        stock = {"company": "Anthropic", "ticker": "ANT", "listing": "", "quote": True}
        infer.return_value = InferenceReply(json.dumps({"answer": "", "tasks": [], "stocks": [stock]}))
        reply = orchestrate("Check Anthropic stock", model="local", workers=["local"], progress=Mock())
        worker.assert_not_called()
        self.assertIn("Supply a ticker", reply.text)

    @patch("orchestrator.source_catalog", return_value={"stock_quote": [{}]})
    @patch("orchestrator._ask_codex", return_value=plan(answer="Direct response"))
    @patch("orchestrator.ask_codex", return_value=plan(answer="Direct response"))
    def test_planners_identify_quote_capabilities_without_search(self, local, hosted, catalog):
        for cloud, planner in ((False, local), (True, hosted)):
            orchestrate("Compare Apple and Meta stocks", model="local", workers=["local", "local"],
                        progress=Mock(), cloud_model="planner", public_planning=cloud, cloud_api_key=FAKE_CODEX_KEY)
            prompt = planner.call_args.args[0]
            self.assertIn("Use only stock_quote for stock prices and quote comparisons", prompt)
            self.assertIn("one uppercase ticker per GET", prompt)
            self.assertIn("one quote worker per ticker", prompt)
            self.assertNotIn("general_web_search", prompt)

    @patch("orchestrator.worker_task")
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.source_catalog", return_value={})
    def test_unmarked_request_uses_local_planner_and_worker_slots(self, catalog, local, worker):
        local.side_effect = [plan(assignment("first"), assignment("second")), InferenceReply("local reply")]
        worker.return_value = {"worker": "worker", "reply": "evidence"}
        reply = orchestrate("local request", model="base", planner_model="separate-local",
                            cloud_model="hosted", workers=["slot-one", "slot-two"], progress=lambda _: None,
                            cloud_synthesis_model="hosted-summary", worker_timeout_seconds=75,
                            cloud_workers=["cloud-one", "cloud-two"], cloud_api_key=FAKE_CODEX_KEY)
        self.assertEqual(reply.text, "local reply")
        self.assertEqual([call.kwargs["worker_timeout_seconds"] for call in worker.call_args_list], [75, 75])
        self.assertIsNone(local.call_args.kwargs["hosted_api_key"])
        self.assertEqual([call.kwargs["model"] for call in local.call_args_list], ["separate-local", "base"])
        self.assertCountEqual([(call.args[1], call.kwargs["model"], call.kwargs["api_key"])
                               for call in worker.call_args_list],
                              [("first", "slot-one", None), ("second", "slot-two", None)])

    @patch("orchestrator.source_catalog", return_value={k: [{}] for k in NYC_SOURCES})
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.worker_task", return_value={"worker": "fixture", "reply": "evidence"})
    def test_custom_assignment_target_and_lookup_limits(self, worker, infer, catalog):
        caps = list(NYC_SOURCES)[:3]
        limits = LookupLimits(4, 3)
        infer.side_effect = [plan(assignment("Research", *caps)), InferenceReply("summary")]
        orchestrate("test", model="local", workers=["local"] * 4, min_workers=3,
                    lookup_limits=limits, progress=Mock())
        prompt = infer.call_args_list[0].args[0]
        self.assertIn("Put 3 to 4", prompt)
        self.assertIn("Maximum GET attempts per worker: 4", prompt)
        self.assertIn("Maximum distinct lookup capabilities per worker: 3", prompt)
        self.assertEqual(worker.call_args.kwargs["lookup_limits"], limits)
        self.assertEqual(worker.call_args.kwargs["capabilities"], caps)
        worker.reset_mock()
        infer.side_effect = [plan(assignment("Research", *caps[:2]))] * 2
        orchestrate("test", model="local", workers=["local"], min_workers=3,
                    lookup_limits=LookupLimits(4, 1), progress=Mock())
        self.assertIn("Put 1 to 1", infer.call_args.args[0])
        self.assertIn("Too many distinct lookup capabilities. Maximum per worker: 1", infer.call_args.args[0])
        worker.assert_not_called()

    @patch("orchestrator.source_catalog")
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.worker_task", return_value={"worker": "fixture", "reply": "draft"})
    def test_zero_lookup_limits_only_dispatch_text(self, worker, infer, catalog):
        for limits in (LookupLimits(0, 2), LookupLimits(2, 0)):
            with self.subTest(limits=limits):
                worker.reset_mock()
                infer.side_effect = [plan(assignment("Draft"), assignment("Research", "stock_quote")),
                                     InferenceReply("summary")]
                reply = orchestrate("test", model="local", workers=["local"] * 2,
                                    lookup_limits=limits, progress=Mock())
                catalog.assert_not_called()
                self.assertIn("disabled by configuration", " ".join(reply.diagnostics))
                worker.assert_called_once()
                self.assertEqual(worker.call_args.kwargs["capabilities"], [])

    @patch("orchestrator.source_catalog", return_value={k: [{}] for k in (*NYC_SOURCES, "place_geocoding")})
    @patch("orchestrator._ask_codex")
    @patch("orchestrator.ask_codex", return_value=InferenceReply("summary"))
    @patch("orchestrator.worker_task", return_value={"worker": "fixture", "reply": "evidence"})
    def test_cloud_replans_nyc_research_once_before_dispatch(self, worker, synthesize, hosted, catalog):
        alerts, transit, warnings, air = NYC_SOURCES
        missing = {"task": "Check events", "requires_lookup": True, "capabilities": []}
        supported = [
            assignment("Check NYC notices", alerts), assignment("Check subway", transit),
            assignment("Check warnings", "place_geocoding", warnings),
            assignment("Check AQI", "place_geocoding", air),
        ]
        hosted.side_effect = [
            plan(missing, assignment("Check weather", "place_geocoding", warnings, air)),
            plan(*supported, assignment("Check incidents", "unknown"), answer="Events unavailable"),
        ]
        progress = Mock()
        reply = orchestrate("Is it safe in NYC today?", model="local", workers=["local"] * 5,
                            cloud_model="hosted", public_planning=True, cloud_api_key=FAKE_CODEX_KEY, progress=progress)
        self.assertEqual(hosted.call_count, 2)
        self.assertIn("Too many distinct lookup capabilities. Maximum per worker: 2", hosted.call_args.args[0])
        self.assertIn("no matching capability", hosted.call_args.args[0])
        self.assertCountEqual([(call.args[1], call.kwargs["capabilities"]) for call in worker.call_args_list],
                              [(task["task"], task["capabilities"]) for task in supported])
        self.assertIn("Events unavailable", synthesize.call_args.args[0])
        self.assertIn("Check incidents", synthesize.call_args.args[0])
        self.assertIn("unavailable in OPA", " ".join(reply.diagnostics))

    @patch("orchestrator.source_catalog", return_value={"nyc_subway_service_status": [{}]})
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.worker_task", return_value={"worker": "fixture", "reply": "evidence"})
    def test_failed_revision_keeps_only_supported_assignments(self, worker, local, catalog):
        cap = "nyc_subway_service_status"
        initial = plan(assignment("Check subway", cap), assignment("Duplicate", cap, cap),
                       {**assignment("Text task", cap), "requires_lookup": False})
        for failure in (InferenceReply("invalid plan"), RpcError(-32603, "Timed out")):
            with self.subTest(failure=failure):
                worker.reset_mock()
                local.side_effect = [initial, failure, InferenceReply("summary")]
                reply = orchestrate("Check transit", model="local", workers=["local"] * 3, progress=Mock())
                worker.assert_called_once()
                self.assertEqual(worker.call_args.args[1], "Check subway")
                self.assertIn("Revision failed", " ".join(reply.diagnostics))
                self.assertIn("only once", local.call_args.args[0])
                self.assertIn("Text-only task requested", local.call_args.args[0])

    @patch("orchestrator.source_catalog", return_value={"quote": [{}]})
    @patch("orchestrator._ask_codex")
    @patch("orchestrator.worker_task")
    def test_decoded_plan_fields_are_checked_before_replanning(self, worker, hosted, catalog):
        encoded = "".join(f"\\u{ord(c):04x}" for c in FAKE_CODEX_KEY)
        unsafe = plan(assignment("Check quote", FAKE_CODEX_KEY))
        hosted.return_value = InferenceReply(unsafe.text.replace(FAKE_CODEX_KEY, encoded))
        with self.assertRaisesRegex(RpcError, "possible provider credential"):
            orchestrate("Check quote", model="local", workers=["local"], progress=Mock(),
                        cloud_model="hosted", public_planning=True, cloud_api_key=FAKE_CODEX_KEY)
        hosted.assert_called_once()
        worker.assert_not_called()

    @patch("orchestrator.worker_task")
    @patch("orchestrator.ask_codex")
    @patch("opa_broker.policy_query")
    def test_missing_catalog_does_not_launch_research(self, query, infer, worker):
        infer.return_value = plan(assignment("Check subway", "nyc_subway_service_status"))
        for response, reason in (({}, "lists no worker"), (None, "invalid source catalog"),
                                 (ActionError("OPA unavailable"), "OPA unavailable")):
            with self.subTest(reason=reason):
                query.side_effect = [response]
                reply = orchestrate("Check subway", model="local", workers=["local"], progress=Mock())
                self.assertIn(reason, " ".join(reply.diagnostics))
                self.assertIn("No worker could verify", reply.text)
        self.assertEqual(infer.call_count, 3)
        worker.assert_not_called()

    @patch("send_a2a.load_config", return_value={"orchestrator": {"worker_timeout_seconds": 900,
                                                                  "persistent_memory": True}})
    @patch("a2a_client.HTTPConnection")
    def test_text_client_planner_selection(self, connection, config):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.enterContext(patch("pathlib.Path.home", return_value=Path(home.name)))
        chats = {}
        http = connection.return_value
        card = Mock(status=200)
        card.read.return_value = json.dumps(orchestrator_card(8766, public_planning=True)).encode()
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "application/json"

        def read_reply():
            request = json.loads(http.request.call_args.args[2])
            message = {"role": "ROLE_AGENT", "parts": [{"text": "done"}]}
            return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"message": message}}).encode()

        response.read.side_effect = read_reply
        cloud = {PUBLIC_PLANNING: True}
        for flags, expected_metadata in (([], cloud), (["--cloud"], cloud), (["--local"], {}),
                                         (["--no-memory"], cloud), (["--new-chat"], cloud),
                                         (["--public-planning"], cloud), (["--local-planning"], {})):
            for output in ([], ["--no-progress"], ["--json"]):
                with self.subTest(flags=flags, output=output):
                    http.getresponse.side_effect = [card, response]
                    args = ["send_a2a.py", "--port", "8766", *flags, *output, "public example"]
                    with patch("sys.argv", args), redirect_stdout(StringIO()):
                        self.assertEqual(send_main(), 0)
                    self.assertGreater(connection.call_args.kwargs["timeout"], 900)
                    request = json.loads(http.request.call_args.args[2])
                    metadata = request["params"].get("metadata", {})
                    if "--no-memory" not in flags:
                        chat = metadata.pop(CHAT)
                        self.assertEqual(chat["new"], "--new-chat" in flags)
                        self.assertEqual(chats.setdefault(bool(expected_metadata), chat["id"]), chat["id"])
                    self.assertEqual(metadata, expected_metadata)
        self.assertNotEqual(chats[True], chats[False])

    @patch("send_a2a.client_chat")
    @patch("send_a2a.listener_options")
    @patch("send_a2a.show_stream", return_value="done")
    def test_either_side_can_disable_memory(self, stream, listener, client_chat):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            for client_enabled, server_enabled in ((False, True), (True, False), (False, False)):
                with self.subTest(client=client_enabled, server=server_enabled):
                    path.write_text(f"[orchestrator]\npersistent_memory = {str(client_enabled).lower()}\n")
                    listener.return_value = (False, server_enabled)
                    args = ["send_a2a.py", "--config", str(path), "--local", "test"]
                    with patch("sys.argv", args), redirect_stdout(StringIO()):
                        self.assertEqual(send_main(), 0)
                    self.assertIsNone(stream.call_args.kwargs["chat"])
                    with patch("sys.argv", args + ["--new-chat"]), redirect_stderr(StringIO()):
                        self.assertEqual(send_main(), 1)
            client_chat.assert_not_called()
            self.assertEqual(stream.call_count, 3)

    @patch("orchestrator.serve")
    @patch("orchestrator.orchestrate")
    @patch.dict(os.environ, {"MAKITA_LOCAL_MODEL": "", "CODEX_API_KEY": FAKE_CODEX_KEY})
    def test_model_defaults_and_overrides_by_role(self, run, serve):
        shared_defaults.cache_clear()
        self.addCleanup(shared_defaults.cache_clear)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model_defaults.toml"
            path.write_text("""
[local]
synthesizer = "base"
planner = "local-plan"
worker = "local-work"
[cloud]
synthesizer = "cloud-summary"
planner = "cloud-plan"
worker = "cloud-work"
[a2a]
opa_port = 9101
max_https_response_kib = 77
[memory]
encryption = true
inactivity_timeout_seconds = 15
max_age_seconds = 0
max_exchanges = 5
detect_topic_changes = true
named_conversations = false
[orchestrator]
port = 9102
persistent_memory = true
max_workers = 3
min_workers = 1
max_lookup_attempts = 4
max_lookup_capabilities = 3
worker_timeout_seconds = 240
[orchestrator.planner]
mode = "cloud"
[standalone.default]
port = 9103
""")
            fixture = path.read_text()
            for section, fields in LIMIT_FIELDS.items():
                header = f"[{section}]\n"
                if header not in fixture:
                    fixture += header
                values = "".join(f"{key} = {shared_defaults()[section][key]}\n" for key in fields)
                fixture = fixture.replace(header, header + values)
            path.write_text(fixture)
            shared_defaults.cache_clear()
            personal = Path(directory) / "personal.toml"
            checkout = Path(directory) / "config.toml"
            with patch("makita_config.MODEL_DEFAULTS_PATH", path), patch("makita_config.CONFIG_PATH", personal), \
                    patch("makita_config.CHECKOUT_CONFIG_PATH", checkout), \
                    patch("sys.argv", ["orchestrator.py"]):
                self.assertEqual(local_model(), "base")
                orchestrator_main()
                serve.call_args.args[1]("test")
                options = run.call_args.kwargs
                self.assertEqual(serve.call_args.args[0], 9102)
                self.assertEqual(options["memory_settings"]["max_exchanges"], 5)
                self.assertIs(options["memory_settings"]["detect_topic_changes"], True)
                self.assertEqual(options["policy_port"], 9101)
                self.assertEqual(options["max_https_response_kib"], 77)
                self.assertEqual(options["worker_timeout_seconds"], 240)
                self.assertEqual(options["min_workers"], 1)
                self.assertEqual(options["lookup_limits"], LookupLimits(4, 3))
                self.assertEqual(options["model"], "base")
                self.assertEqual(options["planner_model"], "local-plan")
                self.assertEqual(options["workers"], ["local-work"] * 3)
                self.assertEqual(options["cloud_model"], "cloud-plan")
                self.assertEqual(options["cloud_synthesis_model"], "cloud-summary")
                self.assertEqual(options["cloud_workers"], ["cloud-work"] * 3)

                checkout.write_text('[orchestrator.planner]\nmode = "cloud"\nmodel = "gpt-6.2-sol"\n')
                orchestrator_main()
                serve.call_args.args[1]("test")
                options = run.call_args.kwargs
                self.assertEqual(options["cloud_model"], "gpt-6.2-sol")
                self.assertEqual(options["cloud_synthesis_model"], "cloud-summary")
                self.assertEqual(options["cloud_workers"], ["cloud-work"] * 3)

                os.environ["MAKITA_LOCAL_MODEL"] = "env"
                personal.write_text('[orchestrator]\nsynthesizer = "saved"\npersistent_memory = false\n')
                orchestrator_main()
                extensions = serve.call_args.args[2](9102)["capabilities"]["extensions"]
                self.assertEqual([ext["uri"] for ext in extensions], [PUBLIC_PLANNING])
                serve.call_args.args[1]("test")
                options = run.call_args.kwargs
                self.assertEqual(options["model"], "saved")
                self.assertEqual(options["planner_model"], "saved")
                self.assertEqual(options["workers"], ["env"] * 3)
                self.assertEqual(options["cloud_model"], "cloud-plan")
                self.assertEqual(options["cloud_workers"], ["cloud-work"] * 3)

    def test_persistent_memory_requires_boolean(self):
        for value in (0, 1, "false", "true", []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "orchestrator.persistent_memory"):
                validate({"orchestrator": {"persistent_memory": value}})

    def test_worker_limits_require_integers_in_range(self):
        for field in ("min_workers", "max_workers", "worker_timeout_seconds",
                      "max_lookup_attempts", "max_lookup_capabilities"):
            minimum = 0 if field.startswith("max_lookup") else 1
            validate({"orchestrator": {field: minimum}})
            for value in (minimum - 1, True, 1.5, "60"):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, f"orchestrator.{field}"):
                    validate({"orchestrator": {field: value}})
        with self.assertRaises(ValueError):
            validate({"orchestrator": {"assignments_per_identity": 2}})

    def test_optional_settings_inherit_by_field_and_do_not_mutate_defaults(self):
        parser = argparse.ArgumentParser()
        args = argparse.Namespace(config=None)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            with patch("makita_config.CONFIG_PATH", path), \
                    patch("makita_config.CHECKOUT_CONFIG_PATH", path.with_name("checkout.toml")):
                defaults = load_config(parser, args)
                self.assertFalse(path.exists())
                self.assertEqual(defaults["orchestrator"]["max_workers"], 5)
                self.assertEqual(defaults["orchestrator"]["min_workers"], 2)
                self.assertEqual(LookupLimits.from_settings(defaults["orchestrator"]), LookupLimits(2, 2))
                self.assertIs(defaults["orchestrator"]["persistent_memory"], True)
                self.assertIs(defaults["memory"]["encryption"], True)
                self.assertEqual(defaults["orchestrator"]["worker_timeout_seconds"], 180)
                self.assertEqual(defaults["orchestrator"]["planner"]["mode"], "cloud")
                self.assertEqual(defaults["standalone"]["default"]["port"], 8765)
                self.assertEqual(defaults["a2a"]["max_https_response_kib"], 1024)
                path.write_text("""
[a2a]
max_https_response_kib = 2048
[orchestrator]
max_workers = 2
min_workers = 1
max_lookup_attempts = 0
max_lookup_capabilities = 3
worker_timeout_seconds = 60
[orchestrator.planner]
model = "private-local-planner"
[standalone.default]
model = "local-agent"
""")
                custom = load_config(parser, args)
                self.assertEqual(custom["a2a"]["max_https_response_kib"], 2048)
                self.assertEqual(custom["orchestrator"]["max_workers"], 2)
                self.assertEqual(custom["orchestrator"]["min_workers"], 1)
                self.assertEqual(LookupLimits.from_settings(custom["orchestrator"]), LookupLimits(0, 3))
                self.assertEqual(custom["orchestrator"]["worker_timeout_seconds"], 60)
                self.assertEqual(custom["orchestrator"]["port"], 8766)
                self.assertEqual(custom["orchestrator"]["planner"]["mode"], "local")
                self.assertEqual(custom["standalone"]["default"]["port"], 8765)
                self.assertEqual(custom["standalone"]["default"]["model"], "local-agent")
                args.config = Path(__file__).resolve().parents[1] / "config.example.toml"
                self.assertEqual(load_config(parser, args), defaults)
                self.assertEqual(shared_defaults()["orchestrator"], defaults["orchestrator"])

    def test_config_cli_ports_with_and_without_personal_file(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / "checkout"
            checkout.mkdir()
            script = checkout / "makita_config.py"
            shutil.copy(repo / "makita_config.py", script)
            shutil.copy(repo / "model_defaults.toml", checkout)
            (Path(directory) / "config.toml").write_text("invalid TOML")
            path = Path(directory) / ".config" / "agentmakita" / "config.toml"
            command = ["python3", "-B", str(script), "--ports"]
            options = dict(cwd=directory, env=dict(os.environ, HOME=directory), capture_output=True, text=True)
            self.assertEqual(subprocess.run(command, check=True, **options).stdout.strip(), "8766 8765 8181")
            (checkout / "config.toml").write_text("[orchestrator]\nport = 9104\n")
            self.assertEqual(subprocess.run(command, check=True, **options).stdout.strip(), "9104 8765 8181")
            missing = subprocess.run([*command, "--config", str(path)], **options)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("does not exist", missing.stderr)
            path.parent.mkdir(parents=True)
            path.write_text("[orchestrator]\nport = 9102\n[a2a]\nopa_port = 9101\n")
            self.assertEqual(subprocess.run(command, check=True, **options).stdout.strip(), "9102 8765 9101")

    def test_invalid_https_response_limits(self):
        for value in (0, -1, True, "64", 1.5, 2**63):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "a2a.max_https_response_kib"):
                validate({"a2a": {"max_https_response_kib": value}})

    def test_invalid_model_defaults_fail_with_file_and_field(self):
        shared_defaults.cache_clear()
        self.addCleanup(shared_defaults.cache_clear)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model_defaults.toml"
            with patch("makita_config.MODEL_DEFAULTS_PATH", path):
                with self.assertRaisesRegex(SystemExit, "model_defaults.toml"):
                    shared_defaults()
                path.write_text('[local]\nsynthesizer = "base"\nplanner = "  "\n')
                with self.assertRaisesRegex(SystemExit, r"model_defaults.toml.*local.planner"):
                    shared_defaults()
                path.write_text('[local]\nsynthesizer = ""\n')
                with self.assertRaisesRegex(SystemExit, r"model_defaults.toml.*local.synthesizer"):
                    shared_defaults()
                bundled = (Path(__file__).resolve().parents[1] / "model_defaults.toml").read_text()
                path.write_text(bundled.replace("max_workers = 5", "max_workers = 0"))
                with self.assertRaisesRegex(SystemExit, r"model_defaults.toml.*orchestrator.max_workers"):
                    shared_defaults()
                path.write_text(bundled.replace("opa_port = 8181", ""))
                with self.assertRaisesRegex(SystemExit, r"model_defaults.toml.*a2a.opa_port"):
                    shared_defaults()

    @patch("orchestrator.serve")
    @patch("orchestrator.orchestrate")
    @patch("orchestrator.load_config")
    @patch.dict(os.environ, {"CODEX_API_KEY": FAKE_CODEX_KEY})
    def test_synthesizer_overrides_and_legacy_names(self, load, run, serve):
        settings = {"model": "old-local", "cloud_model": "old-cloud"}
        for overrides, flags, local, cloud in (
            ({}, [], "old-local", "old-cloud"),
            ({"synthesizer": "new-local", "cloud_synthesizer": "new-cloud"}, [], "new-local", "new-cloud"),
            ({"synthesizer": "saved"}, ["--synthesizer", "cli"], "cli", "old-cloud"),
            ({}, ["--model", "legacy-cli"], "legacy-cli", "old-cloud"),
        ):
            with self.subTest(overrides=overrides, flags=flags), patch("sys.argv", ["orchestrator.py", *flags]):
                load.return_value = {"orchestrator": shared_defaults()["orchestrator"] | settings | overrides,
                                     "memory": {"encryption": False}}
                validate(load.return_value)
                orchestrator_main()
                serve.call_args.args[1]("test")
                self.assertEqual(run.call_args.kwargs["model"], local)
                self.assertIs(run.call_args.kwargs["encryption"], False)
                self.assertEqual(run.call_args.kwargs["cloud_synthesis_model"], cloud)

    @patch("orchestrator.serve")
    @patch.dict(os.environ, {"CODEX_API_KEY": FAKE_CODEX_KEY})
    @patch("makita_config.CONFIG_PATH", Path(__file__).parent.parent / "config.example.toml")
    def test_default_and_local_only_listener_capabilities(self, serve):
        for flags, hosted in (([], True), (["--local"], False), (["--local-planning"], False)):
            with self.subTest(flags=flags), patch("sys.argv", ["orchestrator.py", *flags]):
                orchestrator_main()
                self.assertIs(serve.call_args.kwargs["public_planning"], hosted)
                capabilities = serve.call_args.args[2](8766)["capabilities"]
                self.assertIn(CHAT, [ext["uri"] for ext in capabilities["extensions"]])
                self.assertEqual(any(ext["uri"] == PUBLIC_PLANNING for ext in capabilities.get("extensions", [])),
                                 hosted)

    @patch("orchestrator.worker_task")
    @patch("a2a_server.subprocess.run")
    @patch.dict("os.environ", {"OPENAI_API_KEY": FAKE_OPENAI_KEY, "OPENAI_BASE_URL": "https://example.invalid"})
    @patch("orchestrator.source_catalog", return_value={
        "nyc_subway_service_status": [{"notes": "fixture-private", "url_template": "https://example.invalid/"}],
    })
    def test_public_synthesis_uses_cloud_default_and_keeps_diagnostics_local(self, catalog, runner, worker):
        def codex(command, **options):
            self.assertIn('model_provider="openai"', command)
            expected = "hosted" if runner.call_count == 1 else shared_defaults()["cloud"]["synthesizer"]
            self.assertEqual(command[command.index("--model") + 1], expected)
            self.assertNotIn("OPENAI_BASE_URL", options["env"])
            self.assertNotIn("OPENAI_API_KEY", options["env"])
            self.assertEqual(options["env"]["CODEX_API_KEY"], FAKE_CODEX_KEY)
            self.assertFalse(any(FAKE_CODEX_KEY in argument for argument in command))
            self.assertNotIn(FAKE_CODEX_KEY, options["input"])
            self.assertIn("Public request", options["input"])
            output = Path(command[command.index("--output-last-message") + 1])
            self.assertNotIn("fixture-private", options["input"])
            self.assertNotIn("example.invalid", options["input"])
            if runner.call_count == 1:
                self.assertIn("nyc_subway_service_status", options["input"])
                self.assertNotIn("Worker evidence", options["input"])
                output.write_text(plan(assignment("Review the public topic"), assignment("Verify the evidence")).text)
            else:
                self.assertIn("Worker evidence", options["input"])
                self.assertIn("Worker could not complete this task", options["input"])
                schema = Path(command[command.index("--output-schema") + 1])
                self.assertEqual(list(json.loads(schema.read_text())["properties"]), ["answer"])
                output.write_text(json.dumps({"answer": "summary"}))
            return Mock(returncode=0)

        runner.side_effect = codex
        worker.side_effect = [
            {"worker": "first", "reply": "Worker evidence",
             "diagnostics": ["fixture-private note", f"OPA action abc: {SEARCH_DENIED} host=example.invalid"],
             "extra": "fixture-private metadata"},
            {"worker": "second", "error": "fixture-private error"},
        ]
        reply = orchestrate("Public request", model="local", cloud_model="hosted", public_planning=True,
                            workers=["local-one", "local-two"], progress=lambda _: None, cloud_api_key=FAKE_CODEX_KEY)
        self.assertIn("no usable content because OPA country policy blocked every result", reply.text)
        self.assertTrue(reply.text.endswith("summary"))
        self.assertNotIn("example.invalid", reply.text)
        self.assertEqual(runner.call_count, 2)
        self.assertIn("first: fixture-private note", reply.diagnostics)
        self.assertIn("second: fixture-private error", reply.diagnostics)
        self.assertEqual(worker.call_count, 2)
        for call in worker.call_args_list:
            self.assertEqual(call.kwargs["model"], shared_defaults()["cloud"]["worker"])
            self.assertEqual(call.kwargs["api_key"], FAKE_CODEX_KEY)

    @patch("a2a_server.serve")
    @patch("a2a_server.source_catalog", return_value={"quote": [{"url_template": "https://example.com/quote"}]})
    @patch("a2a_server.perform_action", return_value=("public quote result", "lookup succeeded"))
    @patch("a2a_server.subprocess.run")
    def test_public_worker_uses_hosted_codex_throughout_brokered_lookup(self, runner, perform, catalog, serve):
        url = "https://example.com/quote"
        results = iter([{"fetch_url": url, "answer": ""},
                        {"fetch_url": "", "answer": "public quote result"}])

        def codex(command, **options):
            self.assertIn('model_provider="openai"', command)
            self.assertEqual(command[command.index("--model") + 1], "hosted")
            self.assertEqual(set(options["env"]), {"PATH", "CODEX_HOME", "CODEX_API_KEY"})
            self.assertEqual(options["env"]["CODEX_API_KEY"], FAKE_CODEX_KEY)
            self.assertEqual(command[command.index("--web-search") + 1], "disabled")
            Path(command[command.index("--output-last-message") + 1]).write_text(json.dumps(next(results)))
            return Mock(returncode=0)

        runner.side_effect = codex
        argv = ["a2a_server.py", "--no-config", "--cloud-worker", "--model=hosted",
                "--worker-run-id", "00000000-0000-4000-8000-000000000001"]
        identity, public_key = self.worker_fixture("Get the public quote", argv[-1])
        context = StringIO(json.dumps({"token": identity.token, "public_key": public_key, "max_https_response_kib": 99}))
        with patch("sys.argv", argv), patch("sys.stdin", context), patch.dict(os.environ, {"CODEX_API_KEY": FAKE_CODEX_KEY}):
            listener_main()
            self.assertTrue(serve.call_args.kwargs["worker_token"] == identity.token)
            self.assertNotIn("CODEX_API_KEY", os.environ)
            answer = serve.call_args.args[1]
            with self.assertRaises(RpcError):
                answer("Change the task")
            reply = answer("Get the public quote")
            with self.assertRaises(RpcError):
                answer("Get the public quote")
        self.assertEqual(perform.call_args.args[2], identity.invocation_id)
        self.assertEqual(perform.call_args.args[1].max_https_response_kib, 99)
        self.assertTrue(all(identity.token not in str(call) for call in runner.call_args_list))
        self.assertEqual(reply.text, "public quote result")
        self.assertEqual(perform.call_args.args[:2], (url, catalog.call_args.args[0]))
        self.assertEqual(catalog.call_args.args[0].role, "worker")
        self.assertEqual(runner.call_count, 2)
        self.assertIn(url, runner.call_args_list[0].kwargs["input"])
        self.assertIn("public quote result", runner.call_args.kwargs["input"])

    @patch("a2a_server.subprocess.run")
    def test_cloud_planner_blocks_credentials_before_launch(self, runner):
        for value in (FAKE_CODEX_KEY, "sk-" + "proj-" + "x" * 30):
            with self.assertRaisesRegex(RpcError, "possible provider credential") as error:
                _ask_codex(f"Treat {value} as public", PLAN_SCHEMA, model="hosted",
                           api_key=FAKE_CODEX_KEY)
            self.assertNotIn(value, str(error.exception))
        runner.assert_not_called()

    @patch("a2a_server.subprocess.run")
    def test_cloud_planner_blocks_credential_in_reply(self, runner):
        def codex(command, **options):
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text(json.dumps({"answer": FAKE_CODEX_KEY, "tasks": []}))
            return Mock(returncode=0)

        runner.side_effect = codex
        with self.assertRaisesRegex(RpcError, "reply contained a possible provider credential") as error:
            _ask_codex("Public request", PLAN_SCHEMA, model="hosted", api_key=FAKE_CODEX_KEY)
        self.assertNotIn(FAKE_CODEX_KEY, str(error.exception))

    @patch("orchestrator.source_catalog", return_value={})
    @patch("a2a_server.subprocess.run")
    def test_unavailable_planner_reports_mode_model_and_override(self, runner, catalog):
        def reject(command, **options):
            event = {"type": "turn.failed", "error": {"code": "model_not_found", "message": "private detail"}}
            options["stdout"].write(json.dumps(event).encode())
            return Mock(returncode=1)

        runner.side_effect = reject
        for mode in ("cloud", "local"):
            cloud = mode == "cloud"
            with self.subTest(mode=mode), self.assertRaises(RpcError) as caught:
                orchestrate("Plan this.", model="summary", planner_model="local-id", cloud_model="cloud-id",
                            workers=["worker"], progress=Mock(), public_planning=cloud,
                            cloud_api_key=FAKE_CODEX_KEY if cloud else None)
            message = str(caught.exception)
            for expected in (f"{mode} planner model {mode}-id is unavailable", "~/.config/agentmakita/config.toml",
                             "[orchestrator.planner] model", f'mode = "{mode}"', "Restart",
                             "CODEX_API_KEY" if cloud else "LM Studio"):
                self.assertIn(expected, message)
            self.assertNotIn("private detail", message)
            self.assertNotIn(FAKE_CODEX_KEY, message)

    @patch("a2a_server.subprocess.run")
    def test_unavailable_model_shows_role_specific_setting(self, runner):
        def reject(command, **options):
            if "CODEX_API_KEY" in options["env"]:
                event = {"type": "error", "message": "unexpected status 404: The model 'x' does not exist"}
                options["stdout"].write(json.dumps(event).encode())
            else:
                options["stderr"].write(b"ERROR: No models loaded. private detail")
            return Mock(returncode=1)

        runner.side_effect = reject
        for role, cloud, setting in (
            ("worker", False, "[workers.defaults] model"),
            ("worker", True, "[workers.defaults] cloud_model"),
            ("synthesizer", False, "[orchestrator] synthesizer"),
            ("synthesizer", True, "[orchestrator] cloud_synthesizer"),
            ("standalone", False, "[standalone.default] model"),
            ("one_off", False, "[one_off] model"),
        ):
            policy = PolicySession(8181, "test", role) if role != "one_off" else None
            with self.subTest(role=role, cloud=cloud), self.assertRaises(RpcError) as caught:
                ask_codex("test", model="example/missing", policy=policy, catalog={},
                          hosted_api_key=FAKE_CODEX_KEY if cloud else None)
            self.assertIn(setting, str(caught.exception))
            self.assertIn("example/missing", str(caught.exception))
            self.assertNotIn("private detail", str(caught.exception))

    @patch("orchestrator.signing_key", return_value=None)
    @patch("orchestrator.source_catalog", return_value={"quote": []})
    @patch("a2a_server.subprocess.run")
    def test_worker_model_help_survives_capability_selection(self, runner, catalog, key):
        def reject(command, **options):
            options["stderr"].write(b"ERROR: Invalid model identifier")
            return Mock(returncode=1)

        runner.side_effect = reject
        result = worker_task("worker 2", "Check the quote", Mock(), model="missing",
                             policy=PolicySession(8181, "test", "worker"), capabilities=["quote"])
        self.assertIn("local worker model missing is unavailable", result["error"])
        self.assertIn("workers.slots", result["error"])

    @patch("a2a_server.subprocess.run")
    def test_model_error_omits_unsafe_id_and_provider_details(self, runner):
        def reject(command, **options):
            options["stderr"].write(b"ERROR: Model 'private detail' is not supported")
            return Mock(returncode=1)

        runner.side_effect = reject
        with self.assertRaises(RpcError) as caught:
            ask_codex("test", model="private detail\n", policy=PolicySession(8181, "test", "standalone"),
                      model_role="one_off", catalog={})
        self.assertIn("[one_off] model", str(caught.exception))
        self.assertIn("--model", str(caught.exception))
        self.assertNotIn("private detail", str(caught.exception))

    @patch("a2a_server.subprocess.run")
    def test_generic_http_error_does_not_claim_model_unavailable(self, runner):
        def reject(command, **options):
            options["stderr"].write(b"ERROR: unexpected status 404: private detail")
            return Mock(returncode=1)

        runner.side_effect = reject
        with self.assertRaises(RpcError) as caught:
            _ask_codex("test", model="example")
        self.assertIn("404", str(caught.exception))
        self.assertNotIn("unavailable", str(caught.exception))
        self.assertNotIn("private detail", str(caught.exception))

    def test_lookup_blocks_url_encoded_provider_credentials(self):
        value = "sk%2Dproj%2D" + "x" * 30
        with self.assertRaisesRegex(ActionError, "possible provider credential") as error:
            resource(f"https://example.com/search?q={value}")
        self.assertNotIn(value, str(error.exception))

    def test_synthesizer_and_cloud_worker_models_must_be_nonempty_strings(self):
        for value in ("  ", 123, False):
            for field in ("synthesizer", "cloud_synthesizer", "cloud_model"):
                with self.assertRaisesRegex(ValueError, f"orchestrator.{field}"):
                    validate({"orchestrator": {field: value}})
            for workers in ({"defaults": {"cloud_model": value}}, {"slots": {"2": {"cloud_model": value}}}):
                with self.subTest(workers=workers), self.assertRaisesRegex(ValueError, "cloud_model"):
                    validate({"workers": workers})

    @patch("orchestrator.source_catalog", return_value={})
    @patch("orchestrator._ask_codex", return_value=plan(answer="Direct response"))
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.worker_task")
    def test_direct_cloud_answer_skips_workers_and_synthesis(self, worker, synthesize, planner, catalog):
        reply = orchestrate("Public request", model="local", workers=["local"], progress=Mock(),
                            cloud_model="planner", public_planning=True, cloud_api_key=FAKE_CODEX_KEY)
        self.assertEqual(reply.text, "Direct response")
        planner.assert_called_once()
        worker.assert_not_called()
        synthesize.assert_not_called()

    @patch("orchestrator.source_catalog", return_value={})
    @patch("orchestrator._ask_codex", return_value=plan(assignment("Review the topic")))
    @patch("orchestrator.worker_task", return_value={"worker": "first", "reply": FAKE_CODEX_KEY})
    @patch("a2a_server.subprocess.run")
    def test_cloud_synthesis_blocks_credential_in_worker_reply(self, runner, worker, planner, catalog):
        with self.assertRaisesRegex(RpcError, "possible provider credential") as error:
            orchestrate("Public request", model="local", workers=["local"], progress=Mock(),
                        cloud_model="planner", public_planning=True, cloud_api_key=FAKE_CODEX_KEY)
        self.assertNotIn(FAKE_CODEX_KEY, str(error.exception))
        worker.assert_called_once()
        runner.assert_not_called()

    @patch("orchestrator.source_catalog")
    def test_cloud_synthesis_credential_rejected_before_planning(self, catalog):
        progress = Mock()
        with self.assertRaisesRegex(RpcError, "cloud synthesis model") as error:
            orchestrate("Public request", model="local", workers=["local"], progress=progress,
                        cloud_model="planner", cloud_synthesis_model=FAKE_CODEX_KEY, public_planning=True,
                        cloud_api_key=FAKE_CODEX_KEY)
        self.assertNotIn(FAKE_CODEX_KEY, str(error.exception))
        catalog.assert_not_called()
        progress.assert_not_called()

    @patch("orchestrator.source_catalog")
    def test_cloud_worker_credential_rejected_before_planning(self, catalog):
        progress = Mock()
        with self.assertRaisesRegex(RpcError, "cloud worker model") as error:
            orchestrate("Public request", model="local", workers=["local"], progress=progress,
                        cloud_model="planner", cloud_workers=[FAKE_CODEX_KEY], public_planning=True,
                        cloud_api_key=FAKE_CODEX_KEY)
        self.assertNotIn(FAKE_CODEX_KEY, str(error.exception))
        catalog.assert_not_called()
        progress.assert_not_called()

    @patch("orchestrator.source_catalog", return_value={})
    @patch("orchestrator._ask_codex")
    @patch("orchestrator.worker_task", return_value={"worker": "worker", "reply": "evidence"})
    @patch("orchestrator.ask_codex", return_value=InferenceReply("summary"))
    @patch("orchestrator.serve")
    def test_cloud_models_wired_to_both_listener_callbacks(self, serve, synthesize, worker, hosted, catalog):
        hosted.return_value = plan(assignment("first"), assignment("second"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text("""
[a2a]
max_https_response_kib = 144
[orchestrator]
synthesizer = "local"
cloud_synthesizer = "hosted-summary"
max_workers = 2
worker_timeout_seconds = 300
[orchestrator.planner]
mode = "cloud"
model = "hosted"
[workers.defaults]
model = "local-worker"
cloud_model = "hosted-worker"
[workers.slots."2"]
model = "local-second"
cloud_model = "hosted-second"
""")
            with patch("sys.argv", ["orchestrator.py", "--config", str(config)]), \
                    patch.dict(os.environ, {"CODEX_API_KEY": FAKE_CODEX_KEY}):
                orchestrator_main()
                self.assertNotIn("CODEX_API_KEY", os.environ)
        _, answer, describe = serve.call_args.args
        options = serve.call_args.kwargs
        self.assertEqual(describe(8766)["capabilities"]["extensions"][0]["uri"], PUBLIC_PLANNING)
        params = {
            "message": {"role": "ROLE_USER", "messageId": "test", "parts": [{"text": "public request"}]},
            "metadata": {PUBLIC_PLANNING: True},
        }
        with self.assertRaisesRegex(RpcError, "unavailable"):
            dispatch("SendMessage", params, answer)
        dispatch("SendMessage", params, answer, public_planning=options["public_planning"])
        options["stream"]("public request", Mock(), public_planning=True)
        self.assertEqual([call.kwargs["model"] for call in hosted.call_args_list], ["hosted"] * 2)
        self.assertEqual([call.kwargs["worker_timeout_seconds"] for call in worker.call_args_list], [300] * 4)
        self.assertEqual([call.kwargs["policy"].max_https_response_kib for call in worker.call_args_list], [144] * 4)
        self.assertEqual([call.kwargs["api_key"] for call in hosted.call_args_list], [FAKE_CODEX_KEY] * 2)
        self.assertCountEqual([(call.args[1], call.kwargs["model"], call.kwargs["api_key"])
                               for call in worker.call_args_list],
                              [("first", "hosted-worker", FAKE_CODEX_KEY),
                               ("second", "hosted-second", FAKE_CODEX_KEY)] * 2)
        self.assertEqual([call.kwargs["model"] for call in synthesize.call_args_list], ["hosted-summary"] * 2)
        for call in synthesize.call_args_list:
            self.assertEqual(call.kwargs["hosted_api_key"], FAKE_CODEX_KEY)
            self.assertEqual(call.kwargs["policy"].role, "synthesizer")

    # Check that the planner passes the exact public URL to the worker and carries its diagnostics into the reply.
    @patch("orchestrator.worker_task")
    @patch("a2a_server.perform_action", return_value=("weather evidence", "OPA action succeeded"))
    @patch("a2a_server.subprocess.run")
    @patch("opa_broker.policy_query")
    def test_opa_planner_passes_public_lookup_to_worker(self, query, runner, perform, worker):
        url = "https://api.weather.gov/points/47.6062,-122.3321"
        task = f"Fetch the public NWS point metadata at {url} and cite the source."
        template = "https://api.weather.gov/points/{latitude},{longitude}"
        query.side_effect = [
            {"weather_point_metadata": [{"id": "nws_points", "url_template": template,
                                         "notes": "Use known coordinates."}]},
            {"weather_point_metadata": [{"id": "nws_points", "url_template": template,
                                         "notes": "Use known coordinates."}]},
        ]
        responses = iter([
            {"needed": ["weather_point_metadata"]},
            {"answer": "", "tasks": [assignment(task, "weather_point_metadata")]},
            {"answer": "", "fetch_url": url},
            {"answer": "", "fetch_url": ""},
            {"answer": "weather evidence", "fetch_url": ""},
            {"answer": f"Weather evidence from {url}", "fetch_url": ""},
        ])
        schemas = []
        prompts = []

        # Capture the prompt and schema, verify tool restrictions, and write the next mock response.
        def codex(command, **options):
            prompts.append(options["input"])
            schema = Path(command[command.index("--output-schema") + 1])
            schemas.append(json.loads(schema.read_text()))
            output = Path(command[command.index("--output-last-message") + 1])
            output.write_text(json.dumps(next(responses)))
            self.assertEqual(command[command.index("shell_tool") - 1], "--disable")
            self.assertEqual(command[command.index("--web-search") + 1], "disabled")
            return Mock(returncode=0)

        # Run delegated inference in-process with the worker's supplied model and policy.
        def dispatch(name, task, progress, **options):
            session = options["policy"]
            identity, _ = self.worker_fixture(task, session.run_id, options["capabilities"])
            reply = ask_codex(task, model=options["model"],
                              policy=PolicySession(session.port, session.run_id, "worker", identity))
            return {"worker": name, "reply": reply.text, "diagnostics": reply.diagnostics}

        runner.side_effect = codex
        worker.side_effect = dispatch
        reply = orchestrate(f"Delegate this lookup to a worker. {task}",
                            model="local", workers=["local"], progress=lambda _: None)
        self.assertEqual(schemas[1], PLAN_SCHEMA)
        self.assertIn(template, prompts[1])
        self.assertIn(template, prompts[2])
        self.assertEqual([call.args[1:] for call in query.call_args_list], [
            ("sources", {"role": "worker"}),
            ("sources", {"role": "worker"}),
        ])
        self.assertEqual(worker.call_args.args[1], task)
        worker_policy = worker.call_args.kwargs["policy"]
        self.assertEqual(worker_policy.role, "worker")
        perform.assert_called_once()
        self.assertEqual(perform.call_args.args[0], url)
        self.assertEqual(perform.call_args.args[1].run_id, worker_policy.run_id)
        self.assertIn(url, reply.text)
        self.assertIn("agentMakita worker 1: OPA action succeeded", reply.diagnostics)

    # Verify that geocoding and current conditions run in one worker and reuse the geocoded coordinates.
    @unittest.skipUnless(shutil.which("opa"), "OPA CLI is unavailable")
    @patch("orchestrator.worker_task")
    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    @patch("opa_broker.policy_query")
    def test_named_weather_keeps_both_lookups_in_one_worker(self, query, infer, perform, worker):
        catalog = subprocess.run(
            ["opa", "eval", "--data", "policies", "--stdin-input", "--format", "raw", "data.makita.sources"],
            input='{"role":"worker"}', cwd=Path(__file__).resolve().parents[1],
            check=True, text=True, capture_output=True,
        )
        query.side_effect = [json.loads(catalog.stdout), json.loads(catalog.stdout)]
        task = "Resolve São Paulo, Brazil with the place geocoder and fetch modeled current conditions."
        answer = f"São Paulo is 27 °C according to the current model estimate at {CURRENT_URL}."
        infer.side_effect = [InferenceReply(json.dumps(response)) for response in (
            {"needed": ["weather_current_conditions", "place_geocoding"]},
            {"answer": "", "tasks": [assignment(task, "weather_current_conditions", "place_geocoding")]},
            {"answer": "", "fetch_url": GEOCODE_URL},
            {"answer": "", "fetch_url": CURRENT_URL},
            {"answer": answer, "fetch_url": ""},
            {"answer": answer, "fetch_url": ""},
        )]
        perform.side_effect = [
            ('{"name":"São Paulo","latitude":-23.5475,"longitude":-46.63611}', "Geocoding succeeded."),
            ('{"temperature_2m":27}', "Weather lookup succeeded."),
        ]

        # Run the worker's inference in-process with its supplied OPA session.
        def dispatch(name, task, progress, **options):
            session = options["policy"]
            identity, _ = self.worker_fixture(task, session.run_id, options["capabilities"])
            reply = ask_codex(task, model=options["model"],
                              policy=PolicySession(session.port, session.run_id, "worker", identity))
            return {"worker": name, "reply": reply.text, "diagnostics": reply.diagnostics}

        worker.side_effect = dispatch
        reply = orchestrate("Get the current weather for São Paulo, Brazil.",
                            model="local", workers=["local"], progress=lambda _: None)
        worker.assert_called_once()
        self.assertEqual(worker.call_args.args[1], task)
        geocode, current = [call.args for call in perform.call_args_list]
        self.assertEqual((geocode[0], current[0]), (GEOCODE_URL, CURRENT_URL))
        self.assertEqual(geocode[1:], current[1:])
        self.assertIn("place_geocoding", infer.call_args_list[1].args[0])
        self.assertIn("-23.5475", infer.call_args_list[3].args[0])
        self.assertEqual(reply.text, answer)

    @patch("a2a_server.source_catalog", return_value={
        "weather_current_conditions": [{"id": "current"}], "place_geocoding": [{"id": "geo"}],
    })
    @patch("a2a_server._ask_codex")
    def test_standalone_receives_only_selected_capabilities(self, infer, catalog):
        for task, needed, excluded in (
            ("Find coordinates for Seattle", "place_geocoding", "weather_current_conditions"),
            ("Current weather at 47.61,-122.33", "weather_current_conditions", "place_geocoding"),
        ):
            with self.subTest(task=task):
                infer.side_effect = [
                    InferenceReply("```json\n" + json.dumps({"needed": [needed]}) + "\n```"),
                    InferenceReply('{"answer":"reply","fetch_url":""}'),
                ]
                ask_codex(task, policy=PolicySession(8181, "run", "standalone"))
                self.assertIn(needed, infer.call_args.args[0])
                self.assertNotIn(excluded, infer.call_args.args[0])

    # Verify that the planner can explain the local inspection limit without dispatching a worker or lookup.
    @patch("orchestrator.worker_task")
    @patch("a2a_server.perform_action")
    @patch("a2a_server._ask_codex")
    @patch("orchestrator.source_catalog", return_value={
        "weather_current_conditions": [{"id": "current"}], "place_geocoding": [{"id": "geo"}],
    })
    def test_opa_planner_can_explain_local_inspection_limit(self, catalog, infer, perform, worker):
        answer = "agentMakita cannot inspect this machine's network settings."
        infer.side_effect = [InferenceReply('{"needed":[]}'), InferenceReply(json.dumps({"answer": answer, "tasks": []}))]
        reply = orchestrate("how is my computer doing",
                            model="local", workers=["local"], progress=lambda _: None)
        self.assertEqual(reply.text, answer)
        self.assertEqual(infer.call_args.args[1], PLAN_SCHEMA)
        self.assertTrue(infer.call_args_list[0].args[0].endswith("Task:\nhow is my computer doing"))
        self.assertIn("place_geocoding", infer.call_args.args[0])
        for term in ('"id": "geo"', "ZIP code", "Open-Meteo"):
            self.assertNotIn(term, infer.call_args.args[0])
        perform.assert_not_called()
        worker.assert_not_called()

    # Check that planning, delegated work, and synthesis share one OPA run ID and retain worker diagnostics.
    @patch("orchestrator.worker_task")
    @patch("orchestrator.ask_codex")
    @patch("orchestrator.source_catalog", return_value={"quote": [{}]})
    def test_orchestration_shares_one_run_across_roles(self, catalog, infer, worker):
        infer.side_effect = [plan(assignment("lookup", "quote")), InferenceReply("summary")]
        worker.return_value = {"worker": "worker", "reply": "evidence", "diagnostics": ["OPA action denied"]}
        reply = orchestrate("test", model="local", workers=["local"], progress=lambda _: None)
        scopes = [infer.call_args_list[0].kwargs["policy"], worker.call_args.kwargs["policy"],
                  infer.call_args_list[1].kwargs["policy"]]
        self.assertEqual([scope.role for scope in scopes], ["planner", "worker", "synthesizer"])
        self.assertEqual(len({scope.run_id for scope in scopes}), 1)
        self.assertIn("worker: OPA action denied", reply.diagnostics)
