# 控制台实现细节

使用与启动请先看上层 [`desktop/README.md`](../README.md)。这里记录 `proxy_ui/` 内部的实现约定，供二次开发参考。

## 两种宿主，一套前端

`web/` 是纯静态前端，只通过 `window.CodexSpring.call(method, params)` 调用后端，不依赖具体宿主。目前有两个实现：

- **浏览器模式（默认）**：`http_host.py` 在 `127.0.0.1:15722` 提供静态页面与 `POST /api/call`，`bridge.js` 用 `fetch` 转发到 `ConsoleService.call()`。
- **pywebview 模式（可选）**：`main.py` 把 `ConsoleService` 暴露成 `window.pywebview.api.call`，`bridge.js` 优先走它。

后续 SwiftUI WKWebView 版只需注入同名 `call` 方法即可复用整个 `web/` 目录。

## 安全约束（因为控制台持有明文 Key）

浏览器模式：

- 只监听 `127.0.0.1`，不绑定 `0.0.0.0`，局域网无法访问。
- 随机 token + HttpOnly cookie 鉴权；无 token 返回 401。
- 校验 Host / Origin，只接受 `127.0.0.1:<port>` 与 `localhost:<port>`，防 DNS rebinding。
- 不返回 CORS 头、`X-Frame-Options: DENY`、响应 `Cache-Control: no-store`。
- 不要把带 token 的地址发给别人，也不要用它做端口转发对外暴露。

端口：代理 `15721`（`--port`），控制台页面 `15722`（`--admin-port`，可改）。

## Key 策略

- Key 由用户在界面维护，明文保存在运行目录下的 `profiles.json`，文件权限 `600`；该文件已被 `.gitignore` 排除，不会入库。
- UI 默认掩码显示，点击"显示"才明文查看，点击"复制"才复制。
- Key 输入框留空表示保留旧 Key。
- Codex 配置里只写 `PROXY_MANAGED`，不写真实 Key。
- 代理忽略 Codex 登录 Key，统一注入当前 Profile 的 Key。
- 事件、日志、请求详情全部脱敏。

事件持久化在 `events.jsonl`（已被 `.gitignore` 排除），超过 10MB 自动滚动保留后半部分。

## 配置档

`profiles.json` 结构固定，后续 SwiftUI WebView 版会复用：

```json
{
  "version": 1,
  "active_profile_id": "agnes_flash",
  "profiles": []
}
```

每个 Profile 包含 provider、模型、Key、上下文、图片模式、并发、最小间隔、RPM 上限、重试和功能开关。默认按 Agnes 免费档 10 RPM 限流（60s 内最多 9 次上游请求、间隔 6.5s、单并发）。

## 回滚

旧 CLI 保持可用：

```bash
python3 ../../spring_proxy.py --port 15721
```

`apply_profile` 每次都会先备份 `config.toml` / `models.json` 到运行目录的 `backups/`，失败自动恢复备份并用旧 Profile 重启代理。

## 测试

```bash
cd desktop
python3 -m unittest discover -s proxy_ui/tests -v
```
