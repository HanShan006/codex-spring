# Changelog

本项目的所有重要变更都记录在这里。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)。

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
