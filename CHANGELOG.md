# Changelog

本项目的所有重要变更都记录在这里。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)。

## [0.4.4] - 2026-12-11

### Fixed
- **namespace/MCP 工具调用卡死（严重）**：Codex 桌面端浏览器/插件类工具走 `type:"namespace"` 展平通道。此前代理还原时把 function_call item 的 `type` 改成 `namespace`、并把 `response.function_call_arguments.done` 事件改名为 `namespace_call_arguments.done`。Codex 桌面端实际要求保持标准 function_call 形态、靠 item 上的 `namespace` 字段（非空）派发，并监听标准 `.done` 事件收尾——改名导致工具调用悬空，表现为"输出一句'初始化浏览器环境'就停住"。真实流量诊断日志 + Codex.app 二进制反求 + OpenAI 官方文档三方确认。现在只注入 `namespace`/`tool_name` 字段，不改 type、不改事件名；bridge 合成同步。

## [0.4.3] - 2026-12-10

### Fixed
- **图片描述缓存改为内容哈希**：此前按 URL 字符串做指纹，同一张图换成另一个路径/URL（或 base64 变体）会重复调用视觉接口。现在 data URI 解码后按原始字节、本地文件按文件内容、`http(s)` URL 按下载内容计算 SHA-256 指纹（上限 12MB），跨形态命中同一缓存。
- **视觉转写失败不再写死结论**：原先失败塞入 `[图片内容无法解析]` 并写入缓存，模型按"[图片规则]"重新截图后仍命中同一失败缓存、陷入死循环。现在改为可执行提示「[未读到图] …请重新调用 view_image」，且**失败不写入缓存**，下次取图可正常重试。

## [0.4.2] - 2026-12-10

### Fixed
- **推理链回传（重大能力修复）**：直连路径此前无条件剥离 `reasoning` item，导致 Codex 每轮工具调用后丢失自己的推理状态——OpenAI 官方文档与行业实测一致表明这会"静默降智"（忘记调用前的计划、重复/错误调用工具、多轮效果随轮数下降）。现在 `/v1/responses` 直连路径**原样回传 reasoning**（含 `encrypted_content`、`content`、`id`、`summary`），仅剥掉无关的私有字段 `internal_chat_message_metadata_passthrough`。已实测 Agnes 上游接受该形态并返回 200。
- 回退开关 `CODEX_SPRING_DROP_REASONING=1` 可恢复旧的丢弃行为；bridge 模式因转成 thinking part 会触发 role 校验 400，仍保持丢弃。

## [0.4.1] - 2026-12-09

### Fixed
- **Codex 桌面端截屏图片丢失**：截屏以 `function_call_output.output` 数组形态返回 `input_image`（data URL），此前只扫描 `message.content`，导致截图被清洗逻辑降级成 `[image omitted]`，模型完全看不到画面、被迫写像素脚本盲判。现在 `prepass_images` 同样处理工具输出里的图片：先视觉转写、按指纹缓存，再把描述与防脑补条款注入回该条工具输出文本。

## [0.4.0] - 2026-12-09

### Changed
- **图片处理架构重构**：默认 `prepass` —— 有图时先用 `/v1/chat/completions` 做一次性图片理解（只发图片 + 描述提示词、不带工具），把描述以文本注入原请求，随后全程走原生 `/v1/responses` 直连。工具调用与 SSE 不再经过 Chat 桥，从根上消除长任务「只承诺不执行」的退化。旧整会话协议桥保留，`CODEX_SPRING_IMAGE_MODE=bridge` 可回滚。
- 图片描述按 URL 指纹 LRU 缓存（64 条），多轮对话不重复理解同一张图；理解失败写占位符，主流程继续。
- 短承诺句自动续跑：识别「我先定位／继续／收到，我继续」以及「复述需求 + 我会先按…验证」这类零工具过渡回合，追加执行指令重发。

### Added
- `CODEX_SPRING_PROXY` 配置项：指定上游网络出口代理，规避部分内置代理的 TLS 握手 EOF。
- README / DESIGN / TROUBLESHOOTING / COMPATIBILITY 同步新架构。

## [Unreleased]

### Added
- `--version` 命令行参数与 `__version__` 常量。
- 兼容性矩阵、发布清单、行为准则、issue 入口链接配置、`.editorconfig`。
- 更多协议回归测试：`rewrite_request` 工具合并、图片协议切换、namespace 还原、reasoning_content 保链、续跑耗尽兜底。

### Changed
- README 接入真实 CI 徽章与仓库地址；CI 增加 Python 3.13、手动触发与并发取消。

## [0.3.0] - 2026-12-07

### Added
- **计划回合自动续跑**：识别「输出交接摘要/执行计划后零工具调用收工」的回合，追加立即执行指令重发，最多 2 次；第一段 `response.completed` 被扣住，第二段 item id 自动重编号。
- 8 个离线单测（协议清洗 + 续跑流模拟），CI 覆盖 Python 3.9–3.12。
- GitHub issue / PR 模板、贡献指南、安全策略、设计文档。

### Fixed
- 空回合续跑耗尽时不再误放行扣留事件。

## [0.2.0] - 2026-12-06

### Added
- 429/5xx 指数退避 + 随机抖动、Retry-After 秒数/HTTP-date 双格式解析、429 全局冷却（借鉴 LiteLLM cooldown）。
- 上游流缺 `response.completed` 时合成 `response.failed`。
- 空回合检测（strip 后判空）与自动续跑。

### Changed
- 调试 dump 默认关闭，需显式设置 `CODEX_SPRING_DEBUG_LOG`。

## [0.1.0] - 2026-12-05

### Added
- 首个公开版本：模型名映射、namespace 工具展平/还原、input 清洗、tool_choice 修正。
- 按请求动态协议桥：有图片走 Chat Completions 并实时转写回 Responses SSE。
- reasoning 回传保链、config/models 配置模板、MIT 许可。
