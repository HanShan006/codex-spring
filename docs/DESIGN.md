# 设计说明

## 目标与非目标

**目标**：让 ChatGPT 桌面端内置的 Codex（固定 SDK、只能改 `base_url`）稳定对接一个 OpenAI 兼容上游，且不需要常驻服务、数据库或第三方依赖。

**非目标**：多供应商路由、虚拟 key、用量计费、管理面板。这些是 LiteLLM 的领域。

## 数据面

```
Codex ──Responses /v1/responses──▶ spring_proxy ──原生直连──▶ 上游 /v1/responses
                                      │
                                      └──有图片──▶ /v1/chat/completions（一次性理解）
                                                     │
                                                     └──图片描述以文本注入，回到上面的直连
```

核心原则：**图片理解是一次性的旁路调用，工具调用和流式响应永远走原生 Responses**。这避免了把整条会话切到 Chat 协议带来的工具还原、reasoning 膨胀与 SSE 转写脆弱性。

### 请求改写（`rewrite_request`）

1. 模型名映射：未命中 `--model` 的名字统一替换；
2. `namespace` 工具展平为 `ns__sub` function，记录 `ns_map` 供响应侧还原；
3. `input.additional_tools` 提取合并到顶层 `tools`；
4. `function_call_output.output` 数组 → 字符串；
5. `message.content` 数组 → 字符串；
6. 剥离上游不接受的类型（如 reasoning item）；
7. 注入轻量「回合规则」，从源头减少空输出。

### 图片前置理解（`prepass_images`，默认）

上游 `/v1/responses` 不接收图片，但 `/v1/chat/completions` 接收。旧方案把整条会话切到 Chat，再把 Chat SSE 实时转写回 Responses——这条链路上工具要展平/还原、reasoning 会膨胀、图片每轮重传，长任务里频繁出现"我只说不做"就收工。

新方案只把**图片本身**抽出来做旁路理解：

1. 检测到 `input_image`，把图片 + 一条客观描述提示词发给 `/v1/chat/completions`（**不带任何工具**，stream=false）；
2. 返回的文字描述以 `[图片 N 内容]` 注入原消息的文本 part；
3. 图片 part 随之消失，整条请求回归 `/v1/responses` 原生直连；
4. 按图片 URL 指纹缓存描述（LRU 64），多轮对话里同一张图不重复理解；
5. 理解失败写入占位符，保证主流程继续。

由于工具调用和 SSE 全程原生，命名空间还原、reasoning 膨胀、承诺复读这些桥接副作用一并消失。

### 旧协议桥（`convert_to_chat` + `_bridge_chat`，可回滚）

设 `CODEX_SPRING_IMAGE_MODE=bridge` 可切回旧方案：整条会话转 Chat，`input_image`→`image_url`、工具历史→`tool_calls`/`role:tool`、Chat SSE 实时转 Responses 事件。保留作为兼容性兜底，默认不再使用。

### 可靠性层

- **限速**：上游请求最小间隔 + 并发上限；429 触发全局冷却，避免并发重试风暴；
- **退避**：优先 `Retry-After`（秒数或 HTTP-date 双格式），否则指数退避 + 随机抖动；
- **错误规范化**：上游流没有 `response.completed` 时合成 `response.failed`；
- **回合续跑**：产出检测（空白 delta 不算产出）+ holdback；空回合、「只写计划不执行」回合、「我先定位/继续/收到」短承诺回合都在代理层追加指令重发，最多 2 次，Codex 不消耗自己的回合预算。

## 为什么不用现成网关

LiteLLM 的 Responses→Chat 桥思路有借鉴价值（429 cooldown、错误规范化也是从它那里学来的），但它面向服务端多租户场景：Rust core、Python SDK、数据库、Redis、Dashboard。对「一个开发者 + 一台 Mac + 一个上游」来说太重。codex-spring 只做桌面端那一个窄问题，所以能保持单文件、可审计、可随手改。

## 扩展指南

换上游报 400 时：

1. 用 `CODEX_SPRING_DEBUG_LOG` 打开 dump，看上游accepted/rejected 的字段；
2. 属于请求形态问题 → 改 `sanitize_input()` / `rewrite_request()`；
3. 属于图片问题 → 改 `prepass_images()` / `VISION_PROMPT`；reasoning 问题 → 改 `sanitize_input()`；旧桥问题 → 改 `convert_to_chat()`；
4. 属于工具类型问题 → 改 `SUPPORTED_TOOL_TYPES` / `TOOL_TYPE_RENAMES` / `restore_namespace_calls()`；
5. 在 `tests/test_spring_proxy.py` 加一条回归测试再提交 PR。
