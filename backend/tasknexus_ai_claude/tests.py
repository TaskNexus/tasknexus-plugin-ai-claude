"""Claude Code Provider 测试。

只导入 provider，可脱离宿主运行：在 backend 目录执行
    python -m unittest tasknexus_ai_claude.tests -v
fixtures/*.jsonl 是 Claude Code 2.1.228 的真实 stdout（已脱敏），其余用例中的单行 JSON 按同一格式构造。
"""

import json
import unittest
from pathlib import Path

from .provider import PERMISSION_MODE_CHOICES, PLAN_MCP_DISALLOWED_TOOLS, SERVICE_NAME, ClaudeProvider

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIRST_SESSION_ID = "34948303-c2ba-42ac-9fb5-72fe9733e4bd"
TOOL_SESSION_ID = "4cf3e723-2ad2-40ec-aa58-f71d0953afae"


def _request(**overrides):
    request = {
        "prompt": "只回复 OK",
        "executable": "claude",
        "model": "",
        "native_session_id": "",
        "extra_args": [],
        "options": {},
    }
    request.update(overrides)
    return request


def _parse_lines(lines):
    provider = ClaudeProvider()
    state = provider.create_parse_state()
    events = []
    for line in lines:
        events.extend(provider.parse_stdout_line(line, state))
    return events, state


def _parse_fixture(name):
    return _parse_lines((FIXTURES / name).read_text(encoding="utf-8").splitlines())


def _of(events, event_type):
    return [event for event in events if event["type"] == event_type]


def _joined(events, event_type):
    return "".join(event["text"] for event in _of(events, event_type))


class MetadataTests(unittest.TestCase):
    def test_service_name(self):
        self.assertEqual(SERVICE_NAME, "ai.provider.claude")

    def test_metadata_fields(self):
        metadata = ClaudeProvider().get_metadata()
        self.assertEqual(metadata["provider"], "claude")
        self.assertEqual(metadata["default_executable"], "claude")
        self.assertTrue(metadata["supports_native_session"])
        self.assertTrue(metadata["supports_model_override"])
        self.assertEqual(
            metadata["secret_env_keys"],
            ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"],
        )
        credential_types = {field["key"]: field["type"] for field in metadata["credential_fields"]}
        self.assertEqual(
            credential_types,
            {
                "ANTHROPIC_API_KEY": "secret",
                "ANTHROPIC_AUTH_TOKEN": "secret",
                "ANTHROPIC_BASE_URL": "url",
            },
        )
        field = metadata["option_fields"][0]
        self.assertEqual(field["key"], "permission_mode")
        self.assertEqual(field["type"], "select")
        self.assertEqual(field["default"], "default")
        self.assertEqual(field["dangerous_values"], ["bypassPermissions"])
        self.assertEqual([choice["value"] for choice in field["choices"]], list(PERMISSION_MODE_CHOICES))

    def test_metadata_is_a_copy(self):
        provider = ClaudeProvider()
        provider.get_metadata()["option_fields"].clear()
        self.assertEqual(len(provider.get_metadata()["option_fields"]), 4)

    def test_version_command(self):
        self.assertEqual(ClaudeProvider().build_version_command("/usr/local/bin/claude"), ["/usr/local/bin/claude", "--version"])

    def test_option_scope_and_presets(self):
        provider = ClaudeProvider()
        metadata = provider.get_metadata()
        self.assertEqual(metadata["option_fields"][0]["scope"], "runtime")
        self.assertEqual(
            metadata["supported_presets"],
            {
                "execution_mode": ["read_only", "workspace_edit", "auto"],
                "reasoning_effort": ["low", "medium", "high", "max"],
            },
        )
        self.assertEqual(provider.resolve_presets({"execution_mode": "read_only"}), {"permission_mode": "plan"})
        self.assertEqual(provider.resolve_presets({"execution_mode": "workspace_edit"}), {"permission_mode": "acceptEdits"})
        self.assertEqual(provider.resolve_presets({"execution_mode": "auto"}), {"permission_mode": "bypassPermissions"})
        self.assertEqual(provider.resolve_presets({"reasoning_effort": "high"}), {"effort": "high"})


