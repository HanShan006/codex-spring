# Changelog

本项目的所有重要变更都记录在这里。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)。

## [Unreleased]

### Added
- **桌面控制台接入 DeepSeek（L1：`deepseek-flash` / `deepseek-v4-pro`）**：
  - 新增两个厂商预设：`DeepSeek Flash（原生图片）` 与 `DeepSeek V4 Pro（纯文本）`。选中后自动填入 `https://api.deepseek.com`、模型名、1M 上下文、推理档位 `low/high/max`、推荐限流（最小间隔 `0`、RPM 上限 `0` 关闭滑动窗口、并发 `4`、重试 `4`、上游代理留空直连）与图片模式（Flash `native` / V4 Pro `strip`），`API Key` 仍只在控制台保存。
  - **DeepSeek 原生 Responses 直通**：转发前自动去掉 Codex 的 `/v1` 前缀（`/v1/responses → /responses`、`/v1/chat/completions → /chat/completions`、`/v1/models → /models`），Provider URL 以 `/v1` 结尾时也会归一；Key 测试按钮改走 `GET /models`。
  - **按供应商切换兼容层**：`Runtime` 新增 `vendor_preset` 与 `provider_style`（由预设或 `deepseek.com` URL 识别）。Agnes 保持原有清洗；DeepSeek 走原生透传——`sanitize_input` 保留 `message` 原生 `input_image` 与 `function_call_output` 内容块列表、保留 `custom_tool_call(_output)` / `web_search_call` / `tool_search_call(_output)` 等 item，`reasoning` 只保留 `type/id/content`（剥掉 DeepSeek 不支持的 `summary` / `encrypted_content`）；`flatten_tools` 保留 `custom apply_patch`、`web_search`、`tool_search`、`deepseek_web_search` / `deepseek_read_url`（仅把旧名 `web_search_preview` 映射为 `web_search`），`namespace` 仍展平；`map_model` 将旧会话的 `agnes-*` / `gpt-*` 归一到当前 DeepSeek 模型。
  - **图片策略**：新增 `image_mode = native`（原生 `input_image` 直发 `/responses`，不转写、不触发 Chat 桥）与 `strip`（纯文本模型把 message / 工具输出里的图片替换为 `[图片已省略：当前模型不支持图片输入]`）；`prepass` / `bridge` 保留。
  - **模型目录同步**：`update_models_document` 按供应商写能力字段——DeepSeek Flash 声明 `input_modalities: ["text","image"]`、`supports_image_detail_original: true`、`supports_search_tool: true`、`apply_patch_tool_type: "freeform"`、`web_search_tool_type: "text"`、`reasoning_summary_format: "experimental"`、`minimal_client_version: "0.164.0"`；V4 Pro 声明纯文本 `["text"]`、`supports_search_tool: false`、`supports_image_detail_original: false`；默认 `context_window` 1048576、`auto_compact_token_limit` 约 920K、推理档位 `low/high/max`、默认 `high`；新条目必须从现有合法条目复制完整 schema 模板（Codex 解析 `models.json` 时要求 `priority` / `experimental_supported_tools` / `base_instructions` 等必填字段齐全，缺任何一个都会导致整个目录解析失败）。
  - **流式结束兼容**：将 DeepSeek 的 `response.incomplete`（达到 `max_output_tokens` 截断）与 `response.completed` / `response.failed` 一样视为终止事件，不再误报 `upstream_stream_incomplete`；SSE 解析同时兼容 `data:` 紧凑写法与仅带 `event` 字段的事件 JSON。
  - 控制台图片模式下拉新增 `native` / `strip` 选项；厂商预设切换时自动填充推荐默认值且不覆盖 API Key。README 新增「接入 DeepSeek（Flash / V4 Pro）」章节（含能力差异、官方扩展项未自动写入说明）；桌面测试由 38 项增至 48 项（新增 10 项 DeepSeek 回归：风格/默认模式、路径归一、原生/纯文本图片清洗、工具透传、重写不切桥、模型目录、`/models` URL、`response.incomplete` 终止、真实代理端到端验证 `/responses` + `input_image` + `custom` 工具），CLI 27 项保持全绿。

