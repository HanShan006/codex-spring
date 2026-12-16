# codex-spring 桌面控制台

给不习惯命令行的人用的本地管理界面：**一个浏览器标签页**完成启动/停止代理、切换厂商与模型、管理 Key、同步 Codex 配置和实时查看每一次请求。

```text
浏览器（默认）/ pywebview 独立窗口（可选）
+ 同进程内嵌 ThreadingHTTPServer 代理
+ Host Bridge API + 纯静态 HTML/CSS/JS 前端
+ profiles.json / events.jsonl
+ 用户自行维护 Key
+ Codex 配置事务化同步与回滚
+ 实时请求监控与事件时间线
```

它和单文件 CLI 并存：CLI 保持零依赖、双击自启；控制台默认入口只需 **Python 3.9+ 标准库**，额外依赖 pywebview 才可用独立窗口模式。

## 启动（浏览器模式，推荐）

```bash
cd desktop
./proxy_ui/run-browser.sh          # Windows: proxy_ui\run-browser.bat
```

终端会打印一个带随机 token 的本地地址（`http://127.0.0.1:15722/?t=...`），自动或手动打开即可。token 首次访问后写入 HttpOnly cookie 并从地址栏移除。服务仅监听 `127.0.0.1`，并校验 Host/Origin，防止局域网访问与 DNS rebinding；控制台内的 Key 默认掩码。

> 浏览器模式无需 `pip install`。只有想用独立桌面窗口时才需要：
> ```bash
> python3 -m pip install -r proxy_ui/requirements.txt
> ./proxy_ui/run.sh                 # Windows: proxy_ui\run.bat
> ```

本机代理端口 `15721`，控制台端口 `15722`。若旧代理或 launchd 占用了端口，控制台会显示"端口被占用"，不会强行启动第二个实例。

## 能力

- 启动 / 停止 / 重启内嵌代理
- 切换厂商、Provider URL、模型名、Key、并发、最小间隔、RPM 上限、重试、协议开关
- Key 默认掩码，可显式查看和复制；明文 Key 不写入 Codex 配置，只写 `PROXY_MANAGED`
- 每次 Codex 请求实时一行，点击展开完整事件时间线、请求/响应摘要与原始 JSON
- 错误、429、慢请求、工具调用过滤
- 配置应用失败自动备份回滚

## 目录

```text
desktop/
├── proxy_core.py              # 内嵌代理核心；协议逻辑与根目录 spring_proxy.py 同源
└── proxy_ui/
    ├── main.py                # pywebview 可选入口
    ├── http_host.py           # 默认入口：回环 HTTP 服务 + POST /api/call
    ├── bridge.js              # 双宿主适配（浏览器 / pywebview）
    ├── api.py                 # Host Bridge 业务分发
    ├── controller.py          # 生命周期控制
    ├── runtime.py             # Runtime 快照
    ├── config_store.py        # profiles.json（明文 Key，权限 600）
    ├── codex_sync.py          # config.toml / models.json 事务化同步
    ├── event_bus.py           # 结构化事件（events.jsonl）
    ├── redact.py              # 脱敏
    ├── health.py              # 健康检查与测试连接
    ├── web/                   # 纯静态前端，SwiftUI WKWebView 可复用
    ├── run-browser.sh/.bat    # 浏览器模式启动（零依赖）
    ├── run.sh/.bat            # pywebview 模式启动
    └── tests/                 # 单元与集成测试
```

## 测试

```bash
cd desktop
python3 -m unittest discover -s proxy_ui/tests -v
```

## 前端契约

前端只调用：

```js
await window.CodexSpring.call("method_name", params)
```

不直接依赖任何宿主专有对象。浏览器模式用 `fetch('/api/call')` 实现，pywebview 用 `window.pywebview.api`，后续 SwiftUI WKWebView 版只需实现同一套 Host Bridge API，即可复用整个 `web/` 目录。