class BuildCommandTests(unittest.TestCase):
    BASE = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]

    def test_first_turn(self):
        command = ClaudeProvider().build_command(_request())
        self.assertEqual(command["argv"], self.BASE)
        self.assertEqual(command["stdin"], "只回复 OK")

    def test_prompt_never_in_argv(self):
        command = ClaudeProvider().build_command(_request(prompt="--help 不是参数"))
        self.assertNotIn("--help 不是参数", command["argv"])
        self.assertEqual(command["stdin"], "--help 不是参数")

    def test_resume_model_options_and_extra_args_order(self):
        command = ClaudeProvider().build_command(
            _request(
                executable="/opt/bin/claude",
                model="opus",
                native_session_id=FIRST_SESSION_ID,
                extra_args=["--max-budget-usd", "1"],
                options={"permission_mode": "acceptEdits"},
            )
        )
        self.assertEqual(
            command["argv"],
            ["/opt/bin/claude"]
            + self.BASE[1:]
            + ["--model", "opus", "--resume", FIRST_SESSION_ID, "--permission-mode", "acceptEdits", "--max-budget-usd", "1"],
        )

    def test_default_permission_mode_is_not_passed(self):
        command = ClaudeProvider().build_command(_request(options={"permission_mode": "default"}))
        self.assertNotIn("--permission-mode", command["argv"])

    def test_dangerous_permission_mode(self):
        command = ClaudeProvider().build_command(_request(options={"permission_mode": "bypassPermissions"}))
        self.assertEqual(command["argv"][-2:], ["--permission-mode", "bypassPermissions"])

    def test_invalid_options_rejected(self):
        provider = ClaudeProvider()
        with self.assertRaises(ValueError):
            provider.build_command(_request(options={"permission_mode": "yolo"}))
        with self.assertRaises(ValueError):
            provider.build_command(_request(options={"effort": "extreme"}))
        with self.assertRaises(ValueError):
            provider.build_command(_request(extra_args="--verbose"))

    def test_effort_and_context_trim_options(self):
        provider = ClaudeProvider()
        command = provider.build_command(
            _request(
                options={
                    "effort": "medium",
                    "disable_tool_search": True,
                    "disable_slash_commands": True,
                }
            )
        )
        self.assertEqual(command["argv"], self.BASE + ["--effort", "medium", "--disable-slash-commands"])
        self.assertEqual(command["env"], {"ENABLE_TOOL_SEARCH": "false"})

    def test_default_effort_is_not_passed(self):
        command = ClaudeProvider().build_command(_request(options={"effort": "default"}))
        self.assertNotIn("--effort", command["argv"])
        self.assertNotIn("env", command)

    def test_empty_executable_falls_back_to_default(self):
        command = ClaudeProvider().build_command(_request(executable=""))
        self.assertEqual(command["argv"][0], "claude")


