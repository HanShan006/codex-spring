# 贡献指南

谢谢你想让 codex-spring 兼容更多上游。这里没有复杂的项目结构：所有逻辑都在 `spring_proxy.py`，测试在 `tests/`。

## 开发环境

只需要 Python 3.8+，不需要安装任何依赖：

```bash
git clone https://github.com/yourname/codex-spring.git
cd codex-spring
python3 -m unittest discover -s tests -v
python3 -m py_compile spring_proxy.py
```

## 提交 Bug

开 issue 时请提供：

1. 报错原文（上游返回的 JSON / Codex 的错误提示）；
2. 触发场景：有无图片、有无工具调用、代码块还是纯对话；
3. 复现用的请求体**脱敏后**的字段结构（不要贴 API key、用户隐私内容）；
4. 代理日志关键词（`[codex-spring] ...`）。

如果开了 `CODEX_SPRING_DEBUG_LOG`，dump 里可能有敏感内容，请只贴关键字段。

## 提交 PR

- 一个 PR 只做一件事：一个新上游的兼容字段、一个 bug 修复、一项文档改进；
- 改协议逻辑必须补一条离线单测（`tests/test_spring_proxy.py`）；
- 保持零第三方依赖；
- 不要把真实 API key、内部域名、个人路径写进代码或示例；
- 中文或英文都可以，说明「现象 → 根因 → 改法」即可。

## 新增上游支持

多半只需要动这几处：

| 位置 | 什么时候改 |
|---|---|
| `SUPPORTED_TOOL_TYPES` / `TOOL_TYPE_RENAMES` | 上游工具类型白名单不同 |
| `sanitize_input()` | 上游对 input item 形态敏感 |
| `rewrite_request()` | 模型名、tool_choice 处理不同 |
| `convert_to_chat()` | 图片/reasoning 的 Chat 表达不同 |
| `restore_namespace_calls()` | 工具调用还原格式不同 |

详见 [docs/DESIGN.md](docs/DESIGN.md)。

## 行为准则

友善、就事论事。不刷量、不刷评、不做违反上游服务条款的事。
