"""Claude Code CLI 适配器（只依赖标准库，契约见底座 docs/RUNTIME_CONTRACT.md 第 1 节）。

实测版本：Claude Code 2.1.228。

命令：
    claude -p --output-format stream-json --verbose --include-partial-messages
           [--model <m>] [--resume <session_id>] [--permission-mode <mode>] [extra_args...]
prompt 通过 stdin 传入（``-p`` 不带 prompt 参数时从 stdin 读取，已实测）。
"""

from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.request
from typing import Any

_ANSI_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_HTTPS_URL_PATTERN = re.compile(r"https://[^\s<>\"'`\x00-\x1f]+")

PROVIDER_KEY = "claude"
SERVICE_NAME = f"ai.provider.{PROVIDER_KEY}"
DISPLAY_NAME = "Claude Code"
DEFAULT_EXECUTABLE = "claude"
STDERR_TAIL_CHARS = 2000

PERMISSION_MODE_DEFAULT = "default"
PERMISSION_MODE_CHOICES = ("default", "acceptEdits", "plan", "bypassPermissions")
EFFORT_DEFAULT = "default"
EFFORT_CHOICES = ("default", "low", "medium", "high", "max")
PLAN_MCP_DISALLOWED_TOOLS = (
    "Edit",
    "Write",
    "NotebookEdit",
    "Bash",
    "Task",
    "CronCreate",
    "CronDelete",
    "CronList",
    "EnterWorktree",
    "ExitWorktree",
    "ListAgents",
    "ListMcpResourcesTool",
    "ReadMcpResourceDirTool",
    "ReadMcpResourceTool",
    "ReportFindings",
    "ScheduleWakeup",
    "SendMessage",
    "Skill",
    "TaskStop",
    "WebFetch",
    "WebSearch",
    "Workflow",
)