class FixtureParseTests(unittest.TestCase):
    def test_first_turn(self):
        events, state = _parse_fixture("first_turn.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual(state["session_id"], FIRST_SESSION_ID)
        # 有 partial messages 时，完整 assistant 消息里的 text 不能再发一次。
        self.assertEqual([event["text"] for event in _of(events, "delta")], ["O", "K"])
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "OK"}])
        self.assertEqual(_of(events, "error"), [])
        self.assertEqual(
            _of(events, "usage"),
            [
                {
                    "type": "usage",
                    "input_tokens": 1 + 39396,
                    "output_tokens": 2,
                    "cache_read_tokens": 0,
                    "cost_usd": 0.24628,
                    "duration_ms": 3194,
                }
            ],
        )
        self.assertEqual(ClaudeProvider().finalize(0, "", state), [])

    def test_resume_keeps_session_and_streams_thinking(self):
        events, _ = _parse_fixture("resume.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual(_joined(events, "thought"), "The user wants exactly \"OK\" as the reply, so that's all I'll give.\n\n")
        self.assertEqual(_joined(events, "delta"), "\"OK\" — exactly that, nothing else.")
        self.assertEqual(_of(events, "message")[0]["text"], "\"OK\" — exactly that, nothing else.")
        usage = _of(events, "usage")[0]
        self.assertEqual(usage["cache_read_tokens"], 39416)
        self.assertEqual(usage["input_tokens"], 1 + 28 + 39416)
        self.assertEqual(usage["output_tokens"], 32)

    def test_tool_call(self):
        events, _ = _parse_fixture("tool_call.jsonl")
        self.assertEqual(_of(events, "session")[0]["native_session_id"], TOOL_SESSION_ID)
        self.assertEqual(
            _of(events, "tool_call"),
            [{"type": "tool_call", "id": "toolu_bdrk_01Mhz1qjUNSWbXx4GASSAWwc", "name": "Glob", "input": {"pattern": "*"}}],
        )
        self.assertEqual(
            _of(events, "tool_result"),
            [{"type": "tool_result", "id": "toolu_bdrk_01Mhz1qjUNSWbXx4GASSAWwc", "output": "No files found", "is_error": False}],
        )
        self.assertEqual(_joined(events, "delta"), "I'll list the files in the current directory.\n\nDONE")
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "DONE"}])
        ordered = [event["type"] for event in events if event["type"] in ("tool_call", "tool_result", "message")]
        self.assertEqual(ordered, ["tool_call", "tool_result", "message"])


class LineParseTests(unittest.TestCase):
    def test_unparseable_lines_return_empty(self):
        provider = ClaudeProvider()
        state = provider.create_parse_state()
        for line in [
            "",
            "   ",
            "not json",
            "{broken",
            "[1, 2]",
            "42",
            '{"type": "unknown"}',
            '{"type": "stream_event", "event": "oops"}',
            '{"type": "assistant", "message": null}',
            '{"type": "assistant", "message": {"content": "text"}}',
            '{"type": "user", "message": {"content": "plain prompt"}}',
            '{"type": "system", "subtype": "status", "status": "requesting"}',
        ]:
            self.assertEqual(provider.parse_stdout_line(line, state), [], line)
        self.assertEqual(provider.parse_stdout_line(None, state), [])

    def test_assistant_text_without_partial_messages_becomes_delta(self):
        events, _ = _parse_lines(
            [
                json.dumps({"type": "assistant", "message": {"id": "msg_1", "content": [
                    {"type": "thinking", "thinking": "想一想"},
                    {"type": "text", "text": "第一段"},
                ]}}),
                json.dumps({"type": "assistant", "message": {"id": "msg_2", "content": [{"type": "text", "text": "第二段"}]}}),
            ]
        )
        self.assertEqual(_joined(events, "thought"), "想一想")
        self.assertEqual(_joined(events, "delta"), "第一段\n\n第二段")

    def test_session_emitted_once(self):
        init = json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"})
        result = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "s-2"})
        events, _ = _parse_lines([init, init, result])
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": "s-1"}])

    def test_session_from_result_when_init_missing(self):
        result = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "s-9"})
        events, _ = _parse_lines([result])
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": "s-9"}])

    def test_tool_result_list_content_and_error_flag(self):
        line = json.dumps({"type": "user", "message": {"role": "user", "content": [{
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "is_error": True,
            "content": [{"type": "text", "text": "permission denied"}, {"type": "image", "source": {}}],
        }]}})
        events, _ = _parse_lines([line])
        self.assertEqual(events, [{"type": "tool_result", "id": "toolu_1", "output": "permission denied\n[image]", "is_error": True}])

    def test_subagent_stream_is_not_mixed_into_reply(self):
        line = json.dumps({
            "type": "stream_event",
            "parent_tool_use_id": "toolu_task",
            "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "子任务输出"}},
        })
        events, _ = _parse_lines([line])
        self.assertEqual(events, [])

    def test_error_result(self):
        provider = ClaudeProvider()
        state = provider.create_parse_state()
        events = provider.parse_stdout_line(json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Invalid API key · Please run /login",
            "session_id": "s-err",
            "duration_ms": 12,
            "total_cost_usd": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }), state)
        self.assertEqual(_of(events, "error"), [{"type": "error", "message": "Invalid API key · Please run /login"}])
        self.assertEqual(_of(events, "message"), [])
        self.assertEqual(_of(events, "usage")[0]["duration_ms"], 12)
        # 已经产生过 error，非零退出码不再重复报错。
        self.assertEqual(provider.finalize(1, "boom", state), [])

    def test_error_during_execution_uses_errors_list(self):
        events, _ = _parse_lines([json.dumps({
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "errors": ["first", "second"],
        })])
        self.assertEqual(_of(events, "error"), [{"type": "error", "message": "first; second"}])

    def test_usage_omits_cost_for_unknown_basis_or_non_claude_model(self):
        unknown_basis = json.dumps({
            "type": "result",
            "subtype": "success",
            "result": "ok",
            "total_cost_usd": 1.0144,
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 200, "output_tokens": 50},
            "modelUsage": {"deepseek-v4-pro": {"canonicalModel": "deepseek-v4-pro", "costBasis": "unknown"}},
        })
        events, _ = _parse_lines([unknown_basis])
        self.assertNotIn("cost_usd", _of(events, "usage")[0])
        self.assertEqual(_of(events, "usage")[0]["input_tokens"], 300)

        non_claude = json.dumps({
            "type": "result",
            "subtype": "success",
            "result": "ok",
            "total_cost_usd": 0.5,
            "usage": {"input_tokens": 10, "output_tokens": 5},
            "model_usage_since_last_result": {"deepseek-flash": {"canonicalModel": "deepseek-flash"}},
        })
        events, _ = _parse_lines([non_claude])
        self.assertNotIn("cost_usd", _of(events, "usage")[0])


