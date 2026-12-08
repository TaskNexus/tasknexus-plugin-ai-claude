# Claude Code 输出录制

以下文件是 Claude Code 2.1.228 的真实 stdout（Windows 开发机，空目录作为 cwd，prompt 通过 stdin 传入，默认权限模式，默认模型）：

| 文件 | 命令 | stdin |
| :-- | :-- | :-- |
| `first_turn.jsonl` | `claude -p --output-format stream-json --verbose --include-partial-messages` | `Reply with exactly: OK` |
| `resume.jsonl` | 同上 + `--resume 34948303-c2ba-42ac-9fb5-72fe9733e4bd` | `What exact text did I ask you to reply with last time? Answer in under 8 words.` |
| `tool_call.jsonl` | 同 `first_turn.jsonl`（新会话） | `Use the Glob tool with pattern * to list files in the current directory, then reply DONE.` |

三次运行退出码均为 0，stderr 为空。

脱敏：thinking 块的 `signature` 替换为 `<REDACTED_SIGNATURE>`；其余内容（含 `cwd` 路径、会话 ID、消息 ID）保持原样，未发现密钥、邮箱或账户 ID。

在 Runner（Linux）中升级 CLI 后，建议用相同 prompt 重新录制并替换这些文件。