_METADATA: dict[str, Any] = {
    "provider": PROVIDER_KEY,
    "display_name": DISPLAY_NAME,
    "icon": "icon-[ri--claude-line]",
    "default_executable": DEFAULT_EXECUTABLE,
    "default_runner": "vpn",
    "supports_native_session": True,
    "supports_model_override": True,
    "supports_dynamic_mcp": True,
    "supported_presets": {
        "execution_mode": ["read_only", "workspace_edit", "auto"],
        "reasoning_effort": ["low", "medium", "high", "max"],
    },
    "suggested_models": ["sonnet", "opus", "fable"],
    "credential_fields": [
        {
            "key": "ANTHROPIC_API_KEY",
            "label": "API Key",
            "type": "secret",
            "placeholder": "sk-ant-...",
            "description": "留空则使用 Runner HOME 中的 CLI 登录态。",
        },
        {
            "key": "ANTHROPIC_AUTH_TOKEN",
            "label": "Auth Token",
            "type": "secret",
            "placeholder": "兼容网关或中转鉴权令牌",
            "description": "部分兼容网关或中转服务使用的鉴权令牌，留空不注入。",
        },
        {
            "key": "ANTHROPIC_BASE_URL",
            "label": "API Base URL",
            "type": "url",
            "placeholder": "https://api.anthropic.com",
            "description": "自定义中转或兼容网关地址；留空使用官方默认地址。",
        },
    ],
    "secret_env_keys": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"],
    "auth": {
        "modes": ["api_key", "browser_oauth"],
        "default_mode": "api_key",
        "browser_login": {
            "supported": True,
            "flow": "browser_code",
            "label": "Anthropic 账号浏览器登录",
            "description": "在 Runner 容器中运行 claude auth login，打开浏览器完成登录后将页面返回的授权码粘贴回填。",
            "input_placeholder": "粘贴浏览器返回的授权码（Code）",
            "supports_status": True,
            "supports_logout": True,
            "options": [
                {
                    "key": "account_type",
                    "label": "账号类型",
                    "type": "select",
                    "default": "claudeai",
                    "choices": [
                        {"value": "claudeai", "label": "Claude 订阅账号（--claudeai）"},
                        {"value": "console", "label": "Anthropic Console API 计费（--console）"},
                    ],
                    "description": "选择使用 Claude 订阅额度还是 Console 按量计费登录。",
                },
            ],
        },
    },
    "option_fields": [
        {
            "key": "permission_mode",
            "label": "权限模式",
            "type": "select",
            "scope": "runtime",
            "choices": [
                {"value": "default", "label": "默认（需要确认的工具会被拒绝）"},
                {"value": "acceptEdits", "label": "自动接受文件编辑"},
                {"value": "plan", "label": "只做规划，不修改文件"},
                {"value": "bypassPermissions", "label": "跳过所有权限确认（危险）"},
            ],
            "default": PERMISSION_MODE_DEFAULT,
            "dangerous_values": ["bypassPermissions"],
            "description": (
                "对应 --permission-mode，选「默认」时不传该参数。非交互模式无法弹出确认，"
                "默认模式下需要确认的工具（如 Bash、写文件）会被直接拒绝；"
                "bypassPermissions 会让 Agent 不经确认执行任意命令、修改任意文件，只应在隔离的 Runner 中使用。"
            ),
        },
        {
            "key": "effort",
            "label": "推理强度",
            "type": "select",
            "scope": "runtime",
            "choices": [
                {"value": "default", "label": "默认"},
                {"value": "low", "label": "低（low）"},
                {"value": "medium", "label": "中（medium）"},
                {"value": "high", "label": "高（high）"},
                {"value": "max", "label": "最高（max）"},
            ],
            "default": EFFORT_DEFAULT,
            "dangerous_values": [],
            "description": "对应 --effort，选「默认」时不传该参数。",
        },
        {
            "key": "disable_tool_search",
            "label": "禁用工具延迟加载",
            "type": "bool",
            "scope": "runtime",
            "default": False,
            "dangerous_values": [],
            "description": "开启后注入 ENABLE_TOOL_SEARCH=false 并移除 ToolSearch，仅建议在已裁剪 MCP 工具白名单时启用。",
        },
        {
            "key": "disable_slash_commands",
            "label": "禁用 Slash 命令与内置技能",
            "type": "bool",
            "scope": "runtime",
            "default": False,
            "dangerous_values": [],
            "description": "对应 --disable-slash-commands，用于缩减自动化任务的首轮上下文开销。",
        },
    ],
}


def _tail(text: str, limit: int = STDERR_TAIL_CHARS) -> str:
    stripped = str(text or "").strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[-limit:]


def _string_list(value: Any, field_name: str) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_name} 必须是字符串列表。")
    return [str(item) for item in value]


