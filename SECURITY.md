# 安全策略

## 支持范围

代理只监听 `127.0.0.1`，默认不写任何日志到磁盘。请勿改成 `0.0.0.0`；需要远程访问时用 SSH 隧道。

## API key

- `experimental_bearer_token` 由 Codex 放在 `Authorization` 头里，代理原样转发给上游，不落盘、不写入响应；
- `config.example.toml` / `models.example.json` 只是模板，真实 key 只放在本机 `~/.codex/config.toml`（已在 `.gitignore` 中排除）；
- 开启 `CODEX_SPRING_DEBUG_LOG` 时，dump 可能包含用户内容、工具参数和请求头摘要。排查完请立即删除，**不要提交或公开发布 dump 文件**。

## 报告漏洞

请不要在公开 issue 中描述可被利用的细节。使用 GitHub 仓库的 Security Advisory「Report a vulnerability」 privately 报告；我们会先确认再公开。

## 供应链

零第三方依赖：仅使用 Python 标准库。CI 只跑 `py_compile` 和 `unittest`，不下载包。