### Fixed
- **Codex 无法启动（DeepSeek 配置后重启，启动日志 `Desktop startup policy read failed phase=policy-read reason=config`）**：`update_models_document` 为 DeepSeek 新建 `models.json` 条目时用了空字典（`entry = {}`），缺少 Codex 要求的必填字段，退出后 `codex login status` 报 `failed to parse model_catalog_json ... missing field \`priority\``，补上 `priority` 后又依次缺 `experimental_supported_tools` 与 `base_instructions`（或 `model_messages.instructions_template`），整个模型目录解析失败，桌面端 15:27 重启后起不来。现在新条目改为深拷贝一条现有合法条目作模板（继承 `base_instructions`、`experimental_supported_tools`、`availability_nux` 等 schema 字段，分配递增的 `priority`），DeepSeek 能力字段（`shell_type` / `supports_reasoning_summaries` / `multi_agent_version` / `apply_patch_tool_type` 等）改为显式赋值而非 `setdefault`（避免继承到 Agnes 的 `unified_exec` 等值），并在同步旧条目时自动补齐缺失的 `priority` / `experimental_supported_tools` / `base_instructions`。新增 1 项「旧不完整条目修复」回归测试并更新 DeepSeek 能力断言，桌面端 55 项 + CLI 27 项全绿；已用修好的函数修复本机 `~/.codex/models.json`，`codex exec --model deepseek-flash` 端到端返回正常。
- **控制台「测试」按钮失败（DeepSeek 填完 Key 直接点测试报 401）**：前端此前只传 `profile_id`，后端读取的是已保存的配置——新建配置档后填的 API Key 尚未保存，测试发出去的是空 Key，DeepSeek 返回 `401 Authentication Fails`。现在前端把表单当前值（URL、模型名、厂商预设与刚输入的 API Key）一并传给 `test_profile`，后端用「表单值覆盖已保存值、表单 Key 留空则回退已保存 Key」的规则组装测试配置，未保存的新档也能直接测试；同时在 API Key 行的「测试」旁新增「应用」快捷按钮：只把当前表单与刚填的 API Key 保存进控制台配置（`profiles.json`），不写 Codex、不重启代理。要让新配置对正在运行的代理生效，仍用底部「保存并应用到 Codex」（写 `config.toml` / `models.json` 并重启内嵌代理）。新增 1 项回归测试（表单 Key 生效、留空回退已保存 Key、未保存 id 也能测试），桌面端 54 项 + CLI 27 项全绿。

### Changed
- **桌面控制台配置档改为「新建时先选模型厂商、创建后锁定」**：原流程先点「新建」复制当前配置档、再到表单下拉里切厂商，既像"先新建再选模型"，又容易误改当前配置档；切预设还会直接覆盖 URL / 模型等字段。现在：
  - 点「新建」弹出厂商卡片（Agnes 3.0 Flash、DeepSeek Flash、DeepSeek V4 Pro、OpenAI 兼容、Custom），卡片显示默认模型、能力标签与地址；选中后按该厂商的推荐默认值创建**新**配置档（重名自动加序号），也不再复制当前配置。
  - 表单移除「厂商预设」下拉，改为只读的厂商徽标 + 「创建后锁定模型与厂商 · 更换请新建」提示；内置预设（Agnes / DeepSeek）的 Provider 名称、Provider URL、Codex 模型名、上游模型名只读；DeepSeek 额外锁定 `wire_api=responses` 与图片模式（Flash `native` / V4 Pro `strip`）；Agnes 图片模式只开放 `prepass` / `bridge`；DeepSeek 隐藏无效的「图片前置理解」开关；OpenAI 兼容 / Custom 仅锁定厂商，其余字段可编辑。
  - 后端 `ConfigStore` 强制锁定：已有配置档的 `vendor_preset` 永远保留原值；内置预设还忽略对 `provider_name`、`provider_url`、`model_codex`、`model_upstream` 以及 DeepSeek 的 `wire_api` / `image_mode` 的修改（仍允许改 API Key、名称、上下文、限流等）；旧配置档缺少 `vendor_preset` 时按 URL / 模型名推断（`deepseek.com` + `v4-pro` → `deepseek_v4_pro`，`agnes` → `agnes`，其余 → `custom`）。
  - 保存前校验显示名称、Provider URL、Codex 模型名、上游模型名非空，缺失时提示并阻止保存/应用。新增 5 项回归测试（新建按预设、内置预设锁定、Agnes 锁定身份但可改图片模式、Custom 仅锁厂商、旧配置推断），桌面端测试 48 → 53 项，CLI 27 项保持全绿；README 同步更新流程与 FAQ。

## [0.5.1] - 2026-12-16

### Added
- **控制台「还原 Codex」**：一键清除 Codex 登录态、API Key 与代理路由，让 Codex 回到干净的官方未登录状态。调用 `codex logout` 清除系统钥匙串中的 ChatGPT OAuth 凭证并删除 `auth.json`（不再写成 `{}`），`config.toml` 移除 `forced_login_method`、`preferred_auth_method` 以及所有 provider 段的 `experimental_bearer_token` / `env_key`；若存在指向本机中转的 `[model_providers.*]` 段，一并移除该段与顶层 `model` / `model_provider` / `model_catalog_json` 覆盖，恢复官方 ChatGPT 默认模型；若仍有自定义 provider，再写入 `requires_openai_auth = true`；保留其他配置；改前先备份 `config.toml` 与 `auth.json` 到备份目录，写失败自动回滚。对应 Host Bridge 方法 `restore_codex`，前端按钮带二次确认并提示重启 Codex 生效。

