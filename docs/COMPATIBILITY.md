# 兼容性矩阵

本项目的原则是**只声明实测过的东西**。下面按当前版本（0.3.0）整理。

## 已实测

| 组件 | 版本/形态 | 状态 | 备注 |
|---|---|---|---|
| ChatGPT 桌面端内置 Codex | 0.174.0-alpha.17 | ✅ | `wire_api = "responses"` |
| Python | 3.9（macOS `/usr/bin/python3`）、3.11 | ✅ | 纯标准库 |
| Agnes `/v1/responses` | 纯文本请求 | ✅ | 直通路径 |
| Agnes `/v1/chat/completions` | 图片理解（一次性、无工具） | ✅ | `prepass` 默认路径 |
| Agnes `/v1/responses` | 带图片请求（描述已注入为文本） | ✅ | 图片前置后原生直连 |
| macOS | launchd + `.app` 登录项 | ✅ | 部分环境 launchd 报 rc=5，`.app` 兜底 |

## 理论兼容、未实测

| 上游类型 | 预期表现 | 可能需要调整 |
|---|---|---|
| 只实现 Chat Completions 的端点 | 无图请求也会走直通 `/v1/responses`，可能 404 | 把 `rewrite_request()` 的 `chat_mode` 改为强制 `True` |
| 原生完整支持 Responses API 的端点 | 直接用上游 `base_url` 更好，不需要本桥 | — |
| 工具类型白名单更严的端点 | 未知工具类型报 400 | `SUPPORTED_TOOL_TYPES` / `TOOL_TYPE_RENAMES` |
| 不接受 `reasoning_content` 的 Chat 端点 | assistant 消息报 400 | `convert_to_chat()` 里去掉该字段 |
| 要求严格 SSE 事件顺序的客户端 | 续跑拼接两段流可能出现两个 `response.created` | 在 `_relay_stream()` 中过滤后续 created |

## 明确不支持

- 多供应商路由、虚拟 key、计费、管理面板（请用 LiteLLM）。
- 多租户/远程部署：代理只监听 `127.0.0.1`。
- 提升模型能力：协议桥不解决上下文超长后的计划复读、能力退化问题。

## 如何新增一个实测记录

1. 按 `README.md` 快速开始接上目标上游；
2. 跑 `python3 -m unittest discover -s tests -v`；
3. 分别验证：纯文本对话、带图片对话、工具调用、连续空回合；
4. 在此文件加一行，并附上游名称与版本；提交 PR。