class FinalizeTests(unittest.TestCase):
    def test_success_returns_nothing(self):
        provider = ClaudeProvider()
        self.assertEqual(provider.finalize(0, "warning on stderr", provider.create_parse_state()), [])

    def test_non_zero_exit_uses_stderr_tail(self):
        provider = ClaudeProvider()
        stderr = "x" * 5000 + "No conversation found with session ID: abc"
        events = provider.finalize(1, stderr, provider.create_parse_state())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "error")
        self.assertTrue(events[0]["message"].endswith("No conversation found with session ID: abc"))
        self.assertLessEqual(len(events[0]["message"]), 2000)

    def test_non_zero_exit_without_stderr(self):
        provider = ClaudeProvider()
        events = provider.finalize(137, "", provider.create_parse_state())
        self.assertEqual(events[0]["type"], "error")
        self.assertIn("137", events[0]["message"])


    def test_dynamic_mcp_command_and_temp_file(self):
        provider = ClaudeProvider()
        self.assertTrue(provider.get_metadata()["supports_dynamic_mcp"])
        command = provider.build_command(
            {
                "prompt": "hi",
                "runtime_dir": "/data/workspaces/1/.tn_runtime/9",
                "mcp_servers": [
                    {
                        "name": "gat",
                        "transport": "http",
                        "url": "http://backend:8000/api/plugins/autotest/devices/3/mcp/",
                        "headers": {"Authorization": "Bearer secret-lease"},
                    }
                ],
            }
        )
        self.assertIn("--mcp-config", command["argv"])
        self.assertIn("/data/workspaces/1/.tn_runtime/9/mcp.json", command["argv"])
        self.assertIn("--strict-mcp-config", command["argv"])
        self.assertEqual(len(command["temp_files"]), 1)
        payload = json.loads(command["temp_files"][0]["content"])
        self.assertEqual(payload["mcpServers"]["gat"]["type"], "http")
        self.assertEqual(payload["mcpServers"]["gat"]["headers"]["Authorization"], "Bearer secret-lease")
        self.assertNotIn("--allowedTools", command["argv"])

    def test_plan_mode_with_dynamic_mcp_allows_readonly_and_mcp_tools(self):
        provider = ClaudeProvider()
        command = provider.build_command(
            {
                "prompt": "hi",
                "runtime_dir": "__TN_RUNTIME_DIR__",
                "options": {"permission_mode": "plan"},
                "mcp_servers": [
                    {
                        "name": "tasknexus",
                        "transport": "http",
                        "url": "http://wf.devops.gem.io/mcp",
                        "headers": {"Authorization": "Bearer tnpat_test"},
                    }
                ],
            }
        )
        self.assertNotIn("--permission-mode", command["argv"])
        self.assertIn("--strict-mcp-config", command["argv"])
        self.assertIn("--allowedTools", command["argv"])
        allowed_index = command["argv"].index("--allowedTools")
        self.assertEqual(command["argv"][allowed_index + 1], "Read,Glob,Grep,ToolSearch,mcp__tasknexus__*")
        self.assertIn("--disallowedTools", command["argv"])
        disallowed_index = command["argv"].index("--disallowedTools")
        self.assertEqual(command["argv"][disallowed_index + 1], ",".join(PLAN_MCP_DISALLOWED_TOOLS))

    def test_plan_mode_with_disable_tool_search_drops_tool_search(self):
        provider = ClaudeProvider()
        command = provider.build_command(
            {
                "prompt": "hi",
                "runtime_dir": "__TN_RUNTIME_DIR__",
                "options": {"permission_mode": "plan", "disable_tool_search": True},
                "mcp_servers": [
                    {
                        "name": "tasknexus",
                        "transport": "http",
                        "url": "http://wf.devops.gem.io/mcp",
                    }
                ],
            }
        )
        allowed_index = command["argv"].index("--allowedTools")
        self.assertEqual(command["argv"][allowed_index + 1], "Read,Glob,Grep,mcp__tasknexus__*")
        self.assertEqual(command["env"], {"ENABLE_TOOL_SEARCH": "false"})