def _stringify_tool_output(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") == "image":
                    parts.append("[image]")
                else:
                    parts.append(json.dumps(block, ensure_ascii=False))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


class ClaudeProvider:
    """无状态 Provider，解析状态保存在 ``create_parse_state()`` 返回的 dict 中。"""

    def get_metadata(self) -> dict:
        return copy.deepcopy(_METADATA)

    def resolve_presets(self, presets: dict) -> dict:
        resolved: dict[str, Any] = {}
        execution_mode = str(presets.get("execution_mode") or "").strip()
        mode_map = {
            "read_only": "plan",
            "workspace_edit": "acceptEdits",
            "auto": "bypassPermissions",
        }
        if execution_mode in mode_map:
            resolved["permission_mode"] = mode_map[execution_mode]
        reasoning_effort = str(presets.get("reasoning_effort") or "").strip()
        if reasoning_effort in ("low", "medium", "high", "max"):
            resolved["effort"] = reasoning_effort
        return resolved

    def create_parse_state(self) -> dict:
        return {
            "session_id": "",
            "error_emitted": False,
            "current_message_id": "",
            "streamed_message_ids": [],
            "partial_seen": False,
            "text_emitted": False,
            "pending_separator": False,
        }

    def build_version_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "--version"]

    def build_auth_login_command(self, executable: str, login_options: dict | None = None) -> dict:
        options = login_options if isinstance(login_options, dict) else {}
        account_type = str(options.get("account_type") or "claudeai").strip()
        if account_type not in ("claudeai", "console"):
            raise ValueError(f"不支持的 Claude 登录账号类型：{account_type}")
        flag = "--console" if account_type == "console" else "--claudeai"
        return {
            "argv": [str(executable or DEFAULT_EXECUTABLE), "auth", "login", flag],
            "use_pty": True,
            "flow": "browser_code",
        }

    def parse_auth_output(self, output: str) -> dict:
        cleaned = _ANSI_PATTERN.sub("", str(output or ""))
        auth_url = ""
        for match in _HTTPS_URL_PATTERN.finditer(cleaned):
            candidate = match.group(0).rstrip(".,;:!?)]}'\"")
            if "claude.com" in candidate or "anthropic.com" in candidate or not auth_url:
                auth_url = candidate
                if "claude.com" in candidate or "anthropic.com" in candidate:
                    break
        lowered = cleaned.lower()
        needs_input = "paste code" in lowered or "enter code" in lowered or bool(auth_url)
        return {
            "auth_url": auth_url,
            "user_code": "",
            "needs_input": needs_input,
            "input_prompt": "在浏览器完成授权后，将页面显示的授权码粘贴到下方并提交。",
            "hint": "",
        }

    def build_auth_status_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "auth", "status", "--json"]

    def parse_auth_status(self, return_code: int, stdout: str, stderr: str) -> dict:
        cleaned = _ANSI_PATTERN.sub("", str(stdout or "")).strip()
        try:
            payload = json.loads(cleaned) if cleaned else {}
        except ValueError:
            payload = {}
        if isinstance(payload, dict) and payload:
            logged_in = bool(payload.get("loggedIn"))
            account = str(payload.get("email") or payload.get("orgName") or "").strip()
            raw_method = str(payload.get("authMethod") or ("browser_oauth" if logged_in else "none"))
            auth_method = "api_key" if "api" in raw_method.lower() else ("browser_oauth" if logged_in else "none")
            return {
                "logged_in": logged_in,
                "auth_method": auth_method,
                "account": account,
                "detail": str(payload.get("subscriptionType") or raw_method),
                "error": "",
            }
        detail = _ANSI_PATTERN.sub("", f"{stdout or ''}\n{stderr or ''}").strip()[:300]
        return {
            "logged_in": return_code == 0,
            "auth_method": "browser_oauth" if return_code == 0 else "none",
            "account": "",
            "detail": detail,
            "error": "",
        }

    def build_auth_logout_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "auth", "logout"]

    def build_list_models_http_request(self, env: dict[str, str]) -> dict[str, Any]:
        api_key = str(env.get("ANTHROPIC_API_KEY") or "").strip()
        auth_token = str(env.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
        if not api_key and not auth_token:
            raise ValueError("未配置 ANTHROPIC_API_KEY 或 ANTHROPIC_AUTH_TOKEN，无法从 Claude 接口拉取模型列表。")
        base_url = str(env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").strip().rstrip("/")
        url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
        headers = {
            "Accept": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if api_key:
            headers["x-api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {auth_token}"
        return {
            "url": url,
            "headers": headers,
            "timeout_seconds": 15,
        }

    def parse_models_http_response(self, body: str) -> list[str]:
        try:
            payload = json.loads(body)
        except ValueError:
            return []
        items = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return []
        models: list[str] = []
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]).strip())
            elif isinstance(item, str) and item.strip():
                models.append(item.strip())
        return list(dict.fromkeys(models))

    def list_models(self, request: dict) -> list[str]:
        env = request.get("env") if isinstance(request.get("env"), dict) else {}
        spec = self.build_list_models_http_request(env)
        timeout = float(request.get("timeout_seconds") or spec["timeout_seconds"])
        proxy_url = str(request.get("proxy_url") or "").strip()
        http_request = urllib.request.Request(spec["url"], headers=spec["headers"], method="GET")
        open_request = (
            urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})).open
            if proxy_url
            else urllib.request.urlopen
        )
        try:
            with open_request(http_request, timeout=timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"拉取 Claude 模型列表失败（HTTP {exc.code}）。") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"拉取 Claude 模型列表失败：{exc}") from exc
        return self.parse_models_http_response(body)

    def build_command(self, request: dict) -> dict:
        prompt = str(request.get("prompt") or "")
        executable = str(request.get("executable") or "").strip() or DEFAULT_EXECUTABLE
        model = str(request.get("model") or "").strip()
        session_id = str(request.get("native_session_id") or "").strip()
        extra_args = _string_list(request.get("extra_args"), "extra_args")
        options = request.get("options") or {}
        if not isinstance(options, dict):
            raise ValueError("options 必须是对象。")

        permission_mode = str(options.get("permission_mode") or PERMISSION_MODE_DEFAULT).strip()
        if permission_mode not in PERMISSION_MODE_CHOICES:
            raise ValueError(f"不支持的 Claude 权限模式：{permission_mode}")
        effort = str(options.get("effort") or EFFORT_DEFAULT).strip()
        if effort not in EFFORT_CHOICES:
            raise ValueError(f"不支持的 Claude 推理强度：{effort}")
        disable_tool_search = bool(options.get("disable_tool_search"))
        disable_slash_commands = bool(options.get("disable_slash_commands"))

        argv = [
            executable,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
        ]
        if model:
            argv += ["--model", model]
        if session_id:
            argv += ["--resume", session_id]
        if effort != EFFORT_DEFAULT:
            argv += ["--effort", effort]
        if disable_slash_commands:
            argv.append("--disable-slash-commands")
        mcp_servers = request.get("mcp_servers") or []
        plan_with_mcp = permission_mode == "plan" and bool(mcp_servers)
        if permission_mode != PERMISSION_MODE_DEFAULT and not plan_with_mcp:
            argv += ["--permission-mode", permission_mode]
        temp_files: list[dict[str, str]] = []
        if mcp_servers:
            runtime_dir = str(request.get("runtime_dir") or "").strip().rstrip("/")
            if not runtime_dir:
                raise ValueError("挂载动态 MCP 时缺少 runtime_dir。")
            mcp_payload: dict[str, Any] = {}
            for server in mcp_servers:
                entry: dict[str, Any] = {"type": "http", "url": str(server["url"])}
                headers = server.get("headers") or {}
                if headers:
                    entry["headers"] = {str(k): str(v) for k, v in headers.items()}
                mcp_payload[str(server["name"])] = entry
            temp_files.append(
                {
                    "rel_path": "mcp.json",
                    "content": json.dumps({"mcpServers": mcp_payload}, ensure_ascii=False),
                    "mode": "0600",
                }
            )
            argv += ["--mcp-config", f"{runtime_dir}/mcp.json", "--strict-mcp-config"]
            if plan_with_mcp:
                builtin_allowed = ["Read", "Glob", "Grep"]
                if not disable_tool_search:
                    builtin_allowed.append("ToolSearch")
                allowed_tools = builtin_allowed + [
                    f"mcp__{str(server['name'])}__*" for server in mcp_servers
                ]
                argv += [
                    "--allowedTools",
                    ",".join(allowed_tools),
                    "--disallowedTools",
                    ",".join(PLAN_MCP_DISALLOWED_TOOLS),
                ]
        argv += extra_args
        result: dict[str, Any] = {"argv": argv, "stdin": prompt}
        if temp_files:
            result["temp_files"] = temp_files
        if disable_tool_search:
            result["env"] = {"ENABLE_TOOL_SEARCH": "false"}
        return result

    # ------------------------------------------------------------------ parse

    def parse_stdout_line(self, line: str, state: dict) -> list[dict]:
        try:
            text = str(line or "").strip()
            if not text:
                return []
            payload = json.loads(text)
        except (TypeError, ValueError):
            return []
        if not isinstance(payload, dict):
            return []
        try:
            return self._dispatch(payload, state)
        except Exception:  # noqa: BLE001 - 契约要求无法解析的行返回 []
            return []

    def finalize(self, return_code: int, stderr_text: str, state: dict) -> list[dict]:
        if return_code == 0 or state.get("error_emitted"):
            return []
        message = _tail(stderr_text) or f"{DISPLAY_NAME} 进程异常退出（退出码 {return_code}）。"
        state["error_emitted"] = True
        return [{"type": "error", "message": message}]

    # --------------------------------------------------------------- helpers

    def _dispatch(self, payload: dict, state: dict) -> list[dict]:
        event_type = payload.get("type")
        if event_type == "system":
            if payload.get("subtype") == "init":
                return self._session_event(payload.get("session_id"), state)
            return []
        if event_type == "stream_event":
            return self._handle_stream_event(payload, state)
        if event_type == "assistant":
            return self._handle_assistant(payload, state)
        if event_type == "user":
            return self._handle_user(payload)
        if event_type == "result":
            return self._handle_result(payload, state)
        return []

    @staticmethod
    def _session_event(session_id: Any, state: dict) -> list[dict]:
        value = str(session_id or "").strip()
        if not value or state.get("session_id"):
            return []
        state["session_id"] = value
        return [{"type": "session", "native_session_id": value}]

    @staticmethod
    def _mark_streamed(state: dict) -> None:
        state["partial_seen"] = True
        message_id = state.get("current_message_id") or ""
        streamed = state.setdefault("streamed_message_ids", [])
        if message_id and message_id not in streamed:
            streamed.append(message_id)

    @staticmethod
    def _text_delta(text: str, state: dict) -> dict:
        if state.get("pending_separator"):
            state["pending_separator"] = False
            text = "\n\n" + text
        state["text_emitted"] = True
        return {"type": "delta", "text": text}

    def _handle_stream_event(self, payload: dict, state: dict) -> list[dict]:
        event = payload.get("event")
        if not isinstance(event, dict):
            return []
        # 子 Agent（Task 工具）的流式输出带 parent_tool_use_id，不混入主回复。
        if payload.get("parent_tool_use_id"):
            return []
        kind = event.get("type")
        if kind == "message_start":
            message = event.get("message") or {}
            state["current_message_id"] = str(message.get("id") or "")
            return []
        if kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "text" and state.get("text_emitted"):
                state["pending_separator"] = True
            return []
        if kind != "content_block_delta":
            return []
        delta = event.get("delta") or {}
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            self._mark_streamed(state)
            text = str(delta.get("text") or "")
            return [self._text_delta(text, state)] if text else []
        if delta_type == "thinking_delta":
            self._mark_streamed(state)
            thinking = str(delta.get("thinking") or "")
            return [{"type": "thought", "text": thinking}] if thinking else []
        return []

    def _handle_assistant(self, payload: dict, state: dict) -> list[dict]:
        message = payload.get("message")
        if not isinstance(message, dict):
            return []
        content = message.get("content")
        if not isinstance(content, list):
            return []
        is_subagent = bool(payload.get("parent_tool_use_id"))
        message_id = str(message.get("id") or "")
        if message_id:
            already_streamed = message_id in (state.get("streamed_message_ids") or [])
        else:
            already_streamed = bool(state.get("partial_seen"))

        events: list[dict] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = str(block.get("type") or "")
            if block_type == "text":
                text = str(block.get("text") or "")
                if text and not already_streamed and not is_subagent:
                    if state.get("text_emitted"):
                        state["pending_separator"] = True
                    events.append(self._text_delta(text, state))
            elif block_type == "thinking":
                thinking = str(block.get("thinking") or "")
                if thinking and not already_streamed and not is_subagent:
                    events.append({"type": "thought", "text": thinking})
            elif block_type in ("tool_use", "server_tool_use", "mcp_tool_use"):
                events.append(
                    {
                        "type": "tool_call",
                        "id": str(block.get("id") or ""),
                        "name": str(block.get("name") or block_type),
                        "input": block.get("input") if block.get("input") is not None else {},
                    }
                )
            elif block_type.endswith("_tool_result"):
                events.append(self._tool_result_event(block))
        return events

    def _handle_user(self, payload: dict) -> list[dict]:
        message = payload.get("message")
        if not isinstance(message, dict):
            return []
        content = message.get("content")
        if not isinstance(content, list):
            return []
        events: list[dict] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                events.append(self._tool_result_event(block))
        return events

    @staticmethod
    def _tool_result_event(block: dict) -> dict:
        return {
            "type": "tool_result",
            "id": str(block.get("tool_use_id") or block.get("id") or ""),
            "output": _stringify_tool_output(block.get("content")),
            "is_error": bool(block.get("is_error")),
        }

    def _handle_result(self, payload: dict, state: dict) -> list[dict]:
        events = self._session_event(payload.get("session_id"), state)
        subtype = str(payload.get("subtype") or "")
        is_error = bool(payload.get("is_error")) or subtype.startswith("error")
        result_text = payload.get("result")
        if is_error:
            message = ""
            if isinstance(result_text, str) and result_text.strip():
                message = result_text.strip()
            else:
                errors = payload.get("errors")
                if isinstance(errors, list) and errors:
                    message = "; ".join(str(item) for item in errors)
            if not message:
                message = f"{DISPLAY_NAME} 运行失败（{subtype or 'error'}）。"
            state["error_emitted"] = True
            events.append({"type": "error", "message": message})
        elif isinstance(result_text, str):
            events.append({"type": "message", "text": result_text})

        usage_event = self._usage_event(payload)
        if usage_event:
            events.append(usage_event)
        return events

    @staticmethod
    def _has_untrusted_cost(payload: dict) -> bool:
        for key in ("modelUsage", "model_usage_since_last_result"):
            model_usage = payload.get(key)
            if not isinstance(model_usage, dict):
                continue
            for model_name, entry in model_usage.items():
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("costBasis") or "").strip().lower() == "unknown":
                    return True
                canonical = str(entry.get("canonicalModel") or model_name or "").strip().lower()
                if canonical and not canonical.startswith("claude"):
                    return True
        return False

    @staticmethod
    def _usage_event(payload: dict) -> dict | None:
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        event: dict[str, Any] = {}
        input_tokens = _int_or_none(usage.get("input_tokens"))
        cache_creation = _int_or_none(usage.get("cache_creation_input_tokens"))
        cache_read = _int_or_none(usage.get("cache_read_input_tokens"))
        output_tokens = _int_or_none(usage.get("output_tokens"))
        if input_tokens is not None or cache_creation is not None or cache_read is not None:
            event["input_tokens"] = (input_tokens or 0) + (cache_creation or 0) + (cache_read or 0)
        if output_tokens is not None:
            event["output_tokens"] = output_tokens
        if cache_read is not None:
            event["cache_read_tokens"] = cache_read
        cost = payload.get("total_cost_usd")
        if (
            isinstance(cost, (int, float))
            and not isinstance(cost, bool)
            and not ClaudeProvider._has_untrusted_cost(payload)
        ):
            event["cost_usd"] = float(cost)
        duration = _int_or_none(payload.get("duration_ms"))
        if duration is not None:
            event["duration_ms"] = duration
        if not event:
            return None
        return {"type": "usage", **event}
