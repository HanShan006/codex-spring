# 故障排查

## 先看代理是否在跑

```bash
lsof -nP -iTCP:15721 -sTCP:LISTEN
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:15721/v1/models -H "Authorization: Bearer $KEY"
tail -f ~/.codex/agnes-proxy/proxy.err.log   # 或你启动时重定向的 stderr 日志
```

端口没监听 → 代理没启动；`HTTP 200` → 代理正常，问题在上游或 Codex 配置。

## 常见错误字段对照

| 报错关键词 | 触发字段 | 处理位置 |
|---|---|---|
| `tools.0.type: namespace` / `invalid tool type` | Codex 发来的 `{"type":"namespace",...}` | `flatten_tools()` 展平；`restore_namespace_calls()` 还原 |
| `ResponseInput` / `input.*.output must be string` | `function_call_output.output` 是对象数组 | `sanitize_input()` 的 `flatten_output()` |
| `tool_choice` 不允许 / no tools | 工具定义在 `input.additional_tools` | `sanitize_input()` 提取 + `rewrite_request()` 合并 |
| `107 validation errors` / `input_image` 不支持 | 消息里带图片 | `responses_input_has_image()` → `convert_to_chat()` 协议桥 |
| `validate_thinking_parts_role` / reasoning item 不允许 | 回传的 `reasoning` item | 直通路径剥离；桥接路径转 `reasoning_content` |
| `function_call` 缺 `id` / `status` | 上游对自己生成的工具调用要求严格 | `convert_to_chat()` 补字段 |
| 模型名 404 | Codex 内置模型名 | `map_model()` 映射为 `--model` |
| 20 万 token 不压缩、开始复读计划 | `models.json` 缺 `auto_compact_token_limit` | 补 `"auto_compact_token_limit": 120000`、`"effective_context_window_percent": 90`，重启 Codex |

## 429 / 重试风暴

日志出现 `429 -> global cooldown Xs` 是**正常行为**：代理已把上游限流消化，Codex 侧无感。
如果持续 429：

- 调大 `CODEX_SPRING_MIN_INTERVAL`（例如 `3.0`）；
- 调小 `CODEX_SPRING_MAX_CONCURRENT`（例如 `1`）；
- 检查上游套餐是否真的还有额度；
- 减小单轮请求体（切新会话、降低上下文占用）。

## 任务停住 / 列了计划不执行

日志中的三种关联网关：

```
[codex-spring] empty output response ...           # 空回合：已自动追加指令重发
[codex-spring] plan-only output ...                # 计划回合：已扣住 completed 并重发
[codex-spring] auto-continue / plan-continue ...   # 续跑请求已发出
```

如果看到 `auto_continue_failed` 或续跑后仍是空：上游连着 2 次没产出，代理合成 `response.failed`。
这时是模型能力/上游服务问题，不是协议桥问题。处方：把任务拆窄、切更贵的模型、开新会话。

`client disconnected mid-stream` 通常是你发新消息时 Codex 主动掐掉旧请求，属正常。

## 图片场景排查

设置 `CODEX_SPRING_DEBUG_LOG=/tmp/codex-spring-bridge.log` 后重启代理，日志会记录：

- `[chat-raw]` 上游原始 Chat SSE 分片；
- `[emit]` 转写后发给 Codex 的 Responses 事件；
- `[=== bridge start ===]` 每次桥接的请求体摘要。

**注意：dump 可能包含用户内容和工具参数，排查完立即删除，不要公开传播。**

## 安全边界

代理只监听 `127.0.0.1`，不会主动外传 API key（key 由 Codex 放在 Authorization 头里原样转发给上游）。
不要把它绑定到 `0.0.0.0`；需要远程访问请走 SSH 隧道。
