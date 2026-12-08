# 设计说明

## 目标与非目标

**目标**：让 ChatGPT 桌面端内置的 Codex（固定 SDK、只能改 `base_url`）稳定对接一个 OpenAI 兼容上游，且不需要常驻服务、数据库或第三方依赖。

**非目标**：多供应商路由、虚拟 key、用量计费、管理面板。这些是 LiteLLM 的领域。

## 数据面

```
Codex ──Responses /v1/responses──▶ spring_proxy ──▶ 上游
                                      │
                                      └──有图片──▶ /v1/chat/completions（实时 SSE 转写回 Responses）
```

### 请求改写（`rewrite_request`）

1. 模型名映射：未命中 `--model` 的名字统一替换；
2. `namespace` 工具展平为 `ns__sub` function，记录 `ns_map` 供响应侧还原；
3. `input.additional_tools` 提取合并到顶层 `tools`；
4. `function_call_output.output` 数组 → 字符串；
5. `message.content` 数组 → 字符串（直通模式图片替换为占位符）；
6. 剥离上游不接受的类型（如直通模式的 reasoning item）；
7. 注入轻量「回合规则」，从源头减少空输出。

### 协议桥（`convert_to_chat` + `_bridge_chat`）

上游的 `/v1/responses` 不接收图片，但 `/v1/chat/completions` 接收。代理按**单个请求**判断：
检测到 `input_image` 就走桥接：

- `input_image` → `image_url`；
- 工具历史 → `tool_calls` / `role: tool` 消息；
- reasoning item → assistant 消息的 `reasoning_content`（保住推理链）；
- Chat SSE 分片实时转成 Responses 事件（message / function_call / namespace / completed）。

无图片时直通 Responses，开销最小。

### 可靠性层

- **限速**：上游请求最小间隔 + 并发上限；429 触发全局冷却，避免并发重试风暴；
- **退避**：优先 `Retry-After`（秒数或 HTTP-date 双格式），否则指数退避 + 随机抖动；
- **错误规范化**：上游流没有 `response.completed` 时合成 `response.failed`；
- **回合续跑**：产出检测（空白 delta 不算产出）+ holdback；空回合与「只写计划不执行」回合都在代理层追加指令重发，最多 2 次，Codex 不消耗自己的回合预算。

## 为什么不用现成网关

LiteLLM 的 Responses→Chat 桥思路有借鉴价值（429 cooldown、错误规范化也是从它那里学来的），但它面向服务端多租户场景：Rust core、Python SDK、数据库、Redis、Dashboard。对「一个开发者 + 一台 Mac + 一个上游」来说太重。codex-spring 只做桌面端那一个窄问题，所以能保持单文件、可审计、可随手改。

## 扩展指南

换上游报 400 时：

1. 用 `CODEX_SPRING_DEBUG_LOG` 打开 dump，看上游accepted/rejected 的字段；
2. 属于请求形态问题 → 改 `sanitize_input()` / `rewrite_request()`；
3. 属于图片/reasoning 问题 → 改 `convert_to_chat()`；
4. 属于工具类型问题 → 改 `SUPPORTED_TOOL_TYPES` / `TOOL_TYPE_RENAMES` / `restore_namespace_calls()`；
5. 在 `tests/test_spring_proxy.py` 加一条回归测试再提交 PR。