### Fixed
- **密集使用时突然 404 / 429**（Agnes 免费档文本模型 10 RPM）：① 429 是上游真实限流——原默认参数为 1.5s 间隔 / 2 并发，加上图片 prepass 额外请求与重试，实际 16–20 次/分钟，超免费档 10 RPM 约一倍；② 404 是重试 bug——`_open_with_ratelimit()` 重试时复用同一个 `urllib.request.Request`，而 `ProxyHandler` 会原地改写该对象（`type` 从 `https` 变 `http`、`selector` 变绝对 URL），第 3 次尝试退化成明文绝对 URL 请求，上游返回 `Invalid URL (GET /v1/...)` 并提前打断 429 退避。现在：新增 60 秒滑动窗口限流（默认 9 次/60s，留 1 次余量），默认 `min_interval=6.5s`、`max_concurrent=1`，控制台配置表单新增「RPM 上限」；429 退避改为 10s→20s→40s（上限 60s，仍优先 `Retry-After`），5xx/网络错误维持 2s 起；每次重试都用原始 url/data/method/headers 重建 Request。桌面端与 CLI 同步修复，Desktop 38 项 + CLI 27 项测试全绿（新增滑动窗口、429 长退避、重试 Request 重建回归测试）。
- **「还原 Codex」后点「保存并应用到 Codex」，重启 Codex 仍是 ChatGPT 模型**：`replace_top_assignments()` 在顶层找不到 `model` / `model_provider` 时把这几行追加到**整个文件末尾**——而「还原 Codex」已删掉顶层键，结果追加落进了最后一个表（如 `[memories]`），`model = "agnes-3.0-flash"` 变成了 `memories.model`，Codex 看不到顶层 `model`，继续用官方 ChatGPT 模型；同时「保存并应用」没有把被还原删掉的 `model_catalog_json` 写回，也缺少 `requires_openai_auth = true`。现在顶层键只会写入第一个 `[table]` 之前的顶层区域（缺失时补在顶层块末尾）；`build_config_text()` 每次应用都写回 `model_catalog_json`（绝对路径的 `models.json`），并在 provider 段写入 `requires_openai_auth = true`。新增 2 项回归测试，覆盖「还原后顶层键缺失再应用」与还原→应用往返，均用 `tomllib` 校验 `model` / `model_provider` / `model_catalog_json` 位于顶层、`[memories]` 不含污染键。
- **「还原 Codex」后重新登录仍是 agnes 模型 / 请求发往未启动的本地中转**：还原只清登录凭证与 bearer token，却保留了 `model_provider = "agnes"`、`model = "agnes-3.0-flash"`、`model_catalog_json = "~/.codex/models.json"` 以及 `[model_providers.agnes]` / `[model_providers.custom]`（指向 `127.0.0.1:15721`），因此重新登录后 Codex 仍显示 agnes 模型，请求还发往没启动的中转。现在 `restore_codex` 在真正存在本地回环 provider 时（纯官方配置不受影响），会删除所有 `base_url` 指向 `127.0.0.1` / `localhost` 的 `[model_providers.*]` 段及顶层 `model` / `model_provider` / `model_catalog_json` 覆盖，保留 `model_reasoning_effort`、`[desktop]` 等其他用户设置，Codex 回落到官方 OpenAI 默认模型；结果中新增 `removed.local_providers` 与 `removed.model_keys`。新增 4 项单元测试覆盖本地 provider 清理、非本地 provider 与官方 model 保留、`strip_managed_settings` 忽略纯官方配置及 `ensure_openai_auth_required` 行为。
- **「还原 Codex」后重新打开仍显示已登录 / 直接进入应用**：两个原因——① Codex CLI 0.177+ 把 ChatGPT OAuth 凭证存在系统钥匙串（keyring）而非 `auth.json`，且 `auth.json` 写成 `{}` 会被解析成默认 ChatGPT 登录态；② 清掉 provider 的 `experimental_bearer_token` 后，自定义 provider 没有 `requires_openai_auth = true`，app-server 向桌面端返回 `requiresOpenaiAuth=false`，Codex 桌面端直接跳过登录界面进入应用。现在 `restore_codex` 调用 `codex logout` 清理钥匙串凭证并直接删除 `auth.json`（`codex login status` 返回 `Not logged in`），同时给当前 `model_provider` 写入 `requires_openai_auth = true`（app-server 返回 `requiresOpenaiAuth=true, authMethod=null`，桌面端重新打开会进入登录流程）；找不到 codex CLI 时至少删除 `auth.json`，并在结果 `logout` 字段回报状态，前端按结果显示提示。新增 5 项单元测试覆盖 logout 调用、CLI 缺失兜底、非默认目录不误清真实钥匙串、provider 认证开关改写与默认 provider 配置保持有效。
- **「代理已停止但还在不停重试/重复请求」**：原 `stop()` 只关监听端口与客户端连接，已经接受、正阻塞在读上游 SSE 的 handler 线程不会被中断；它们读完后的「空回合自动续跑」和「429 指数退避重试」会继续向 Agnes 发新请求（实测停止 4 分钟后仍在发），重启也止不住。现在每代 Runtime 带一个 `stop_event`，`stop()` 按顺序置位停止信号 → 关闭所有在途上游响应（打断 `resp.read()`）→ 关客户端连接 → 关端口 → 等待在途 handler 退出；自动续跑、重试退避、限速等待三处都能被停止信号中断，且并发槽位绑定到请求所属代次避免跨代释放。停止导致的 `resp.close()` 异常统一记为 `cancelled` 而非 500。新增 4 项回归测试并用真实代理 + 空回合上游端到端验证：停止后上游只收到 1 次请求、续跑 0 次、错误事件 0 次。