class ListModelsTests(unittest.TestCase):
    def test_list_models_uses_anthropic_api_and_base_url(self):
        from unittest.mock import patch

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "data": [
                        {"id": "claude-sonnet-4-6"},
                        {"id": "claude-opus-4-6"},
                        {"id": "claude-sonnet-4-6"},
                    ]
                }).encode("utf-8")

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["timeout"] = timeout
            return FakeResponse()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            models = ClaudeProvider().list_models({
                "env": {
                    "ANTHROPIC_API_KEY": "sk-ant-test",
                    "ANTHROPIC_BASE_URL": "https://proxy.example.com/v1/",
                },
                "timeout_seconds": 9,
            })
        self.assertEqual(models, ["claude-sonnet-4-6", "claude-opus-4-6"])
        self.assertEqual(captured["url"], "https://proxy.example.com/v1/models")
        self.assertEqual(captured["headers"]["X-api-key"], "sk-ant-test")
        self.assertEqual(captured["headers"]["Anthropic-version"], "2023-06-01")
        self.assertEqual(captured["timeout"], 9)

    def test_list_models_raises_without_credentials(self):
        with self.assertRaises(ValueError):
            ClaudeProvider().list_models({"env": {}})

    def test_build_list_models_http_request_and_parse_response(self):
        provider = ClaudeProvider()
        spec = provider.build_list_models_http_request({
            "ANTHROPIC_AUTH_TOKEN": "tok-claude",
            "ANTHROPIC_BASE_URL": "https://proxy.example.com/v1/",
        })
        self.assertEqual(spec["url"], "https://proxy.example.com/v1/models")
        self.assertEqual(spec["headers"]["Authorization"], "Bearer tok-claude")
        self.assertEqual(spec["headers"]["anthropic-version"], "2023-06-01")
        models = provider.parse_models_http_response(
            json.dumps({"data": [{"id": "claude-sonnet-4-6"}, {"id": "claude-opus-4-6"}]})
        )
        self.assertEqual(models, ["claude-sonnet-4-6", "claude-opus-4-6"])
        self.assertEqual(provider.parse_models_http_response("not-json"), [])


