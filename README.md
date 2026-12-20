<div align="center">

<h1 align="center"><img src="assets/icon.png" alt="codex-spring" width="48" valign="middle"> codex-spring</h1>

**让 ChatGPT 桌面端内置的 Codex，用上任意 OpenAI 兼容模型。**

一个单文件、零依赖、只监听 `127.0.0.1` 的轻量协议桥：把 Codex 新版 Responses API 里第三方端点吃不下的字段在转发前抹平。带图片时先用 Chat Completions 做**一次性图片理解**、把描述以文本注入请求，之后**全程走原生 Responses 直连**——工具调用和 SSE 都不再转写，从根上避免了长任务里"只承诺不执行"的退化。

<p align="center">
  <img src="https://github.com/HanShan006/codex-spring/actions/workflows/tests.yml/badge.svg" alt="CI">
  <img src="https://img.shields.io/badge/Python-3.8%2B-blue?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/dependencies-zero-brightgreen" alt="Dependencies"><br>
  <img src="https://img.shields.io/badge/version-0.5.1-orange" alt="Version">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="License">
</p>

[桌面控制台](#-桌面控制台不想敲命令就用这个) · [快速开始](#-快速开始60-秒) · [它解决什么](#-它解决什么) · [工作原理](#-工作原理) · [FAQ](#-faq) · [兼容性](docs/COMPATIBILITY.md) · [故障排查](docs/TROUBLESHOOTING.md) · [发布清单](docs/PUBLISHING.md)

</div>

---

## 为什么需要它

ChatGPT 桌面端的 Codex 只允许改 `base_url`，SDK 是内置的、改不了。它发出的请求带着一批新版 Responses API 特性——`namespace` 工具、`additional_tools`、数组化的 `function_call_output`、reasoning 回传、图片 part——多数第三方 OpenAI 兼容端点要么只有 Chat Completions，要么对这些字段校验极严，直连就是一串 400。

codex-spring 把这些差异挡在本地一层，让上游看到的是它认识的请求，让 Codex 收到的仍是它期望的 Responses SSE。

> **一句话定位**：它不是通用网关，只解决「一个 Codex 桌面端 + 一个上游」这件事（桌面控制台可按配置档在 Agnes / DeepSeek 之间切换），所以核心 CLI 能做成单文件、零依赖、双击自启。
>
> 需要可视化管理时，可以使用 [`desktop/` 桌面控制台](desktop/README.md)：**默认浏览器模式**启动本地回环页面（Python 3.9+ 标准库即可，无需 pywebview / pyobjc），也保留 pywebview 独立窗口可选入口。支持启动/停止、Profile 管理、Key 掩码、Codex 配置同步和实时请求监控。CLI 与桌面控制台并存，前者仍保持零依赖。浏览器模式带随机 token + HttpOnly cookie 鉴权，仅监听 127.0.0.1 并校验 Host/Origin，防止明文 Key 暴露到局域网。

## 🖥️ 桌面控制台（不想敲命令就用这个）

一个本地网页就能完成代理启停、切换厂商/模型/Key、同步 Codex 配置和实时查看每次请求。**默认浏览器模式只需 Python 3.9+ 标准库，不用 `pip install`**，Windows / macOS / Linux 通用。

```bash
cd desktop
./proxy_ui/run-browser.sh          # Windows: proxy_ui\run-browser.bat
```

终端会打印一个带随机 token 的本地地址并自动打开浏览器：

```text
控制台   : http://127.0.0.1:15722/?t=xxxxxxxx
```

首次打开会写入 HttpOnly cookie 并跳到干净地址，token 不留在地址栏。服务只监听 `127.0.0.1`、校验 Host/Origin，带 token 的地址不要外发。

![Codex Spring 桌面控制台界面](assets/console.jpg)

界面分左右两栏：

- **左侧 · 配置**：点「**新建**」先在厂商卡片里选模型（Agnes 3.0 Flash / DeepSeek Flash / DeepSeek V4 Pro / OpenAI 兼容 / Custom）——不同厂商会载入各自的默认 URL、模型名、上下文、图片模式与限流参数；**创建后厂商与模型锁定**（表单只读，后端也会忽略对这些字段的修改），要换厂商请再新建一个配置档。填好 API Key（默认掩码，点"显示"才明文）后，可调并发、限速、重试和协议开关。
  - 点「测试」验证上游 Key 和 URL 是否可用（测试会直接使用表单里当前填写的 URL、模型与刚输入但尚未保存的 API Key；Key 留空则沿用已保存的 Key）。测试通过后点 Key 行右侧的「应用」只会把当前表单与 Key **保存进控制台配置**（`profiles.json`，不写 Codex、不重启代理）；要让新配置对 Codex 与正在运行的代理生效，点底部「保存并应用到 Codex」（写 `config.toml` / `models.json` 并重启内嵌代理）。
  - 点「启动」启动内嵌代理（端口 `15721`），「停止」/「重启」同理。
  - 点「保存并应用到 Codex」把配置事务化写入 `~/.codex/config.toml` 和 `models.json`，失败自动备份回滚；之后**新开 Codex 会话**最稳。
  - 点「还原 Codex」清除登录态、API Key 与代理路由，让 Codex 回到干净的官方未登录状态：先调用 `codex logout` 清除系统钥匙串里的 ChatGPT 登录凭证，并删除 `auth.json`（不会写成 `{}`——空对象会被 Codex 当作默认 ChatGPT 登录态）；`config.toml` 移除 `forced_login_method` / `preferred_auth_method` 以及所有 provider 的 `experimental_bearer_token` / `env_key`；若存在指向本机中转（`127.0.0.1` / `localhost`）的 `[model_providers.*]` 段，同时移除这些段以及顶层的 `model`、`model_provider`、`model_catalog_json` 覆盖，恢复官方 ChatGPT 默认模型（否则重新登录后仍显示 agnes 模型、请求仍发往未启动的本地中转）；若仍有自定义 provider，再写入 `requires_openai_auth = true`（否则 Codex 会以无需认证模式直接进入应用，跳过登录界面）。原文件先备份，还原后需完全退出并重启 Codex，重新打开会进入登录流程，登录后使用官方模型。
- **右侧 · 监控**：每次 Codex 请求实时一行（时间 / 状态 / 耗时 / Path / 模型 / Provider / 简述），点击展开事件时间线、请求/响应摘要和原始 JSON；支持按错误、429、慢请求、工具调用过滤和搜索。

Key 只明文存在运行目录的 `profiles.json`（权限 `600`，已 `.gitignore`），Codex 配置里只写 `PROXY_MANAGED`，不写真实 Key。

### 🔁 在官方 ChatGPT 与 Agnes 之间干净切换

- **切到 Agnes**：① 左侧点「启动」确认内嵌代理在 `127.0.0.1:15721` 运行 → ② 点「保存并应用到 Codex」（写入顶层 `model` / `model_provider` / `model_catalog_json` 与 `[model_providers.<name>]` 段，并同步 `models.json` 模型目录）→ ③ 完全退出 Codex（`Cmd+Q`）再重新打开，**新开一个会话**（`Cmd+N`）——模型选择器里即是 `Agnes 3.0 Flash` 等 Agnes 模型，请求经本地中转发出。注意：**旧会话会绑定创建时的模型提供方**（rollout 的 `session_meta.model_provider`），切到 Agnes 后在旧会话里继续发消息仍会走原来的 provider，所以切换后请新开会话（旧会话可归档/删除）。
- **切回官方 ChatGPT**：① 点「还原 Codex」→ ② 完全退出并重开 Codex，**新开会话**（如需登录先登录，且需要真实 OpenAI API Key 或 ChatGPT 账号，DEMO Key 会 401）→ 模型选择器恢复为官方 ChatGPT 模型，不再依赖本地中转。

### 🐋 接入 DeepSeek（Flash / V4 Pro）

DeepSeek 官方已提供面向 Codex 的 **Responses API**（`POST /responses`，`base_url = https://api.deepseek.com`，无状态、不认 `store` / `previous_response_id`，不支持字段静默忽略）。桌面控制台内置两个预设：

| 预设 | 模型 | 图片 | 说明 |
| --- | --- | --- | --- |
| **DeepSeek Flash** | `deepseek-flash` | ✅ 原生 `input_image`（含工具截图） | 图片直接透传，**不走 prepass 转写**；1M 上下文；支持 `custom` 工具 `apply_patch`、`tool_search`（客户端延迟加载工具）、`deepseek_web_search` / `deepseek_read_url` |
| **DeepSeek V4 Pro** | `deepseek-v4-pro` | ❌ 纯文本 | 上下文里的图片会被替换为占位文本（不会给纯文本模型发图吃 400）；额外支持服务端 `web_search`（执行不计费） |

操作步骤：

1. 在左侧配置档里点「新建」，在弹出的厂商卡片里选择 `DeepSeek Flash` 或 `DeepSeek V4 Pro`（卡片上标明默认模型与能力；创建后厂商与模型锁定，需要切换模型请在新建时另选一个配置档）。
2. 填入 [DeepSeek Platform](https://platform.deepseek.com/api_keys) 的 API Key，点「测试」——控制台会请求 `https://api.deepseek.com/models` 校验。
3. 点「启动」→「保存并应用到 Codex」→ 完全退出并重开 Codex，**新开会话**。

接入细节：

- **路径归一化**：Codex 会向本地代理发 `/v1/responses`，中转转给 DeepSeek 时自动去掉 `/v1` 前缀（`/responses`、`/chat/completions`、`/models`）；即使 Provider URL 误填了 `/v1` 结尾也会自动修掉。
- **供应商专用兼容层**：Agnes 走原来的清洗（丢弃 custom 工具、`function_call_output` 压成字符串、`web_search` 改名、图片 prepass）；DeepSeek 走原生透传（保留 `custom_tool_call(_output)`、`web_search_call`、`tool_search_*`、`input_image`，`function_call_output` 保持内容块列表，`reasoning` 只保留 `type/id/content` 剥掉 DeepSeek 不支持的 `summary` / `encrypted_content`）。`namespace` 工具仍会展平以便兼容。
- **模型目录**：应用时同步写 `models.json` —— Flash 声明 `input_modalities: ["text","image"]`、`supports_search_tool: true`、`apply_patch_tool_type: "freeform"`、`supports_image_detail_original: true`；V4 Pro 声明纯文本 `["text"]`、`supports_search_tool: false`。推理档位 `low / high / max`，默认 `high`。
- **限速模型不同**：DeepSeek 是**并发制**（账号粒度 Flash 2500 / V4 Pro 500 并发，超了才 429），不是 Agnes 的 10 RPM。预设默认 `最小间隔 0`、`RPM 上限 0（关闭滑动窗口）`、`最大并发 4`、`重试 4`，仍保留 429/5xx 退避与全局冷却。
- **图片模式**：Flash 预设锁定 `native`（原生图片直连 `/responses`）；V4 Pro 预设锁定 `strip`（图片换占位文本）；Agnes 预设只能选 `prepass` / `bridge`，OpenAI 兼容 / Custom 可选全部模式。
- **旧会话模型名**：DeepSeek 风格下 `agnes-*` / `gpt-*` 会自动归一到当前 DeepSeek 模型，但旧 Codex 会话仍绑定创建时的 provider，切换后建议新开会话（与 Agnes 相同）。
- **未自动写入的官方增强项**：DeepSeek 官方脚本还会写 `[features] standalone_web_search = true`（Codex Alpha Search）、`[desktop] enabled-reasoning-efforts`、`tool_mode: "code_mode_only"`（Code Mode / Computer Use / Browser Use）以及 `preferred_auth_method = "apikey"` + `forced_login_method = "api"`（免 ChatGPT 登录）。本中转为保持与现有「干净切换 / 还原 Codex」流程一致，**不自动改这些项**——桌面端仍沿用现有 ChatGPT 登录态 + 本地 `PROXY_MANAGED` 凭据；如需 Alpha Search 或 Code Mode，请按 DeepSeek 官方接入说明手动追加。
- DeepSeek 的 Responses 流以 `response.completed` / **`response.incomplete`**（达到 `max_output_tokens` 截断）/ `response.failed` 结束，**没有 `data: [DONE]`**；中转已把 `response.incomplete` 视为正常终止事件，不会误报断流。

> 想要独立桌面窗口而非浏览器标签页？先 `python3 -m pip install -r desktop/proxy_ui/requirements.txt`（macOS 原生窗口再加 `pyobjc`），再运行 `desktop/proxy_ui/run.sh`（Windows 用 `.bat`）。两种入口共用同一套前端，功能完全一致。更多实现细节见 [`desktop/proxy_ui/README.md`](desktop/proxy_ui/README.md)。

## 🚀 快速开始（60 秒）

### 1. 启动代理

```bash
git clone https://github.com/HanShan006/codex-spring.git
cd codex-spring
python3 spring_proxy.py \
  --upstream https://your-api.example.com \
  --model your-model-name \
  --port 15721
```

看到 `listening on http://127.0.0.1:15721/v1 -> ...` 就成功了。无需 `pip install`。用 `python3 spring_proxy.py --version` 查看版本。

也可以用环境变量（方便写进启动脚本）：

```bash
export CODEX_SPRING_UPSTREAM=https://your-api.example.com
export CODEX_SPRING_MODEL=your-model-name
python3 spring_proxy.py
```

### 2. 配置 Codex

把 [`config.example.toml`](config.example.toml) 复制到 `~/.codex/config.toml`，把 [`models.example.json`](models.example.json) 复制到 `~/.codex/models.json`，然后改掉模型名和 API key：

```toml
model = "your-model-name"
model_provider = "spring"
preferred_auth_method = "apikey"
forced_login_method = "api"
model_catalog_json = "~/.codex/models.json"

[model_providers.spring]
base_url = "http://127.0.0.1:15721/v1"
wire_api = "responses"
experimental_bearer_token = "你的上游APIKey"
```

> ⚠️ **最容易踩的坑**：`models.json` 里必须有 `auto_compact_token_limit`（示例为 120000）。漏掉它，Codex 会按 `context_window` 的高百分比算压缩阈值，会话膨胀到 20 万 token 也不压缩，模型开始「喊口号不干活」。

### 3.（可选）开机自启

- macOS：用 [`examples/com.codex-spring.plist`](examples/com.codex-spring.plist) 改好路径后放进 `~/Library/LaunchAgents/`；若你的 macOS 拒绝 launchd（rc=5），改用 `examples/Applications/README.md` 里的 `.app` 启动器方案。
- Linux：同 plist 改写成 systemd user service，或加 `~/.config/autostart` 条目。

### 4. 跑测试 / 验证

```bash
python3 -m unittest discover -s tests -v   # 25 个离线单测，零第三方依赖
curl http://127.0.0.1:15721/v1/models -H "Authorization: Bearer $KEY"
```

## ✨ 它解决什么

| 现象                           | 原因                                                              | 代理的处理                                                                                                                            |
| ---------------------------- | --------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `tools[].type=namespace` 400 | Codex 把 multi-agent / MCP 工具打包成 namespace 类型，多数端点只认 function    | 展平成 `ns__sub` 独立 function；响应侧还原回 namespace                                                                                       |
| `ResponseInput` 反序列化 400     | `function_call_output.output` 发成对象数组，上游只认字符串                    | 数组拼接成纯字符串                                                                                                                        |
| `tool_choice` 400            | 工具定义内嵌在 `input.additional_tools`、顶层 tools 为空但 tool_choice 还在    | 提取合并到顶层；合并后仍无工具则删掉 tool_choice                                                                                                   |
| 模型名 404                      | Codex 内置模型名上游不认                                                 | 未命中 `--model` 的名字统一映射                                                                                                            |
| `107 validation errors`      | 上游 `/v1/responses` 不收图片（图片只在 Chat Completions 支持）               | **图片前置理解**：有图时先用 `/v1/chat/completions` 做一次性理解（只发图片 + 提示词，不带工具），把描述以文本注入原请求，随后整条请求走原生 `/v1/responses` 直连 |
| reasoning 回传 400             | `/v1/responses` 不认 reasoning item；Chat 端点接受 `reasoning_content` | 一律剥离 reasoning item；图片理解只在独立的最小请求里发生，不污染主会话的推理链                                                                            |
| **带图长任务"只承诺不执行"**      | 旧方案把整条会话切 Chat + SSE 转写，历史 reasoning 膨胀、工具还原出错，模型反复输出"我先定位…"就收工 | 图片理解前置后工具走原生 Responses；外加**短承诺句/计划回合自动续跑**，识别"只说不做"的回合并追加执行指令重发                                                   |
| `429 Too Many Requests` 重试风暴 | 每轮百 K token 的大请求触发配额限流；单请求退避时并发请求继续撞                            | 全局限速（最小间隔 + 60s 滑动窗口 RPM 上限 + 并发上限）+ 429 长退避（10s 起，上限 60s）+ Retry-After 双格式解析 + **429 全局冷却**；每次重试重建干净 Request（避免 ProxyHandler 改写对象导致退化成 GET 404），代理层消化不耗 Codex 重试预算 |
| 上游流中途断掉                      | 直通流被提前掐断、没有 `response.completed`                                | 合成 `response.failed` SSE 收尾，Codex 明确感知失败并走自身重试                                                                                   |
| **空消息 / 只写计划就收工**            | 模型输出 `""` 或 `\n\n`；或输出一整段交接摘要后 `stop`，零工具调用                     | **自动续跑**：拦下空回合/计划回合，追加「立即执行」指令向上游重发，最多 2 次；Codex 不消耗回合，用户不用手打「继续」                                                                |
| **换供应商时字段不兼容**             | Agnes 不认 DeepSeek/Codex 原生字段（`custom_tool_call`、`web_search_call`、`tool_search_*`、`input_image`）；DeepSeek 认 `custom apply_patch` 且不需要 `/v1` 前缀 | **按供应商切换兼容层**：Agnes 走原生清洗 + prepass；DeepSeek 原生直通 `/responses`（自动去 `/v1`、保留原生图片与自定义工具、`reasoning` 剥掉不支持的 `summary`/`encrypted_content`）；纯文本 V4 Pro 自动把图片换占位文本 |

> 最后一项是本项目最有辨识度的能力：计划回合检测只在强特征下触发（显式 `CONTEXT CHECKPOINT`，或长文本 + 多个「执行计划/下一步」标记且有零工具调用），不会误伤正常的长篇问答。

## 🔧 工作原理

```mermaid
flowchart LR
    A[ChatGPT 桌面端<br/>内置 Codex] -->|Responses API<br/>127.0.0.1:15721| B{codex-spring}
    B -->|有图片：一次性理解| D[/v1/chat/completions<br/>只发图片+提示词\]
    D -->|图片描述注入为文本| B
    B -->|全程原生 Responses 直连| C[/v1/responses\]
    C --> E[(OpenAI 兼容上游)]
    B -.->|空/计划/承诺回合<br/>自动追加指令重发| B
```

`spring_proxy.py` 的处理链：

1. `prepass_images()`（有图时）：把图片单独发给 Chat 做一次性理解，描述以文本注入原 input，图片 part 随之消失。覆盖两种形态——用户消息里的图片 part，以及 Codex 桌面端截屏返回的 `function_call_output.output` 数组图片（不处理会被清洗成 `[image omitted]`，模型完全看不到画面）；
2. `rewrite_request()`：模型名映射、namespace 工具展平、input 清洗（**reasoning 推理块原样回传**，维持多轮工具调用的推理连续性）、`tool_choice` 修正；
3. `/v1/responses` 原生直连：工具调用、流式 SSE 全部原生，无需协议转换；
4. 响应侧：`restore_namespace_calls()` 还原工具调用；限速、退避、断流收尾；产出检测 + 空/计划/承诺回合自动续跑。

> 旧方案（`convert_to_chat()` + `_bridge_chat()` 整条会话转写）保留在代码里，设 `CODEX_SPRING_IMAGE_MODE=bridge` 可回滚。默认 `prepass` 为上面的新架构。
>
> 上面的流程图描述 CLI（`spring_proxy.py`，Agnes 链路）。**桌面控制台的 DeepSeek 配置档**走另一条原生路径：`/v1/responses → /responses` 直连，图片模式 `native` 时不清洗 `input_image`、不触发 Chat 桥，工具定义原样透传（仅 `namespace` 展平），`custom_tool_call` / `web_search_call` / `tool_search_*` 等历史 item 原样回传；纯文本模型走 `strip` 模式把图片替换成 `[图片已省略：当前模型不支持图片输入]`。

## ⚙️ 配置参考

| 环境变量                          | 默认                | 说明                          |
| ----------------------------- | ----------------- | --------------------------- |
| `CODEX_SPRING_UPSTREAM`       | Agnes 演示地址        | 上游 base URL，`--upstream` 优先 |
| `CODEX_SPRING_MODEL`          | `agnes-3.0-flash` | 上游实际模型名，`--model` 优先        |
| `CODEX_SPRING_PORT`           | `15721`           | 本地监听端口                      |
| `CODEX_SPRING_MIN_INTERVAL`   | `6.5`             | 上游请求最小间隔（秒）                 |
| `CODEX_SPRING_MAX_CONCURRENT` | `1`               | 上游最大并发                      |
| `CODEX_SPRING_RPM_LIMIT`      | `9`               | 60 秒滑动窗口内最多上游请求数（`<=0` 关闭） |
| `CODEX_SPRING_RETRIES`        | `6`               | 429/5xx 最大重试次数              |
| `CODEX_SPRING_DEBUG_LOG`      | 空（关闭）             | 设置路径后记录桥接事件 dump            |
| `CODEX_SPRING_IMAGE_MODE`     | `prepass`         | `prepass`=图片前置理解+直连；`bridge`=旧整会话协议桥 |
| `CODEX_SPRING_DROP_REASONING` | `0`               | `1`=丢弃推理块（旧行为）；默认原样回传 reasoning 以维持多轮推理连续性 |
| `CODEX_SPRING_PROXY`          | 跟随系统             | 上游网络出口代理；设为空则直连。解决部分内置代理 TLS 握手 EOF 问题       |

旧版 `AGNES_*` 变量名仍兼容（新名优先）。命令行参数始终优先于环境变量。

> 默认限速按 Agnes 免费档文本模型 **10 RPM**（Enterprise 20 RPM）留 1 次余量：每分钟最多 9 次上游请求、最小间隔 6.5 秒、单并发。图片理解（每张图额外 1 次 vision prepass）与 429 重试都计入该窗口；可在控制台把 RPM 上限调到 `0` 关闭滑动窗口，或按账号实际额度调整。

## ❓ FAQ

**Q：上游原生完整支持 Responses API（含图片、reasoning），还需要吗？**  
A：纯直连当然可以（例如按 DeepSeek 官方说明手写 `config.toml`）。保留本中转的额外价值是：Key 只存在控制台不写入 `config.toml`、Agnes/DeepSeek/官方一键切换与「还原 Codex」、请求时间线与事件排查、429/5xx 退避、以及 Agnes 专属的 prepass 与空回合自动续跑。DeepSeek 配置档会自动用原生直通模式（自动去 `/v1`、保留图片与 custom 工具），不受 Agnes 清洗影响。

**Q：为什么不让 Codex 自己重试？**  
A：空回合/计划回合时 `response.completed` 本身就来了，Codex 认为回合正常结束，根本不会重试。代理层拦下来重发，用户才不用手打「继续」。

**Q：自动续跑会增加费用吗？**  
A：会多一次上游请求。但两次空回合/计划回合上限，且大请求通常命中上游 prompt cache；相比「任务根本没做完」，代价很小。可通过 `CODEX_SPRING_MIN_INTERVAL` 控制节奏。

**Q：换了供应商报 400 怎么办？**  
A：先确认当前配置档是在新建时选对了模型厂商（Agnes / DeepSeek Flash / DeepSeek V4 Pro）——预设在创建时确定且之后不可更改，它决定走 Agnes 清洗还是 DeepSeek 原生透传；如选错请新建一个配置档。仍报错时看 `docs/TROUBLESHOOTING.md` 的字段对照表，定位是哪个新字段，改 `sanitize_input()` / `convert_to_chat()`。欢迎带脱敏日志开 issue。

**Q：这能提升模型能力吗？**  
A：不能。超大上下文（>150K）的行为退化、交接摘要复读属于模型能力上限，本桥只负责协议兼容和回合续跑。请配好 `auto_compact_token_limit`，并遵循「一会话一任务」。

## 📁 仓库结构

```
codex-spring/
├── spring_proxy.py          # CLI：全部逻辑单文件、零依赖
├── desktop/                 # 桌面控制台（浏览器模式默认，pywebview 可选）
│   ├── README.md            # 控制台使用说明
│   ├── proxy_core.py        # 内嵌代理核心；协议逻辑与 spring_proxy.py 同源
│   └── proxy_ui/            # Runtime/事件总线/配置同步/Host Bridge + web/ 纯静态前端 + tests/
├── config.example.toml      # Codex 配置模板
├── models.example.json      # 模型目录模板（含自动压缩字段）
├── tests/                   # CLI 离线单测
├── docs/                    # 设计说明、兼容性矩阵、故障排查、发布清单
├── examples/                # 开机自启示例
└── .github/                 # CI、issue / PR 模板
```

> **两条入口，一份协议**：`spring_proxy.py` 与 `desktop/proxy_core.py` 的协议清洗逻辑同源——前者是零依赖 CLI 的单文件形态，后者为控制台拆成可观测模块（Runtime、事件总线、配置同步）。修改请求改写/图片前置/续跑等协议行为时，两边必须同步，CI 会各跑一遍测试。

## 🤝 贡献

欢迎 issue 和 PR，尤其是新供应商的兼容字段。请先读 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [CODE\_OF\_CONDUCT.md](CODE_OF_CONDUCT.md)。跑 `python3 -m unittest discover -s tests` 全绿再提交。

如果它帮你省下了折腾 400 错误的时间，给个 ⭐ 就是最大的支持。

## 📄 License

[MIT](LICENSE) — 所以你完全可以把它改造成自己内部工具的桥。