## [0.5.0] - 2026-12-14

### Added
- **桌面控制台首次发布**（`desktop/`）：同进程内嵌代理、启动/停止/重启、Profile 管理、Key 掩码与显式查看、测试连接、Codex 配置事务化同步与回滚、结构化事件总线、实时请求列表与详情展开。
- **默认浏览器模式（推荐入口）**：`desktop/proxy_ui/run-browser.sh` / `.bat` 启动本地回环 HTTP 服务（`http_host.py`），用默认浏览器打开控制台。仅依赖 Python 3.9+ 标准库，彻底去掉 pywebview / pyobjc / WebView2 等 GUI 依赖与跨平台环境问题。pywebview 独立窗口保留为可选入口，两种入口共用同一套前端与 Host Bridge API。
- 浏览器模式安全加固：随机 token + HttpOnly cookie 鉴权、仅绑定 127.0.0.1、Host/Origin 回环校验防 DNS rebinding、无 CORS、`X-Frame-Options: DENY`、`Cache-Control: no-store`。
- `bridge.js` 双宿主适配：自动识别 pywebview 与浏览器 HTTP 两种宿主，业务前端 `app.js` 零改动；后续 SwiftUI WKWebView 可直接加分支复用。
- 统一 Host Bridge API 与纯静态前端（`desktop/proxy_ui/web/`），pywebview 与后续 SwiftUI WebView 共用同一套契约。
- `--version` 命令行参数与 `__version__` 常量。
- 兼容性矩阵、发布清单、行为准则、issue 入口链接配置、`.editorconfig`。
- 更多协议回归测试：`rewrite_request` 工具合并、图片协议切换、namespace 还原、reasoning_content 保链、续跑耗尽兜底。

### Changed
- README 接入真实 CI 徽章与仓库地址，补充双入口说明与仓库结构；CI 增加 Python 3.13、手动触发与并发取消，并同时覆盖 CLI 与桌面控制台两套测试。

### Fixed
- **桌面控制台事件时间线文字重叠**：详情时间线原用四列网格，事件名列固定 64px 且未设溢出裁剪，长事件名（如 `tool.namespaces.flattened`）溢出压到灰色说明列上。改为三列布局，事件名与说明分两行显示、各自省略并带完整 title。
- **桌面控制台请求详情展开时闪烁、重叠**：原实现在每 300ms 轮询时对整个监控列表做 `innerHTML` 全量重建，展开的详情节点被反复清空、异步重填，导致视觉闪烁与行位置跳动。改为增量渲染——行 DOM 节点按 request_id 复用，详情节点独立保留、仅在请求数据实质变化时刷新，并加异步竞态序号防止旧的详情响应覆盖新内容。经真实浏览器（Chrome headless）验证：轮询 8 次详情节点不被重建、`get_request_detail` 调用次数不变；新事件到达时正常刷新且详情位于行下方不重叠。
- **桌面控制台并发请求 502（回归 bug）**：重构时把 `bind_runtime()` 放进了 `Handler.handle()`，导致每个请求都重建全局并发 semaphore。Codex 并发发请求时，请求 A 在旧 semaphore 上 `acquire`、返回时却 `release` 到已被请求 B 重建的新 semaphore，抛 `Semaphore released too many times` → 上游明明返回 200 却被改成 502。现在 runtime 只在 `make_server()` 创建 server 时绑定一次（切 profile 走 restart 会重建 server 并重新绑定），每请求的 thread-local 上下文由 `set_request_context()` 设置。新增并发回归测试（8 并发 + 延迟上游），验证全部 200 且 semaphore 不被重建；把 bug 加回后该测试确实复现出 4 个 502。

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
