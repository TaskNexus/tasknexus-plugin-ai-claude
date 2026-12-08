# tasknexus-plugin-ai-claude

TaskNexus AI 底座插件（`ai` 2.x）的 Claude Code 厂商插件。纯后端，没有前端工程，也没有数据库迁移。

- 插件 ID：`ai_claude`
- 服务名：`ai.provider.claude`（底座通过 `list_services("ai.provider.")` 发现）
- 契约：底座仓库 `docs/RUNTIME_CONTRACT.md` 第 1 节
- 实测版本：Claude Code 2.1.228

本插件只负责把一次运行请求翻译成命令行、把 CLI 的 stdout 翻译成底座事件；进程的启动、`cwd`、`HOME`、环境变量、超时与取消都由底座 / Runner 处理。

## 命令

```text
claude -p --output-format stream-json --verbose --include-partial-messages \
       [--model <模型>] [--resume <会话 ID>] [--permission-mode <模式>] [全局 extra_args...]
```

- prompt 通过 **stdin** 传入（`-p` 不带 prompt 参数时从 stdin 读取，已实测），因此以 `-` 开头的 prompt 和超长 prompt 都安全。
- `--verbose` 是 `stream-json` 输出的必需参数；`--include-partial-messages` 让正文和思考按增量输出。
- `--model` 只在请求带模型时传入，可用别名（`sonnet`、`opus`、`fable`）或完整模型名。
- 版本检测：`claude --version`。

事件映射：

| CLI 输出 | 底座事件 |
| :-- | :-- |
| `system` / `init` 的 `session_id` | `session` |
| `stream_event` → `content_block_delta` → `text_delta` | `delta` |
| `stream_event` → `content_block_delta` → `thinking_delta` | `thought` |
| `assistant` 消息里的 `tool_use` | `tool_call` |
| `user` 消息里的 `tool_result` | `tool_result` |
| `result` 的 `result` 字段 | `message`（Claude 只给出最后一段助手正文） |
| `result` 的 `usage` / `total_cost_usd` / `duration_ms` | `usage` |
| `result` 且 `is_error=true` 或 `subtype=error_*` | `error` |

已经通过 `stream_event` 输出过的消息，完整的 `assistant` 消息里的 text / thinking 不会再发一次；子 Agent（带 `parent_tool_use_id`）的正文不混入主回复。`usage.input_tokens` 是全部输入（`input_tokens + cache_creation_input_tokens + cache_read_input_tokens`），`cache_read_tokens` 是其中命中缓存的部分。

## 续聊

`supports_native_session = true`。首轮从 `system/init` 事件取 `session_id`，续聊时传 `--resume <session_id>`（已实测：续聊后 `session_id` 不变）。

Claude 按 `cwd` 保存会话（`~/.claude/projects/<cwd 转义>/<session_id>.jsonl`），所以续聊必须使用首轮相同的工作目录和 `HOME`；底座在首轮后锁定二者。会话 ID 不存在时 CLI 以非零退出码结束，stderr 的末尾会作为 `error` 返回。

## 选项与危险选项

| 选项 | 类型 | 默认 | 说明 |
| :-- | :-- | :-- | :-- |
| `permission_mode` | select | `default` | 对应 `--permission-mode`；选 `default` 时不传该参数（2.1.228 的 `--permission-mode` 没有 `default` 这个取值） |

- `default`：非交互模式无法弹出确认，需要确认的工具（Bash、写文件等）会被拒绝，只读工具（Read、Glob、Grep）可用。
- `acceptEdits`：自动接受文件编辑。
- `plan`：只做规划，不修改文件。
- `bypassPermissions`：**危险**。跳过所有权限确认，Agent 可以执行任意命令、修改任意文件。只能在全局配置中设置，项目级无法设置任何选项。Claude Code 拒绝以 root 身份使用该模式，Runner 以 `agent` 用户（uid 10001）运行 CLI，不受影响。

`extra_args` 只能在全局配置中设置，追加在上述参数之后，例如 `["--max-budget-usd", "2"]`。

## 凭证

`secret_env_keys`（项目级允许覆写的密钥）：`ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`。

不使用 API Key 时，进入 Runner 容器后以该 Agent 的 `HOME` 执行一次 `claude auth login`（或 `claude setup-token` 生成长期令牌），凭证保存在 `home_dir` 下，各 Agent 互相隔离。

## MCP 配置位置

底座不再管理 MCP。MCP 服务器在 Claude 自己的配置里设置：

- 用户级：`<home_dir>/.claude.json`（在 Runner 中以该 Agent 的 `HOME` 执行 `claude mcp add --scope user ...` 写入）。
- 项目级：工作目录下的 `.mcp.json`。

`home_dir` 默认是 `/data/home/<agent_id>`。

## 开发与测试

测试只依赖标准库，可以脱离宿主运行：

```bash
cd backend
python -m unittest tasknexus_ai_claude.tests -v
```

`backend/tasknexus_ai_claude/fixtures/` 下是真实 CLI 输出（录制方式见该目录的 `README.md`）。CLI 升级后应在 Runner 中重新录制并跑一遍测试。

打包：

```bash
python ops/plugins/build_plugin.py tasknexus-plugin-ai-claude --strict-imports
```
