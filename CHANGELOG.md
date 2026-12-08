# Changelog

本项目的所有重要变更都记录在这里。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)。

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
