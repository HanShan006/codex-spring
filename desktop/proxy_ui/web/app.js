(function () {
  const $ = (id) => document.getElementById(id);
  const state = {
    profiles: [],
    activeProfileId: "",
    selectedProfileId: "",
    currentProfile: null,
    lastEventId: "",
    requests: new Map(),
    filter: "all",
    search: "",
    detailRequestId: "",
    detailSignature: "",
    detailLoadSeq: 0,
    rowNodes: new Map(),
    revealedKey: false,
    polling: false,
  };

  const statusNames = {
    running: "运行中", stopped: "已停止", starting: "启动中", stopping: "停止中",
    error: "异常", external_occupied: "端口被占用",
  };
  const requestStatusNames = {
    running: "进行中", success: "成功", upstream_error: "上游错误",
    rate_limited: "限流", stream_incomplete: "流未完成", cancelled: "已取消", error: "错误",
  };

  // 新建配置档时先选模型厂商；创建后厂商与模型锁定，不再提供下拉切换。
  const PRESET_ORDER = ["agnes", "deepseek_flash", "deepseek_v4_pro", "openai", "custom"];
  const PROFILE_PRESETS = {
    agnes: {
      label: "Agnes 3.0 Flash", brand: "agnes", badge: "AG",
      summary: "Agnes 官方 Responses 直连；图片先做视觉转写再注入请求，支持缓存复用。",
      meta: "agnes-3.0-flash · https://apihub.agnes-ai.com",
      tags: ["免费档 10 RPM", "图片前置理解", "429 退避"],
      name: "Agnes Flash", provider_name: "agnes", provider_url: "https://apihub.agnes-ai.com",
      wire_api: "responses", model_codex: "agnes-3.0-flash", model_upstream: "agnes-3.0-flash",
      display_name: "Agnes 3.0 Flash", context_window: 512000, max_output_tokens: 65536,
      image_mode: "prepass", upstream_proxy: "http://127.0.0.1:1087",
      max_concurrent: 1, min_interval: 6.5, rpm_limit: 9, retries: 6,
      features: { namespace_flatten: true, reasoning_passthrough: true, tool_choice_fix: true, vision_prepass: true, auto_continue: true },
    },
    deepseek_flash: {
      label: "DeepSeek Flash", brand: "deepseek", badge: "DS",
      summary: "原生图片（含工具截图）直接发往 Responses 接口，不转写、不触发 Chat 桥。",
      meta: "deepseek-flash · https://api.deepseek.com",
      tags: ["原生图片", "1M 上下文", "不限速并发"],
      name: "DeepSeek Flash", provider_name: "deepseek", provider_url: "https://api.deepseek.com",
      wire_api: "responses", model_codex: "deepseek-flash", model_upstream: "deepseek-flash",
      display_name: "DeepSeek Flash", context_window: 1048576, max_output_tokens: 65536,
      image_mode: "native", upstream_proxy: "",
      max_concurrent: 4, min_interval: 0, rpm_limit: 0, retries: 4,
      features: { namespace_flatten: true, reasoning_passthrough: true, tool_choice_fix: true, vision_prepass: false, auto_continue: true },
    },
    deepseek_v4_pro: {
      label: "DeepSeek V4 Pro", brand: "deepseek", badge: "DS",
      summary: "纯文本模型：上下文中的图片替换为占位文本；支持服务端 web_search。",
      meta: "deepseek-v4-pro · https://api.deepseek.com",
      tags: ["纯文本", "服务端联网搜索", "1M 上下文"],
      name: "DeepSeek V4 Pro", provider_name: "deepseek", provider_url: "https://api.deepseek.com",
      wire_api: "responses", model_codex: "deepseek-v4-pro", model_upstream: "deepseek-v4-pro",
      display_name: "DeepSeek V4 Pro", context_window: 1048576, max_output_tokens: 65536,
      image_mode: "strip", upstream_proxy: "",
      max_concurrent: 4, min_interval: 0, rpm_limit: 0, retries: 4,
      features: { namespace_flatten: true, reasoning_passthrough: true, tool_choice_fix: true, vision_prepass: false, auto_continue: true },
    },
    openai: {
      label: "OpenAI 兼容", brand: "openai", badge: "AI",
      summary: "自行填写 Provider URL、模型名与 Key；可选 Responses 或 Chat 桥接。",
      meta: "自定义 URL · 自选模型",
      tags: ["自填 URL", "自填模型", "协议可选"],
      name: "OpenAI 兼容", provider_name: "openai", provider_url: "",
      wire_api: "responses", model_codex: "", model_upstream: "", display_name: "",
      context_window: 512000, max_output_tokens: 65536, image_mode: "native", upstream_proxy: "",
      max_concurrent: 4, min_interval: 0, rpm_limit: 0, retries: 4,
      features: { namespace_flatten: true, reasoning_passthrough: true, tool_choice_fix: true, vision_prepass: false, auto_continue: true },
    },
    custom: {
      label: "Custom 自定义", brand: "custom", badge: "CU",
      summary: "通用兼容配置：自行填写 URL 与模型，沿用默认清洗与限流参数。",
      meta: "自定义 URL · 自选模型",
      tags: ["自填 URL", "自填模型", "通用清洗"],
      name: "自定义配置", provider_name: "custom", provider_url: "",
      wire_api: "responses", model_codex: "", model_upstream: "", display_name: "",
      context_window: 512000, max_output_tokens: 65536, image_mode: "prepass", upstream_proxy: "",
      max_concurrent: 1, min_interval: 6.5, rpm_limit: 9, retries: 6,
      features: { namespace_flatten: true, reasoning_passthrough: true, tool_choice_fix: true, vision_prepass: true, auto_continue: true },
    },
  };
  // 创建后锁定的字段：厂商一律锁定；内置预设额外锁定 provider 与模型身份，DeepSeek 还锁定协议和图片模式。
  const PRESET_LOCKED_FIELDS = {
    agnes: ["vendor_preset", "provider_name", "provider_url", "model_codex", "model_upstream"],
    deepseek_flash: ["vendor_preset", "provider_name", "provider_url", "model_codex", "model_upstream", "wire_api", "image_mode"],
    deepseek_v4_pro: ["vendor_preset", "provider_name", "provider_url", "model_codex", "model_upstream", "wire_api", "image_mode"],
    openai: ["vendor_preset"],
    custom: ["vendor_preset"],
  };

  function normalizePreset(profile) {
    const p = String((profile && profile.vendor_preset) || "").trim().toLowerCase();
    if (PROFILE_PRESETS[p]) return p;
    const url = String((profile && profile.provider_url) || "").toLowerCase();
    const model = String((profile && (profile.model_codex || profile.model_upstream)) || "").toLowerCase();
    if (p.startsWith("deepseek") || url.includes("deepseek.com")) {
      return /pro/.test(model) ? "deepseek_v4_pro" : "deepseek_flash";
    }
    if (p === "agnes" || url.includes("agnes-ai.com")) return "agnes";
    return "custom";
  }

  function syncVendorUI(presetKey) {
    const preset = PROFILE_PRESETS[presetKey] || PROFILE_PRESETS.custom;
    const locked = new Set(PRESET_LOCKED_FIELDS[presetKey] || ["vendor_preset"]);
    $("f_vendor_preset").value = presetKey;
    const badge = $("f_vendor_badge");
    badge.textContent = preset.badge + " · " + preset.label;
    badge.className = "vendor-chip " + preset.brand;
    $("f_vendor_note").textContent = locked.size > 1
      ? "模型与厂商已锁定 · 更换请新建"
      : "厂商已锁定 · 更换请新建";
    ["provider_name", "provider_url", "model_codex", "model_upstream", "wire_api", "image_mode"].forEach((name) => {
      const el = $("f_" + name);
      if (!el) return;
      const isLocked = locked.has(name);
      if (el.tagName === "SELECT") el.disabled = isLocked;
      else el.readOnly = isLocked;
      const field = el.closest(".field");
      if (field) field.classList.toggle("locked", isLocked);
    });
    const imgSel = $("f_image_mode");
    if (imgSel) {
      Array.from(imgSel.options).forEach((opt) => {
        if (presetKey === "agnes") opt.disabled = opt.value === "native" || opt.value === "strip";
        else if (presetKey === "deepseek_flash") opt.disabled = opt.value !== "native";
        else if (presetKey === "deepseek_v4_pro") opt.disabled = opt.value !== "strip";
        else opt.disabled = false;
      });
      if (presetKey === "deepseek_flash") imgSel.value = "native";
      if (presetKey === "deepseek_v4_pro") imgSel.value = "strip";
    }
    if (presetKey === "deepseek_flash" || presetKey === "deepseek_v4_pro") {
      $("f_wire_api").value = "responses";
    }
    if (presetKey === "agnes" && imgSel && !["prepass", "bridge"].includes(imgSel.value)) {
      imgSel.value = "prepass";
    }
    const visionLabel = $("f_vision_prepass") && $("f_vision_prepass").closest("label");
    if (visionLabel) visionLabel.hidden = presetKey === "deepseek_flash" || presetKey === "deepseek_v4_pro";
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function fmtTime(ts) {
    if (!ts) return "--:--:--";
    const d = new Date(Number(ts) * 1000);
    return d.toLocaleTimeString("zh-CN", { hour12: false });
  }

  function fmtDuration(ms) {
    const n = Number(ms || 0);
    if (n < 1000) return n + "ms";
    return (n / 1000).toFixed(2) + "s";
  }

  function toast(message, type) {
    const el = $("toast");
    el.textContent = message;
    el.className = "toast show" + (type ? " " + type : "");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.className = "toast"; }, 3200);
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      return true;
    } catch (_) {
      return false;
    }
  }

  async function bridge(method, params) {
    try {
      return await window.CodexSpring.call(method, params || {});
    } catch (err) {
      toast((method || "调用") + "失败：" + (err.message || err), "error");
      throw err;
    }
  }

  function updateStatus(data) {
    const status = data.status || "stopped";
    $("statusText").textContent = (statusNames[status] || status) +
      (data.active_requests ? " · " + data.active_requests + " 请求" : "");
    $("statusDot").className = "status-dot " + status;
    $("portText").textContent = data.port || "-";
    $("profileText").textContent = (data.profile && data.profile.name) || data.profile_id || "-";
    $("modelText").textContent = (data.profile && data.profile.model_codex) || "-";
    $("btnStart").disabled = status === "running" || status === "starting";
    $("btnStop").disabled = status === "stopped" || status === "stopping";
    $("btnRestart").disabled = status === "starting" || status === "stopping";
  }

  async function refreshState() {
    try {
      updateStatus(await bridge("get_state"));
    } catch (_) {}
  }

  function renderProfiles() {
    const list = $("profileList");
    list.innerHTML = state.profiles.map((p) => `
      <div class="profile-card ${p.id === state.selectedProfileId ? "active" : ""}" data-profile-id="${esc(p.id)}">
        <div class="pc-name">${esc(p.name || p.id)} ${p.is_active ? "· 当前" : ""}</div>
        <div class="pc-meta">${esc(p.model_codex || "-")} · ${esc(p.provider_name || "-")}</div>
      </div>`).join("");
    list.querySelectorAll(".profile-card").forEach((el) => {
      el.addEventListener("click", () => selectProfile(el.dataset.profileId));
    });
  }

  function fillForm(profile) {
    if (!profile) return;
    const presetValue = normalizePreset(profile);
    const defaultImageMode = presetValue === "deepseek_flash" ? "native"
      : presetValue === "deepseek_v4_pro" ? "strip" : "prepass";
    const values = {
      f_id: profile.id || "", f_name: profile.name || "",
      f_provider_name: profile.provider_name || "", f_provider_url: profile.provider_url || "",
      f_api_key: "", f_model_codex: profile.model_codex || "",
      f_model_upstream: profile.model_upstream || profile.model_codex || "",
      f_display_name: profile.display_name || "", f_wire_api: profile.wire_api || "responses",
      f_context_window: profile.context_window || 512000,
      f_max_output_tokens: profile.max_output_tokens || 65536,
      f_image_mode: profile.image_mode || defaultImageMode,
      f_upstream_proxy: profile.upstream_proxy || "",
      f_max_concurrent: profile.max_concurrent != null ? profile.max_concurrent : 1,
      f_min_interval: profile.min_interval != null ? profile.min_interval : 6.5,
      f_rpm_limit: profile.rpm_limit != null ? profile.rpm_limit : 9,
      f_retries: profile.retries || 6,
    };
    Object.entries(values).forEach(([id, value]) => { const el = $(id); if (el) el.value = value; });
    const features = profile.features || {};
    [
      ["f_namespace_flatten", "namespace_flatten"],
      ["f_reasoning_passthrough", "reasoning_passthrough"],
      ["f_tool_choice_fix", "tool_choice_fix"],
      ["f_vision_prepass", "vision_prepass"],
      ["f_auto_continue", "auto_continue"],
    ].forEach(([id, key]) => { $(id).checked = features[key] !== false; });
    syncVendorUI(presetValue);
    state.revealedKey = false;
    $("f_api_key").type = "password";
    $("f_api_key").placeholder = profile.has_key ? "已保存，留空表示不修改" : "请输入 API Key";
    $("btnRevealKey").textContent = "显示";
    $("keyHint").textContent = profile.has_key ? "已保存：" + (profile.masked_key || "") : "未设置";
  }

  async function selectProfile(id) {
    state.selectedProfileId = id;
    renderProfiles();
    try {
      const profile = await bridge("get_profile", { profile_id: id });
      state.currentProfile = profile;
      fillForm(profile);
    } catch (_) {}
  }

  async function refreshProfiles() {
    try {
      const data = await bridge("list_profiles");
      state.profiles = data.profiles || [];
      state.activeProfileId = data.active_profile_id || "";
      if (!state.profiles.some((p) => p.id === state.selectedProfileId)) {
        state.selectedProfileId = state.activeProfileId || (state.profiles[0] && state.profiles[0].id);
      }
      renderProfiles();
      await selectProfile(state.selectedProfileId);
    } catch (_) {}
  }

  function formToProfile() {
    const base = state.currentProfile || {};
    const num = (id, fallback) => {
      const v = Number($(id).value);
      return Number.isFinite(v) ? v : fallback;
    };
    return {
      ...base,
      id: $("f_id").value || undefined,
      name: $("f_name").value,
      vendor_preset: $("f_vendor_preset").value,
      provider_name: $("f_provider_name").value,
      provider_url: $("f_provider_url").value,
      api_key: $("f_api_key").value,
      wire_api: $("f_wire_api").value,
      model_codex: $("f_model_codex").value,
      model_upstream: $("f_model_upstream").value,
      display_name: $("f_display_name").value,
      context_window: num("f_context_window", 512000),
      max_output_tokens: num("f_max_output_tokens", 65536),
      image_mode: $("f_image_mode").value,
      max_concurrent: num("f_max_concurrent", 1),
      min_interval: num("f_min_interval", 6.5),
      rpm_limit: num("f_rpm_limit", 9),
      retries: num("f_retries", 6),
      upstream_proxy: $("f_upstream_proxy").value,
      features: {
        namespace_flatten: $("f_namespace_flatten").checked,
        reasoning_passthrough: $("f_reasoning_passthrough").checked,
        tool_choice_fix: $("f_tool_choice_fix").checked,
        vision_prepass: $("f_vision_prepass").checked,
        auto_continue: $("f_auto_continue").checked,
      },
    };
  }

  function missingRequiredLabels() {
    const required = [
      ["f_name", "显示名称"],
      ["f_provider_url", "Provider URL"],
      ["f_model_codex", "Codex 模型名"],
      ["f_model_upstream", "上游模型名"],
    ];
    return required.filter(([id]) => !String($(id).value || "").trim()).map(([, label]) => label);
  }

  async function saveProfile(showToast) {
    const missing = missingRequiredLabels();
    if (missing.length) {
      toast("请先填写：" + missing.join("、"), "error");
      return null;
    }
    const profile = formToProfile();
    const saved = await bridge("save_profile", { profile: profile });
    state.currentProfile = saved;
    state.selectedProfileId = saved.id;
    $("f_id").value = saved.id;
    $("keyHint").textContent = saved.has_key ? "已保存：" + saved.masked_key : "未设置";
    await refreshProfiles();
    if (showToast !== false) toast("配置已保存", "ok");
    return saved;
  }

  async function applyProfile() {
    const saved = await saveProfile(false);
    if (!saved) return;
    const result = await bridge("apply_profile", { profile_id: saved.id });
    if (result && result.ok === false) {
      toast("应用失败：" + (result.error || "已回滚"), "error");
      return;
    }
    toast("已同步 Codex 并重启代理；请完全退出重开 Codex 并新开会话（旧会话仍绑定创建时的模型提供方）", "ok");
    await refreshState();
    await refreshProfiles();
  }

  async function testConnection() {
    const profile = formToProfile();
    if (!profile.provider_url || !profile.model_codex) {
      toast("请先填写 Provider URL 和模型名", "error");
      return;
    }
    const result = await bridge("test_profile", { profile_id: profile.id || null, profile });
    if (result.ok) toast("连接成功 · " + fmtDuration(result.duration_ms), "ok");
    else toast("连接失败 " + (result.status_code || "") + "：" + (result.error || ""), "error");
  }

  function requestMatches(req) {
    const q = state.search.trim().toLowerCase();
    if (q) {
      const blob = JSON.stringify(req.events || []).toLowerCase();
      if (!blob.includes(q)) return false;
    }
    if (state.filter === "errors") {
      return ["upstream_error", "rate_limited", "stream_incomplete", "error", "cancelled"].includes(req.status);
    }
    if (state.filter === "429") {
      return (req.events || []).some((e) => e.type === "retry.429");
    }
    if (state.filter === "slow") {
      return Number(req.duration_ms || 0) >= 5000;
    }
    if (state.filter === "tools") {
      return (req.events || []).some((e) => ["tool.namespace.flattened", "auto_continue.started"].includes(e.type));
    }
    return true;
  }

  function ingestEvents(events) {
    events.forEach((event) => {
      const id = event.request_id;
      if (!id) return;
      let req = state.requests.get(id);
      if (!req) {
        req = { id, started: Number(event.ts || Date.now() / 1000), status: "running", events: [], seen: new Set() };
        state.requests.set(id, req);
      }
      if (req.seen.has(event.id)) return;
      req.seen.add(event.id);
      req.events.push(event);
      req.provider = event.provider || req.provider;
      req.model = event.model || req.model;
      req.path = event.path || req.path;
      req.method = event.method || req.method;
      if (event.type === "request.started") {
        req.started = Number(event.ts || req.started);
        req.bodyBytes = event.data && event.data.body_bytes;
      }
      if (event.type === "request.finished") {
        req.status = event.status || req.status;
        req.duration_ms = event.duration_ms || req.duration_ms;
        req.responseCode = event.data && event.data.response_code;
        req.link = event.data && event.data.link;
        req.summary = event.message || req.summary;
      } else if (req.status === "running" && event.status && event.status !== "running") {
        req.status = event.status;
      }
      if (event.type === "stream.output.started" && event.data && event.data.link) {
        req.link = event.data.link;
      }
      if (event.type === "retry.429") req.summary = "上游 429，正在退避";
      if (event.type === "auto_continue.started") req.summary = "空回合自动续跑";
      if (event.type === "upstream.attempt.finished" && event.status === "upstream_error") {
        req.summary = event.message || req.summary;
      }
    });
    if (state.requests.size > 1000) {
      const ids = [...state.requests.values()].sort((a, b) => b.started - a.started).slice(1000).map((r) => r.id);
      ids.forEach((id) => state.requests.delete(id));
    }
  }

  function rowSummary(req) {
    return esc(req.summary || (req.responseCode ? "HTTP " + req.responseCode : "等待上游响应"));
  }

  function rowInner(req) {
    const badge = esc(requestStatusNames[req.status] || req.status || "运行中");
    const status = esc(req.status || "running");
    const summary = rowSummary(req);
    return `
      <span class="mono">${fmtTime(req.started)}</span>
      <span><span class="badge ${status}">${badge}</span></span>
      <span class="mono">${fmtDuration(req.duration_ms)}</span>
      <span class="mono" title="${esc(req.path)}">${esc(req.path || "-")}</span>
      <span title="${esc(req.model)}">${esc(req.model || "-")}</span>
      <span>${esc(req.provider || "-")}</span>
      <span title="${summary}">${esc(req.link ? req.link + " · " : "")}${summary}</span>`;
  }

  function createRow(req) {
    const row = document.createElement("div");
    row.className = "request-row";
    row.dataset.requestId = req.id;
    const main = document.createElement("div");
    main.className = "request-row-main";
    main.innerHTML = rowInner(req);
    main.addEventListener("click", () => {
      const id = row.dataset.requestId;
      state.detailRequestId = state.detailRequestId === id ? "" : id;
      state.detailSignature = "";
      renderRows();
    });
    row.appendChild(main);
    return row;
  }

  function renderRows() {
    const rows = [...state.requests.values()]
      .filter(requestMatches)
      .sort((a, b) => b.started - a.started)
      .slice(0, 400);
    const host = $("requestRows");
    if (!rows.length) {
      host.innerHTML = `<div class="empty">暂无请求。启动代理后，Codex 的请求会实时出现在这里。</div>`;
      state.rowNodes.clear();
      return;
    }
    const wanted = new Set(rows.map((r) => r.id));
    // 1) 移除不再显示的行
    for (const [id, node] of [...state.rowNodes.entries()]) {
      if (!wanted.has(id)) {
        node.remove();
        state.rowNodes.delete(id);
      }
    }
    // 2) 更新已有行 / 创建缺失行 / 按排序调整位置，全程不重建详情节点
    rows.forEach((req, index) => {
      let row = state.rowNodes.get(req.id);
      if (!row) {
        row = createRow(req);
        const main = row.querySelector(".request-row-main");
        if (main) main.dataset.sig = String(req.events.length) + "|" + req.status + "|" + (req.summary || "");
        state.rowNodes.set(req.id, row);
      } else {
        const main = row.querySelector(".request-row-main");
        const html = rowInner(req);
        if (main && main.dataset.sig !== String(req.events.length) + "|" + req.status + "|" + (req.summary || "")) {
          main.innerHTML = html;
          main.dataset.sig = String(req.events.length) + "|" + req.status + "|" + (req.summary || "");
        }
      }
      // 详情节点：展开则该行有，收起则移除；节点存在时不重写其内容
      let detail = row.querySelector(":scope > .request-detail");
      if (state.detailRequestId === req.id && !detail) {
        detail = document.createElement("div");
        detail.className = "request-detail";
        detail.id = "detailHost";
        row.appendChild(detail);
      } else if (state.detailRequestId !== req.id && detail) {
        detail.remove();
      }
      if (host.children[index] !== row) {
        host.insertBefore(row, host.children[index] || null);
      }
    });
    const emptyNode = host.querySelector(":scope > .empty");
    if (emptyNode) emptyNode.remove();
    // 3) 仅当展开的请求有实质变化时才重新拉取详情（避免轮询触发闪烁）
    if (state.detailRequestId && state.requests.has(state.detailRequestId)) {
      const req = state.requests.get(state.detailRequestId);
      const sig = [req.events.length, req.status, req.duration_ms, req.summary || ""].join("|");
      if (sig !== state.detailSignature) {
        state.detailSignature = sig;
        loadDetail(state.detailRequestId);
      }
    }
  }

  async function loadDetail(requestId) {
    const seq = ++state.detailLoadSeq;
    try {
      const detail = await bridge("get_request_detail", { request_id: requestId });
      // 竞态保护：只处理最新一次、且仍展开的请求
      if (seq !== state.detailLoadSeq || state.detailRequestId !== requestId) return;
      const row = state.rowNodes.get(requestId);
      if (!row) return;
      let host = row.querySelector(":scope > .request-detail");
      if (!host) {
        host = document.createElement("div");
        host.className = "request-detail";
        host.id = "detailHost";
        row.appendChild(host);
      }
      const events = detail.events || [];
      const timeline = events.map((e) => `
        <div class="timeline-item">
          <span class="mono t-time">${fmtTime(e.ts)}</span>
          <span class="t-body">
            <span class="t-type" title="${esc(e.type)}">${esc(e.type)}</span>
            <span class="t-msg" title="${esc(e.message)}">${esc(e.message || "-")}</span>
          </span>
          <span class="mono t-cost">${fmtDuration(e.duration_ms)}</span>
        </div>`).join("");
      const requestJson = JSON.stringify(detail.summary && detail.summary.request_summary || {}, null, 2);
      const responseJson = JSON.stringify(detail.summary && detail.summary.response_summary || {}, null, 2);
      const rawJson = JSON.stringify(detail, null, 2);
      host.innerHTML = `
        <div class="detail-grid">
          <div class="detail-card">
            <h4>事件时间线</h4>
            <div class="timeline">${timeline || '<div class="empty">无事件</div>'}</div>
          </div>
          <div>
            <div class="detail-card" style="margin-bottom:12px">
              <h4>请求摘要</h4><pre>${esc(requestJson)}</pre>
            </div>
            <div class="detail-card">
              <h4>响应摘要</h4><pre>${esc(responseJson)}</pre>
            </div>
          </div>
        </div>
        <div class="detail-card" style="margin-top:12px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <h4 style="margin:0">原始事件 JSON</h4>
            <button class="btn small" id="btnCopyRaw">复制 JSON</button>
          </div>
          <pre>${esc(rawJson)}</pre>
        </div>`;
      const copyBtn = host.querySelector("#btnCopyRaw");
      if (copyBtn) copyBtn.addEventListener("click", async () => {
        if (await copyText(rawJson)) toast("JSON 已复制", "ok");
      });
    } catch (_) {}
  }

  async function pollEvents() {
    if (state.polling) return;
    state.polling = true;
    try {
      const data = await bridge("get_events", {
        since_id: state.lastEventId,
        limit: 300,
        filters: { kind: "all", search: "" },
      });
      if (data.events && data.events.length) ingestEvents(data.events);
      state.lastEventId = data.last_id || state.lastEventId;
      renderRows();
    } catch (_) {}
    finally { state.polling = false; }
  }

  function renderPresetGrid() {
    $("presetGrid").innerHTML = PRESET_ORDER.map((key) => {
      const preset = PROFILE_PRESETS[key];
      const wide = key === "custom" ? " preset-wide" : "";
      return `<button type="button" class="preset-card${wide}" data-preset="${esc(key)}">
        <span class="preset-top">
          <span class="preset-brand ${esc(preset.brand)}">${esc(preset.badge)}</span>
          <span class="preset-name">${esc(preset.label)}</span>
        </span>
        <span class="preset-desc">${esc(preset.summary)}</span>
        <span class="preset-meta">${esc(preset.meta)}</span>
        <span class="preset-tags">${(preset.tags || []).map((tag) => `<span class="preset-tag">${esc(tag)}</span>`).join("")}</span>
      </button>`;
    }).join("");
    $("presetGrid").querySelectorAll(".preset-card").forEach((btn) => {
      btn.addEventListener("click", () => createProfileFromPreset(btn.dataset.preset));
    });
  }

  function openNewProfileModal() {
    renderPresetGrid();
    $("newProfileModal").hidden = false;
  }

  function closeNewProfileModal() {
    $("newProfileModal").hidden = true;
  }

  function uniqueProfileName(base) {
    const names = new Set(state.profiles.map((p) => String(p.name || "")));
    if (!names.has(base)) return base;
    for (let i = 2; i < 1000; i++) {
      if (!names.has(base + " " + i)) return base + " " + i;
    }
    return base + " " + Date.now();
  }

  async function createProfileFromPreset(presetKey) {
    const preset = PROFILE_PRESETS[presetKey];
    if (!preset) return;
    const profile = {
      name: uniqueProfileName(preset.name),
      vendor_preset: presetKey,
      provider_name: preset.provider_name,
      provider_url: preset.provider_url,
      wire_api: preset.wire_api || "responses",
      model_codex: preset.model_codex,
      model_upstream: preset.model_upstream,
      display_name: preset.display_name,
      context_window: preset.context_window,
      max_output_tokens: preset.max_output_tokens,
      image_mode: preset.image_mode,
      upstream_proxy: preset.upstream_proxy || "",
      max_concurrent: preset.max_concurrent,
      min_interval: preset.min_interval,
      rpm_limit: preset.rpm_limit,
      retries: preset.retries,
      features: { ...(preset.features || {}) },
    };
    try {
      const saved = await bridge("save_profile", { profile });
      closeNewProfileModal();
      await refreshProfiles();
      await selectProfile(saved.id);
      const manual = presetKey === "openai" || presetKey === "custom";
      toast("已创建「" + saved.name + "」" + (manual
        ? "：请填写 URL、模型名与 Key 后保存"
        : "：填写 API Key 后测试并保存"), "ok");
    } catch (_) {}
  }

  function bindEvents() {
    $("btnStart").addEventListener("click", async () => {
      await bridge("start_proxy", state.selectedProfileId ? { profile_id: state.selectedProfileId } : {});
      toast("代理已启动", "ok"); await refreshState();
    });
    $("btnStop").addEventListener("click", async () => {
      await bridge("stop_proxy"); toast("代理已停止"); await refreshState();
    });
    $("btnRestart").addEventListener("click", async () => {
      await bridge("restart_proxy", state.selectedProfileId ? { profile_id: state.selectedProfileId } : {});
      toast("代理已重启", "ok"); await refreshState();
    });
    $("btnOpenConfig").addEventListener("click", () => bridge("open_config_dir"));
    $("btnNewProfile").addEventListener("click", () => openNewProfileModal());
    $("btnCloseNewProfile").addEventListener("click", closeNewProfileModal);
    $("newProfileModal").addEventListener("click", (event) => {
      if (event.target === $("newProfileModal")) closeNewProfileModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !$("newProfileModal").hidden) closeNewProfileModal();
    });
    $("btnCopyProfile").addEventListener("click", async () => {
      const id = state.selectedProfileId;
      if (!id) return;
      const profile = await bridge("get_profile", { profile_id: id });
      const key = await bridge("reveal_api_key", { profile_id: id });
      delete profile.id;
      profile.name = (profile.name || "配置") + " 副本";
      profile.api_key = key.api_key || "";
      const saved = await bridge("save_profile", { profile });
      await refreshProfiles(); await selectProfile(saved.id); toast("配置档已复制", "ok");
    });
    $("btnDeleteProfile").addEventListener("click", async () => {
      const id = state.selectedProfileId;
      if (!id || !confirm("确定删除这个配置档？")) return;
      await bridge("delete_profile", { profile_id: id });
      state.selectedProfileId = ""; state.currentProfile = null;
      await refreshProfiles(); toast("配置档已删除");
    });
    $("btnRevealKey").addEventListener("click", () => {
      const input = $("f_api_key");
      if (!state.revealedKey) {
        input.type = "text";
        $("btnRevealKey").textContent = "隐藏";
        state.revealedKey = true;
      } else {
        input.type = "password";
        input.value = "";
        $("btnRevealKey").textContent = "显示";
        state.revealedKey = false;
      }
    });
    $("btnCopyKey").addEventListener("click", async () => {
      const id = $("f_id").value;
      if (!id) { toast("请先保存配置", "error"); return; }
      const key = (await bridge("copy_api_key", { profile_id: id })).api_key || "";
      if (key && await copyText(key)) toast("Key 已复制", "ok");
      else toast("复制失败", "error");
    });
    $("btnTestKey").addEventListener("click", testConnection);
    $("btnApplyQuick").addEventListener("click", async () => { try { await saveProfile(true); } catch (_) {} });
    $("btnSaveProfile").addEventListener("click", async () => { try { await saveProfile(true); } catch (_) {} });
    $("btnApplyProfile").addEventListener("click", async () => { try { await applyProfile(); } catch (_) {} });
    $("btnRestoreCodex").addEventListener("click", async () => {
      const confirmed = confirm(
        "确定还原 Codex？\n\n" +
        "将清除 Codex 的登录态与所有 API Key 配置：\n" +
        "· 运行 codex logout，清除系统钥匙串里的 ChatGPT 登录凭证\n" +
        "· 删除 auth.json（回到未登录状态）\n" +
        "· config.toml 中移除 forced_login_method / preferred_auth_method\n" +
        "  以及所有 provider 的 experimental_bearer_token\n" +
        "· 移除指向本地中转的 provider 配置与 model / model_provider /\n" +
        "  model_catalog_json 覆盖，恢复官方 ChatGPT 默认模型\n" +
        "· 若仍有自定义 provider，写入 requires_openai_auth = true\n\n" +
        "原文件会先备份到配置目录。还原后请完全退出并重新打开 Codex 才会生效。"
      );
      if (!confirmed) return;
      try {
        const data = await bridge("restore_codex", {});
        const logout = (data && data.logout) || {};
        if (logout.ok) {
          toast("已还原 Codex：已登出并清除 API Key 与中转配置，重新打开 Codex 后需重新登录（官方默认模型）", "ok");
        } else if (logout.skipped) {
          toast("已清除配置与中转路由并删除 auth.json；未运行 codex logout（" + (logout.reason || "codex CLI 不可用") + "），钥匙串凭证可能未清，请重启 Codex", "ok");
        } else {
          toast("API Key 与中转配置已清除，但 codex logout 失败：" + (logout.message || logout.reason || "未知错误"), "error");
        }
        await refreshState();
      } catch (err) {
        toast("还原失败：" + (err && err.message ? err.message : err), "error");
      }
    });

    document.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        state.filter = chip.dataset.filter || "all";
        renderRows();
      });
    });
    $("searchBox").addEventListener("input", (e) => { state.search = e.target.value || ""; renderRows(); });
    $("btnClearEvents").addEventListener("click", async () => {
      await bridge("clear_events");
      state.requests.clear(); state.rowNodes.clear();
      state.detailRequestId = ""; state.detailSignature = ""; state.detailLoadSeq++;
      state.lastEventId = "";
      renderRows(); toast("事件已清空");
    });
    $("btnExportEvents").addEventListener("click", async () => {
      const result = await bridge("export_events", {});
      toast("已导出 " + result.count + " 条事件：" + result.path, "ok");
    });
  }

  bindEvents();
  refreshState().then(refreshProfiles);
  setInterval(refreshState, 2000);
  setInterval(pollEvents, 300);
})();