class AuthTests(unittest.TestCase):
    def test_auth_commands_and_parsers(self):
        provider = ClaudeProvider()
        self.assertEqual(
            provider.build_auth_login_command("claude", {"account_type": "console"}),
            {"argv": ["claude", "auth", "login", "--console"], "use_pty": True, "flow": "browser_code"},
        )
        self.assertEqual(provider.build_auth_status_command("claude"), ["claude", "auth", "status", "--json"])
        self.assertEqual(provider.build_auth_logout_command("claude"), ["claude", "auth", "logout"])
        parsed = provider.parse_auth_output(
            "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true\nPaste code here if prompted > "
        )
        self.assertEqual(parsed["auth_url"], "https://claude.com/cai/oauth/authorize?code=true")
        self.assertTrue(parsed["needs_input"])
        status = provider.parse_auth_status(
            0,
            json.dumps({"loggedIn": True, "authMethod": "claudeai", "email": "claude@example.com"}),
            "",
        )
        self.assertTrue(status["logged_in"])
        self.assertEqual(status["account"], "claude@example.com")


class ModuleProviderTests(unittest.TestCase):
    def test_set_module_version_and_after_save(self):
        import importlib
        import sys
        import types
        from unittest import mock

        stored = {}

        class FakeRecord:
            def __init__(self, config):
                self.config = config

        class FakeManager:
            def filter(self, plugin_id):
                record = FakeRecord(dict(stored[plugin_id])) if plugin_id in stored else None
                return mock.Mock(first=lambda: record)

            def update_or_create(self, plugin_id, defaults):
                stored[plugin_id] = dict(defaults["config"])
                return FakeRecord(dict(stored[plugin_id])), True

        fake_models = types.ModuleType("plugin_system.models")
        fake_models.PluginGlobalConfig = types.SimpleNamespace(objects=FakeManager())
        fake_modules = mock.Mock()
        fake_modules.list_agents.return_value = [
            {"id": 1, "status": "ONLINE", "features": ["ai"]},
            {"id": 2, "status": "OFFLINE", "features": ["ai"]},
        ]
        fake_services = types.ModuleType("plugin_system.sdk.services")
        fake_services.get_service = lambda name: fake_modules if name == "client_agent.modules" else None

        patches = {
            "plugin_system.models": fake_models,
            "plugin_system.sdk.services": fake_services,
        }
        stubbed_base = "plugin_system.base" not in sys.modules
        if stubbed_base:
            class FakeHandler:
                def normalize_config(self, value):
                    return dict(value)

            fake_base = types.ModuleType("plugin_system.base")
            fake_base.PluginGlobalConfigHandler = FakeHandler
            fake_base.TaskNexusPlugin = object
            patches["plugin_system"] = types.ModuleType("plugin_system")
            patches["plugin_system.base"] = fake_base
            patches["plugin_system.sdk"] = types.ModuleType("plugin_system.sdk")

        module_name = f"{__package__}.plugin"
        try:
            with mock.patch.dict(sys.modules, patches):
                plugin_module = importlib.import_module(module_name)
                provider = plugin_module.ClaudeModuleProvider()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, "1.2.3"), "1.2.3")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": "1.2.3"})
                self.assertEqual(plugin_module.load_cli_version(), "1.2.3")
                fake_modules.list_agents.assert_called_once_with(feature="ai")
                fake_modules.trigger_sync.assert_called_once_with(1)

                fake_modules.trigger_sync.reset_mock()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, ""), "")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": ""})
                fake_modules.trigger_sync.assert_called_once_with(1)

                with self.assertRaises(ValueError):
                    provider.set_module_version("ai.unknown", "1.2.3")
                with self.assertRaises(ValueError):
                    provider.set_module_version(plugin_module.MODULE_ID, "bad version!")
        finally:
            if stubbed_base:
                sys.modules.pop(module_name, None)


if __name__ == "__main__":
    unittest.main()
