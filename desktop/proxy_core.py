#!/usr/bin/env python3
"""
Agnes <-> Codex 映射代理

解决两个 Codex 侧无法规避的兼容问题：

1. 模型名映射
   Agnes 只认自己的模型名（如 agnes-3.0-flash）。Codex 会把 config 里的
   model 名原样发出去。本代理把任意模型名映射为 AGNES_MODEL。

2. namespace 工具降级
   Codex 0.174 会发送 {"type":"namespace","name":...,"tools":[...]} 这种新型工具，
   Agnes 的 schema 只接受 function / web_search_preview / code_interpreter / mcp。
   本代理把 namespace 工具展平成一串独立的 function 工具，并把模型返回的
   namespace 形式的 tool_call 重新包装回 namespace 形式，语义保持不变。

用法:
    python3 agnes_proxy.py [--port 15721] [--model agnes-3.0-flash]
"""

import argparse
import base64
import hashlib
import json
import os
import random
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import weakref
from collections import OrderedDict, deque
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "https://apihub.agnes-ai.com"
DEFAULT_MODEL = "agnes-3.0-flash"
DEFAULT_PORT = 15721

# Codex 可能发来的模型名 -> Agnes 实际模型名
MODEL_ALIASES = {
    "gpt-5.2": DEFAULT_MODEL,
    "gpt-5.2-codex": DEFAULT_MODEL,
    "gpt-5.3-codex": DEFAULT_MODEL,
    "gpt-5.4": DEFAULT_MODEL,
    "gpt-5.5": DEFAULT_MODEL,
    "gpt-5.6-terra": DEFAULT_MODEL,
    "gpt-6.2-sol": DEFAULT_MODEL,
}

# Agnes 认识的工具类型
SUPPORTED_TOOL_TYPES = {"function", "web_search_preview", "code_interpreter", "mcp"}

# ---- 空回合防护 ----
# 注入到 instructions 的回合规则（防：从源头减少空回合）
TURN_RULE = ("\n\n[回合规则] 每个回合结束时，必须么已调用工具、要么已向用户输出实质内容"
             "（进展、结果或下一步）。严禁输出空消息、或只说一句过渡语就结束回合；"
             "任务未完成时继续调用工具。")
TURN_RULE_MARK = "[回合规则]"

# 自动续跑时追加的用户消息（治：空响应被丢弃后带着它重发）
NUDGE_MSG = ("[系统提示] 你上一轮没有输出任何内容就结束了回合。请继续执行当前任务："
             "要么调用工具继续工作，要么向用户简要汇报当前进展与下一步。")
# 第二种卡住形态：模型没空输出，而是写了一整段交接摘要/计划后收工（真实案例：
# 1870 token 的 CONTEXT CHECKPOINT + 6 步执行计划，finish_reason=stop，零工具调用）。
PLAN_NUDGE_MSG = ("[系统提示] 你上一轮只输出了交接摘要或执行计划，没有调用任何工具。"
                  "请立即开始执行：直接调用工具完成计划中的第一步，不要再复述计划或摘要。")
# 第三种卡住形态：只输出一句"我先去定位/继续/收到，我继续"的过渡承诺，零工具调用。
# 真实案例：flash 在带图长任务里连续输出"先定位这个场景"「继续。先定位这个场景」，
# 每轮 8~14 token、零工具调用，直到第 4 轮才真正动手。短句既非空也非长计划，旧判定漏掉。
STALL_NUDGE_MSG = ("[系统提示] 你连续几轮只说要做什么（\"我先定位/继续/收到，我继续\"），"
                   "却没有真正调用任何工具。现在立即调用工具执行第一步，"
                   "不要再输出任何\"我将要/先去/继续\"的过渡语。")
AUTO_CONTINUE_MAX = 2  # 单个客户端请求最多自动续跑次数（空回合/计划回合/承诺回合共享）

# 推理块回传策略（2026-12-10 修正）
# ------------------------------------------------------------------
# 旧行为：直连路径也无条件剥离 reasoning item，理由是"保留会撑大 prompt
# 并让 flash 复读承诺不执行"。这个判断是错的：
#   - OpenAI 官方《推理最佳实践》要求多轮工具调用时回传 reasoning item
#     （至少保留最后一条函数调用与上一用户消息之间的全部推理项），
#     否则模型每轮都要重新推理，函数调用质量下降、token 上升。
#   - OpenAI 的 Codex agent loop 本身就是无状态 + 原样回传 encrypted_content。
#   - 行业共识（火山引擎 FAQ / litellm 事故报告）：不回传思考块不报任何错，
#     但静默降智——多轮工具调用随轮数增加而变差、"忘记刚才的计划"。
#   - 2026-12-10 实测：Agnes /v1/responses 完整接受 Codex 形态的 reasoning
#     item（含 encrypted_content + reasoning_text content），HTTP 200 且
#     响应继续产出 reasoning。SGLang 状态编码不绑组织，无跨账号解密问题。
# 现在默认**原样回传** reasoning item（含 encrypted_content、content、id、
# summary），只剥掉 Agnes 不需要的私有字段 internal_chat_message_metadata_passthrough。
# 回退开关：AGNES_DROP_REASONING=1 恢复旧的"全部丢弃"行为。
# 注意 Chat 协议桥（bridge 模式）仍按旧逻辑丢弃——那条路径会转成 thinking
# part 触发 role 校验 400，与直连路径不同。
DROP_REASONING = os.environ.get("AGNES_DROP_REASONING", "0") == "1"
KEEP_BRIDGE_REASONING = os.environ.get("AGNES_KEEP_BRIDGE_REASONING", "0") == "1"

# ---- 图片处理策略（2026-12-08 重构）----
# prepass（默认）：有图时先用 /v1/chat/completions 做一次性图片理解，把返回的
#   文字描述注入原 input 的 text part，随后整条请求仍走 /v1/responses 直连。
#   工具调用/流式/SSE 全程原生 Responses，不再做协议桥与 SSE 转写。
# bridge（旧）：整条会话切 Chat + SSE 转回 Responses。带图长任务易"承诺不执行"。
IMAGE_MODE = os.environ.get("AGNES_IMAGE_MODE", "prepass").lower()
# 供应商协议风格：
#   agnes    — 现有兼容层（严格 input 白名单、namespace 展平、web_search 改名、prepass 视觉转写）
#   deepseek — 原生 Responses 直通 /responses（去掉 Codex 的 /v1 前缀），保留 custom
#              apply_patch / web_search / tool_search / deepseek_* 工具与 input_image，
#              item 白名单按 DeepSeek 文档（支持 custom_tool_call(_output) / web_search_call
#              / tool_search_call(_output) / reasoning）
PROVIDER_STYLE = "agnes"
IMAGE_OMIT_TEXT = "[图片已省略：当前模型不支持图片输入]"
DEEPSEEK_INPUT_ITEMS = {
    "message", "function_call", "function_call_output",
    "custom_tool_call", "custom_tool_call_output", "reasoning",
    "web_search_call", "tool_search_call", "tool_search_output",
}
DEEPSEEK_REASONING_FIELDS = ("type", "id", "content")
# 图片理解用的提示词：只提取客观信息，禁止承诺/计划，避免污染主会话的"承诺不执行"
VISION_PROMPT = (
    "请用中文详细描述这张图片的内容，供另一个只能看到文字的 AI 助手继续执行任务。"
    "要求：\n"
    "1. 如果是界面截图，逐字抄录所有可见文字（标题、按钮、标签、报错），"
    "并说明哪些元素重叠/遮挡/错位；\n"
    "2. 如果是代码截图，逐行完整抄录代码；\n"
    "3. 如果是图表/文档，列出关键数据与结论；\n"
    "4. 只描述图片里客观存在的内容。不要说'我会/我先/接下来'，不要提建议或下一步计划。"
)
VISION_CACHE = OrderedDict()   # 内容指纹 -> 描述文本（同一张图换 URL/路径也命中）
VISION_CACHE_MAX = 64
VISION_TIMEOUT = 60
# 转写失败时给主模型的明确指令：不是"无法解析"这种死结论，而是可执行的重试提示。
VISION_FAIL_MSG = (
    "[未读到图] 视觉转写失败（上游连接错误/超时），本条没有可用的画面信息。"
    "请重新调用 view_image 重新读取这张图；不要依据文件名、路径或常识猜测画面内容。"
)
VISION_FINGERPRINT_MAX = 12 * 1024 * 1024  # 内容哈希最多读 12MB，防止超大图卡住

# 需要改名映射的工具类型: codex 名 -> agnes 认的 名
TOOL_TYPE_RENAMES = {
    "web_search": "web_search_preview",
    "web_search_preview": "web_search_preview",
    "web_search_2025_08_26": "web_search_preview",
}

_lock = threading.Lock()
_stats = {"requests": 0, "mapped_models": 0, "flattened_tools": 0, "errors": 0}

# ---- 速率控制：避免触发 Agnes 429 ----
# Agnes 免费档文本模型 10 RPM（Enterprise 20 RPM）。默认留 1 次余量：
# 60 秒滑动窗口内最多 9 次上游请求；min_interval 6.5s 同时兜底平滑间隔。
RATE_MIN_INTERVAL = float(os.environ.get("AGNES_MIN_INTERVAL", "6.5"))   # 两次上游请求的最小间隔(秒)
RATE_MAX_CONCURRENT = int(os.environ.get("AGNES_MAX_CONCURRENT", "1"))   # 上游最大并发
RATE_RPM_LIMIT = int(os.environ.get("AGNES_RPM_LIMIT", "9"))             # 60s 滑动窗口上限(<=0 关闭)
RATE_RPM_WINDOW = 60.0                                                   # 滑动窗口(秒)
RATE_MAX_RETRIES = int(os.environ.get("AGNES_RETRIES", "6"))             # 429/5xx 最大重试次数

_rate_lock = threading.Lock()
_rate_last = [0.0]
_rate_slots = threading.BoundedSemaphore(RATE_MAX_CONCURRENT)
_rpm_times = deque()   # 滑动窗口内已发出的上游请求时间戳(monotonic)

# 全局冷却（借鉴 litellm 的 provider cooldown）：一旦撞 429，所有并发请求
# 一齐暂停到冷却期结束，避免重试风暴轮流撞限流。
_cooldown_until = [0.0]

# ---- 上游网络出口 ----
# WorkBuddy/CodeBuddy 拉起的 shell 会注入 HTTPS_PROXY(127.0.0.1:51178)，
# 该内置代理对 apihub 的 TLS 握手会直接 EOF。固定走本机 1087 代理（Clash），
# 实测图片理解与 responses 直连都正常。可用 AGNES_PROXY 覆盖。
UPSTREAM_PROXY = os.environ.get("AGNES_PROXY", "http://127.0.0.1:1087")
if UPSTREAM_PROXY:
    _opener = urllib.request.build_opener(urllib.request.ProxyHandler({
        "http": UPSTREAM_PROXY, "https": UPSTREAM_PROXY,
    }))
else:
    _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Console runtime binding and structured events
# ---------------------------------------------------------------------------
# One proxy server owns one Runtime at a time.  The GUI controller always stops
# the old server before binding a different Runtime, so these module-level
# values are only a compatibility bridge for the historical helper functions.
CURRENT_RUNTIME = None
FORCE_CHAT_BRIDGE = False
_thread_ctx = threading.local()
_request_counter = 0
_request_counter_lock = threading.Lock()


class ProxyStopped(Exception):
    """代理已停止：在途请求必须立刻放弃，不再向上游发新请求。"""


# 记录所有正在被读取的上游响应。weakref 让读完后的 resp 自动出集合，
# controller.stop() 遍历它主动 close()，打断阻塞在 resp.read() 的 handler。
_active_responses = weakref.WeakSet()
_active_responses_lock = threading.Lock()


def _track_resp(resp):
    with _active_responses_lock:
        _active_responses.add(resp)
    return resp


def close_all_upstream_responses():
    """供 controller.stop() 调用：关闭所有在途上游响应，打断 read() 阻塞。"""
    with _active_responses_lock:
        resps = list(_active_responses)
    for resp in resps:
        try:
            resp.close()
        except Exception:
            pass
    return len(resps)


def current_stop_event():
    """当前请求所属那一代 runtime 的停止信号（CLI 独立运行时为 None）。"""
    rt = getattr(_thread_ctx, "runtime", None) or CURRENT_RUNTIME
    return getattr(rt, "stop_event", None)


def _is_stopped():
    ev = current_stop_event()
    return bool(ev is not None and ev.is_set())


def _sleep_or_stop(seconds):
    """可中断睡眠。返回 True 表示期间代理被停止，调用方应立即放弃。"""
    ev = current_stop_event()
    if ev is None:
        time.sleep(seconds)
        return False
    return bool(ev.wait(seconds))


def _raise_if_stopped():
    if _is_stopped():
        raise ProxyStopped("proxy stopped while request in flight")


def _new_request_id():
    global _request_counter
    with _request_counter_lock:
        _request_counter += 1
        n = _request_counter
    return "req_%s_%03d" % (time.strftime("%Y%m%d_%H%M%S"), n)


def bind_runtime(rt):
    """Bind a Runtime snapshot to this proxy process."""
    global CURRENT_RUNTIME, FORCE_CHAT_BRIDGE, UPSTREAM, DEFAULT_MODEL, MODEL_ALIASES
    global DROP_REASONING, KEEP_BRIDGE_REASONING, IMAGE_MODE, VISION_CACHE, PROVIDER_STYLE
    global RATE_MIN_INTERVAL, RATE_MAX_CONCURRENT, RATE_MAX_RETRIES
    global RATE_RPM_LIMIT, RATE_RPM_WINDOW, _rpm_times
    global UPSTREAM_PROXY, _opener, _cooldown_until, _rate_last, _rate_slots
    global _stats, AUTO_CONTINUE_MAX

    CURRENT_RUNTIME = rt
    FORCE_CHAT_BRIDGE = (rt.wire_api or "responses").lower() == "chat"
    UPSTREAM = rt.upstream.rstrip("/")
    PROVIDER_STYLE = getattr(rt, "provider_style", "agnes") or "agnes"
    if PROVIDER_STYLE == "deepseek" and UPSTREAM.endswith("/v1"):
        # DeepSeek base_url 是 https://api.deepseek.com（/responses、/chat/completions、/models 无 /v1）
        UPSTREAM = UPSTREAM[:-3].rstrip("/")
    DEFAULT_MODEL = rt.model_upstream
    MODEL_ALIASES = dict(rt.model_aliases)
    DROP_REASONING = rt.drop_reasoning
    KEEP_BRIDGE_REASONING = rt.keep_bridge_reasoning
    IMAGE_MODE = (rt.image_mode or "").lower()
    if not IMAGE_MODE:
        if PROVIDER_STYLE == "deepseek":
            IMAGE_MODE = "native" if "flash" in (rt.model_upstream or "").lower() else "strip"
        else:
            IMAGE_MODE = "prepass"
    VISION_CACHE = rt.vision_cache
    RATE_MIN_INTERVAL = float(rt.min_interval)
    RATE_MAX_CONCURRENT = max(1, int(rt.max_concurrent))
    RATE_RPM_LIMIT = int(getattr(rt, "rpm_limit", 9) or 0)
    RATE_RPM_WINDOW = 60.0
    RATE_MAX_RETRIES = max(1, int(rt.retries))
    UPSTREAM_PROXY = rt.upstream_proxy or None
    AUTO_CONTINUE_MAX = rt.auto_continue_max
    if UPSTREAM_PROXY:
        _opener = urllib.request.build_opener(urllib.request.ProxyHandler({
            "http": UPSTREAM_PROXY, "https": UPSTREAM_PROXY,
        }))
    else:
        _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    _cooldown_until = [float(rt.cooldown_until or 0.0)]
    _rate_last = [0.0]
    _rate_slots = threading.BoundedSemaphore(RATE_MAX_CONCURRENT)
    _rpm_times = deque()
    _stats = rt.stats


def _upstream_url(path=""):
    """拼接上游地址。DeepSeek 的端点不带 /v1 前缀（Codex 会发 /v1/responses 等），
    这里统一去掉前导 /v1；其他供应商保持原样透传。"""
    p = path or ""
    if PROVIDER_STYLE == "deepseek":
        if p.startswith("/v1/"):
            p = p[3:]
        elif p == "/v1":
            p = ""
    return UPSTREAM + p


def set_request_context(runtime, request_id, method, path, event_bus=None):
    _thread_ctx.runtime = runtime
    _thread_ctx.request_id = request_id
    _thread_ctx.method = method
    _thread_ctx.path = path
    _thread_ctx.event_bus = event_bus or getattr(runtime, "event_bus", None)
    _thread_ctx.provider = runtime.provider_name
    _thread_ctx.model = runtime.model_codex
    _thread_ctx.started = time.monotonic()
    _thread_ctx.status = "running"
    _thread_ctx.response_code = None
    _thread_ctx.data = {}
    _thread_ctx.finished = False
    _thread_ctx.rate_slots = None


def emit_event(event_type, status="", message="", data=None, level="info", duration_ms=None):
    bus = getattr(_thread_ctx, "event_bus", None)
    if bus is None:
        return None
    started = getattr(_thread_ctx, "started", None)
    if duration_ms is None and started is not None:
        duration_ms = int((time.monotonic() - started) * 1000)
    event = {
        "request_id": getattr(_thread_ctx, "request_id", ""),
        "type": event_type,
        "level": level,
        "status": status or getattr(_thread_ctx, "status", "") or "",
        "provider": getattr(_thread_ctx, "provider", ""),
        "model": getattr(_thread_ctx, "model", ""),
        "method": getattr(_thread_ctx, "method", ""),
        "path": getattr(_thread_ctx, "path", ""),
        "duration_ms": int(duration_ms or 0),
        "message": str(message or ""),
        "data": data or {},
    }
    try:
        return bus.emit(event)
    except Exception:
        return None


def set_request_status(status, response_code=None, **data):
    _thread_ctx.status = status
    if response_code is not None:
        _thread_ctx.response_code = response_code
    if data:
        current = getattr(_thread_ctx, "data", {})
        current.update(data)
        _thread_ctx.data = current


def finish_request(status=None, message="", **data):
    if getattr(_thread_ctx, "finished", False):
        return None
    final_status = status or getattr(_thread_ctx, "status", "success") or "success"
    extra = dict(getattr(_thread_ctx, "data", {}) or {})
    extra.update(data)
    if getattr(_thread_ctx, "response_code", None) is not None:
        extra.setdefault("response_code", _thread_ctx.response_code)
    result = emit_event("request.finished", final_status, message, extra)
    _thread_ctx.status = final_status
    _thread_ctx.finished = True
    return result


def effective_headers(headers):
    """Never forward Codex' Authorization upstream; inject the user's key."""
    out = dict(headers)
    rt = getattr(_thread_ctx, "runtime", None) or CURRENT_RUNTIME
    key = getattr(rt, "api_key", "") if rt else ""
    if key:
        out["Authorization"] = "Bearer " + key
    else:
        out.pop("Authorization", None)
        out.pop("authorization", None)
    return out


def make_server(runtime, host="127.0.0.1", port=None):
    """Create a ThreadingHTTPServer bound to a Runtime snapshot."""
    bind_runtime(runtime)
    listen_port = runtime.port if port is None else port
    srv = ThreadingHTTPServer((host, listen_port), Handler)
    srv.daemon_threads = True
    srv.runtime = runtime
    srv.active_handlers = set()
    return srv


def _parse_retry_after(v):
    """Retry-After 双格式解析：秒数或 HTTP-date（litellm 同款行为）。"""
    if not v:
        return None
    v = str(v).strip()
    if v.isdigit():
        return float(v)
    try:
        dt = parsedate_to_datetime(v)
        return max(0.0, dt.timestamp() - time.time())
    except Exception:
        return None


def _rate_acquire():
    """取一个并发槽位，并保证请求间隔与 RPM 滑动窗口。

    双重限制：
    - RATE_MIN_INTERVAL：与上一次请求的最小间隔（平滑请求节奏）；
    - RATE_RPM_LIMIT / RATE_RPM_WINDOW：60 秒内最多 N 次上游请求
      （Agnes 免费档 10 RPM，默认 9 次留余量）。

    停止信号可在等槽位与等间隔两处中断；槽位绑定到当前线程，避免旧代
    handler 在 restart 后把 release 落到新代的 semaphore（跨代释放 502）。
    """
    ev = current_stop_event()
    if ev is not None and ev.is_set():
        raise ProxyStopped("proxy stopped before rate acquire")
    slots = _rate_slots
    if ev is None:
        slots.acquire()
    else:
        while not slots.acquire(timeout=0.2):
            if ev.is_set():
                raise ProxyStopped("proxy stopped while waiting for rate slot")
    _thread_ctx.rate_slots = slots
    while True:
        if ev is not None and ev.is_set():
            slots.release()
            _thread_ctx.rate_slots = None
            raise ProxyStopped("proxy stopped while waiting for rate interval")
        with _rate_lock:
            now = time.monotonic()
            wait = RATE_MIN_INTERVAL - (now - _rate_last[0])
            cd = _cooldown_until[0] - now
            if cd > 0:
                wait = max(wait, cd)
            if RATE_RPM_LIMIT > 0 and RATE_RPM_WINDOW > 0:
                horizon = now - RATE_RPM_WINDOW
                while _rpm_times and _rpm_times[0] <= horizon:
                    _rpm_times.popleft()
                if len(_rpm_times) >= RATE_RPM_LIMIT:
                    wait = max(wait, _rpm_times[0] + RATE_RPM_WINDOW - now + 0.05)
            if wait <= 0:
                _rate_last[0] = now
                if RATE_RPM_LIMIT > 0 and RATE_RPM_WINDOW > 0:
                    _rpm_times.append(now)
                return
        if _sleep_or_stop(min(wait, 0.5)):
            slots.release()
            _thread_ctx.rate_slots = None
            raise ProxyStopped("proxy stopped while waiting for rate interval")


def _rate_release():
    slots = getattr(_thread_ctx, "rate_slots", None) or _rate_slots
    _thread_ctx.rate_slots = None
    try:
        slots.release()
    except ValueError:
        # 旧代 semaphore 已重建时的最后防线：绝不因重复 release 把上游 200 变 502
        log("WARNING: stale semaphore release ignored")


def _open_with_ratelimit(req, what):
    """带限速与 429/5xx 退避重试的上游请求。

    重试发生在代理层，Codex 完全无感，不消耗它的 retry 预算；
    优先遵守 Retry-After 头，否则：
    - 429：10s→20s→40s…（上限 60s），匹配 Agnes 免费档 10 RPM 限流窗口；
    - 5xx/网络错误：2s→4s→8s…（上限 60s）。

    每次重试都用原始 url/data/method/headers 重建 Request：urllib 的
    ProxyHandler 会原地改写 Request（type/selector/host），复用同一个
    对象会让后续重试退化成明文绝对 URL 请求（不再 CONNECT/TLS），
    上游甚至把它当 GET 返回 404（Invalid URL (GET /v1/...)）。
    """
    url = req.full_url
    body = req.data
    method = req.get_method()
    base_headers = dict(req.headers)
    for k, v in getattr(req, "unredirected_hdrs", {}).items():
        base_headers.setdefault(k, v)

    err_backoff = 2.0
    rate_backoff = 10.0
    last_err = None
    for attempt in range(1, RATE_MAX_RETRIES + 1):
        _raise_if_stopped()
        _rate_acquire()
        attempt_t0 = time.monotonic()
        emit_event("upstream.attempt.started", "running", what, {"attempt": attempt, "target": what})
        attempt_req = urllib.request.Request(
            url, data=body, headers=dict(base_headers), method=method)
        try:
            resp = _track_resp(_opener.open(attempt_req, timeout=300))
            if _is_stopped():
                resp.close()
                raise ProxyStopped("proxy stopped after upstream opened")
            emit_event("upstream.attempt.finished", "success", "upstream %s" % getattr(resp, "status", "ok"), {
                "attempt": attempt,
                "response_code": getattr(resp, "status", None),
            }, duration_ms=int((time.monotonic() - attempt_t0) * 1000))
            return resp
        except urllib.error.HTTPError as e:
            last_err = e
            err_body = b""
            try:
                err_body = e.read()
            except Exception:
                pass
            e._agnes_body = err_body  # 供调用方返回错误体
            emit_event("upstream.attempt.finished", "rate_limited" if e.code == 429 else "upstream_error",
                       "upstream HTTP %d" % e.code, {"attempt": attempt, "response_code": e.code,
                       "error_body": err_body[:500].decode("utf-8", "replace")},
                       level="warn" if e.code == 429 else "error",
                       duration_ms=int((time.monotonic() - attempt_t0) * 1000))
            retryable = e.code == 429 or e.code >= 500
            if not retryable:
                raise
            ra = e.headers.get("Retry-After") if e.headers else None
            delay = _parse_retry_after(ra)
            if delay is None:
                # 指数退避 + 随机抖动（litellm 同款），防止多线程重试同步撞车
                if e.code == 429:
                    delay = rate_backoff * (1.0 + random.uniform(0, 0.25))
                else:
                    delay = err_backoff * (1.0 + random.uniform(0, 0.25))
            delay = max(0.5, min(delay, 60.0))
            if e.code == 429:
                rate_backoff = min(rate_backoff * 2, 60.0)
                # 全局冷却：并发中的其它请求也一并暂停（litellm cooldown）
                with _rate_lock:
                    _cooldown_until[0] = time.monotonic() + delay
                log("429 -> global cooldown %.1fs" % delay)
                emit_event("retry.429", "rate_limited", "global cooldown", {"attempt": attempt, "delay": delay}, level="warn")
            else:
                err_backoff = min(err_backoff * 2, 60.0)
            log("%s -> HTTP %d (retry %d/%d in %.1fs)" % (what, e.code, attempt, RATE_MAX_RETRIES, delay))
        except urllib.error.URLError as e:
            last_err = e
            delay = err_backoff * (1.0 + random.uniform(0, 0.25))
            err_backoff = min(err_backoff * 2, 60.0)
            delay = max(0.5, min(delay, 60.0))
            emit_event("upstream.attempt.finished", "upstream_error", "network error",
                       {"attempt": attempt, "error": str(e.reason if hasattr(e, "reason") else e)},
                       level="error",
                       duration_ms=int((time.monotonic() - attempt_t0) * 1000))
            log("%s -> network error: %r (retry %d/%d in %.1fs)" % (what, e.reason if hasattr(e, "reason") else e, attempt, RATE_MAX_RETRIES, delay))
        finally:
            _rate_release()
        if _sleep_or_stop(delay):
            raise ProxyStopped("proxy stopped during retry backoff")
    raise last_err


def log(msg):
    sys.stderr.write("[agnes-proxy] %s\n" % msg)
    sys.stderr.flush()


def map_model(name):
    """把 Codex 的模型名映射为当前上游模型名。

    DeepSeek 只认自己的两个模型名：旧会话里的 agnes-* / gpt-* 一律归一到当前
    profile 的上游模型（默认 deepseek-flash / deepseek-v4-pro），deepseek-* 保留。
    """
    if not name:
        return DEFAULT_MODEL
    if PROVIDER_STYLE == "deepseek":
        if name.startswith("deepseek-"):
            return name
        return MODEL_ALIASES.get(name, DEFAULT_MODEL)
    if name.startswith("agnes-"):
        return name
    return MODEL_ALIASES.get(name, DEFAULT_MODEL)


def flatten_tools(tools, provider=None):
    """
    把 namespace 工具展平成独立 function 工具。

    namespace 形态:  {"type":"namespace","name":"ns","tools":[{type:function,name:sub,...}]}
    展平后:         {"type":"function","name":"ns__sub", ...}

    返回 (新工具列表, namespace 展开表)
    展开表: {"ns__sub": "ns"} 用于把响应里的 tool_call 还原回 namespace

    provider="deepseek" 时保留 DeepSeek 原生工具（custom apply_patch、web_search、
    tool_search、deepseek_web_search / deepseek_read_url 等），不把 web_search 改名为
    Agnes 的 web_search_preview。
    """
    if not tools:
        return tools, {}

    style = (provider or PROVIDER_STYLE or "agnes").lower()
    out = []
    ns_map = {}
    for t in tools:
        if not isinstance(t, dict):
            continue
        ttype = t.get("type")
        if ttype == "namespace":
            ns_name = t.get("name", "ns")
            for sub in (t.get("tools") or []):
                if not isinstance(sub, dict):
                    continue
                stype = sub.get("type")
                if stype != "function":
                    # 非 function 的子工具 Agnes/DeepSeek 都不认 namespace 内嵌，跳过
                    continue
                sub_name = sub.get("name", "")
                if not sub_name:
                    continue
                flat_name = "%s__%s" % (ns_name, sub_name)
                flat = dict(sub)
                flat["type"] = "function"
                flat["name"] = flat_name
                flat["description"] = "[%s] %s" % (
                    t.get("description", ns_name),
                    sub.get("description", ""),
                )
                out.append(flat)
                ns_map[flat_name] = ns_name
        elif style == "deepseek":
            if ttype == "web_search_preview":
                # Codex 旧搜索工具名 -> DeepSeek 的 web_search（v4-pro 服务端搜索）
                ft = dict(t)
                ft["type"] = "web_search"
                out.append(ft)
            else:
                # function / custom(apply_patch) / web_search / tool_search /
                # deepseek_web_search / deepseek_read_url 等原样透传
                out.append(t)
        elif ttype in TOOL_TYPE_RENAMES:
            # Codex 用 web_search，Agnes 只认 web_search_preview
            ft = dict(t)
            ft["type"] = TOOL_TYPE_RENAMES[ttype]
            out.append(ft)
        elif ttype in SUPPORTED_TOOL_TYPES:
            out.append(t)
        else:
            # 其它未知类型，尝试降级为 function；不行就丢弃
            if t.get("name") and t.get("description"):
                ft = dict(t)
                ft["type"] = "function"
                ft["description"] = t.get("description", "")
                out.append(ft)
            else:
                out.append(t)
    return out, ns_map


def restore_namespace_calls(payload, ns_map):
    """把展平工具名 ns__sub 的调用还原成 Codex 桌面端认识的形式。

    关键（2026-12-11 修正，二进制反求 + 真实流量双重确认）：
    Codex 桌面端要求 function_call 保持标准形态，靠 item 上的
    `namespace` 字段（非空字符串）来派发动态工具；缺该字段会报
    "dynamic tool namespace must not be empty" / "unsupported call"。
    - **不改 item["type"]**（保持 "function_call"，不能改成 "namespace"）；
    - **不改 name**（保持展平名 ns__sub，与展平时发出的工具定义一致）；
    - **不改事件 type**（function_call_arguments.delta/.done 保持标准名，
      Codex 靠 .done 收尾工具调用，改名会让工具调用悬空卡死）。
    只追加 `namespace` 字段（值为 ns 名）+ `tool_name`（子工具名，供调试）。
    """
    if not isinstance(payload, dict):
        return payload

    def fix_item(item):
        if not isinstance(item, dict):
            return
        if item.get("type") == "function_call":
            name = item.get("name") or ""
            if name in ns_map:
                item["namespace"] = ns_map[name]
                item["tool_name"] = name.split("__", 1)[1]

    for item in payload.get("output") or []:
        fix_item(item)

    # 流式事件里的 response.output_item.added / output_item.done
    ev_type = payload.get("type") or ""
    if ev_type.endswith("output_item.added") or ev_type.endswith("output_item.done"):
        item = payload.get("item")
        if isinstance(item, dict):
            fix_item(item)

    # function_call_arguments.delta/.done 保持标准事件名与展平 name，
    # 只在 .done 上补 namespace/tool_name（.delta 只带增量，无需改）。
    # 绝不能把事件 type 改成 namespace_call_arguments.* —— Codex 桌面端
    # 监听标准 function_call_arguments.done 收尾，改名会导致工具调用卡死。
    if ev_type.endswith("function_call_arguments.done"):
        name = payload.get("name") or ""
        if name in ns_map:
            payload["namespace"] = ns_map[name]
            payload["tool_name"] = name.split("__", 1)[1]

    return payload


def _drop_private_fields(obj):
    """递归移除私有透传字段（internal_chat_message_metadata_passthrough 等）。"""
    changed = False
    if isinstance(obj, dict):
        for key in list(obj.keys()):
            if key.startswith("internal_chat_message_metadata"):
                obj.pop(key, None)
                changed = True
            else:
                sub = obj[key]
                if isinstance(sub, (dict, list)):
                    changed = _drop_private_fields(sub) or changed
    elif isinstance(obj, list):
        for sub in obj:
            if isinstance(sub, (dict, list)):
                changed = _drop_private_fields(sub) or changed
    return changed


def _deepseek_apply_image_policy(content, keep_images):
    """DeepSeek 原生图片开关：native 保留 input_image 块；文本模型替换为占位文本。

    返回 (新内容, 图片块数, 是否改动)。仅处理 list 形态（message.content / output）。
    """
    if not isinstance(content, list):
        return content, 0, False
    imgs = 0
    changed = False
    out = []
    for seg in content:
        if isinstance(seg, dict) and seg.get("type") in ("input_image", "output_image", "image_url"):
            imgs += 1
            if keep_images:
                out.append(seg)
            else:
                out.append({"type": "input_text", "text": IMAGE_OMIT_TEXT})
                changed = True
        else:
            out.append(seg)
    return (out if changed else content), imgs, changed


def _sanitize_input_deepseek(payload, keep_images=False, image_mode=None):
    """DeepSeek 兼容清洗：不像 Agnes 那样压扁/丢弃原生 item。

    - 白名单按 DeepSeek Responses 文档：message / function_call / function_call_output /
      custom_tool_call / custom_tool_call_output / reasoning / web_search_call /
      tool_search_call / tool_search_output；其他类型丢弃。
    - function_call_output.output 保持原样（字符串或内容块列表），不压扁成字符串。
    - 图片：image_mode=native（deepseek-flash）保留 input_image；text-only（v4-pro）替换成
      占位文本，绝不把图片发给纯文本模型吃 400。
    - reasoning 仅保留 type/id/content（剥掉 DeepSeek 不支持的 summary / encrypted_content）。
    """
    items = payload.get("input")
    if not isinstance(items, list):
        return False, [], []
    mode = (image_mode or IMAGE_MODE or "native").lower()
    keep_img = mode == "native"
    changed = False
    notes = []
    extracted = []
    kept = []

    for it in items:
        if not isinstance(it, dict):
            changed = True
            notes.append("dropped non-dict item")
            continue
        itype = it.get("type")
        if itype == "additional_tools":
            for key in ("tools", "additional_tools"):
                v = it.get(key)
                if isinstance(v, list) and v:
                    extracted.extend(x for x in v if isinstance(x, dict))
            changed = True
            notes.append("extracted tools from additional_tools (deepseek)")
            continue
        if itype not in DEEPSEEK_INPUT_ITEMS:
            changed = True
            notes.append("dropped item type=%r (deepseek)" % itype)
            continue

        new_it = dict(it)
        if _drop_private_fields(new_it):
            changed = True
            notes.append("stripped private fields (%s)" % itype)

        if itype == "reasoning":
            clean = {k: v for k, v in new_it.items() if k in DEEPSEEK_REASONING_FIELDS}
            content = clean.get("content")
            if isinstance(content, list):
                blocks = []
                for seg in content:
                    if isinstance(seg, dict) and seg.get("type") in ("reasoning_text", "text"):
                        blocks.append(seg)
                    elif isinstance(seg, str):
                        blocks.append({"type": "reasoning_text", "text": seg})
                clean["content"] = blocks
            if clean != it:
                changed = True
                notes.append("cleaned reasoning(%s) for deepseek" % clean.get("id", ""))
            kept.append(clean)
            continue

        if itype == "message":
            new_content, imgs, ch = _deepseek_apply_image_policy(new_it.get("content"), keep_img)
            if ch:
                new_it["content"] = new_content
                changed = True
                notes.append("replaced %d image block(s) for deepseek text-only" % imgs)
        elif itype in ("function_call_output", "custom_tool_call_output"):
            new_output, imgs, ch = _deepseek_apply_image_policy(new_it.get("output"), keep_img)
            if ch:
                new_it["output"] = new_output
                changed = True
                notes.append("replaced %d image block(s) in %s for deepseek text-only" % (imgs, itype))

        if new_it != it:
            changed = True
        kept.append(new_it)

    if changed:
        payload["input"] = kept
    return changed, notes, extracted


def sanitize_input(payload, keep_images=False, provider=None, image_mode=None):
    """
    清洗 Responses 请求的 input 数组，让 Codex 新版形态兼容 Agnes：

    1. additional_tools item：提取内嵌工具定义合并到顶层 tools（Codex 新版特性）。
    2. function_call_output.output 为对象数组时（Codex 0.174 新形态
       [{"type":"output_text","text":"..."}]）拼接成纯字符串（Agnes 只认字符串）。
    3. message.content 数组归一化为纯字符串：只保留文本 part，
       图片等非文本 part 替换为占位符（Agnes 的 Responses->Chat 转换器
       遇到 input_image 会产出 type:'unknown' part 而 400）。
    4. input item 清洗：
       - reasoning 回传块：直连路径默认原样保留（含 encrypted_content 与
         reasoning_text content），仅剥掉私有字段
         internal_chat_message_metadata_passthrough；bridge 路径仍剥掉
         （转 Chat 会变成 thinking part 触发 role 校验 400）。
         设 AGNES_DROP_REASONING=1 可恢复旧的"全部丢弃"行为。
       - 其它白名单外的类型一律剥掉。
    provider="deepseek"（或全局 PROVIDER_STYLE=deepseek）时改走
    _sanitize_input_deepseek()，保留 DeepSeek 原生 item 与工具调用历史。
    返回 (是否改动, 清洗明细, 提取出的工具列表)
    """
    style = (provider or PROVIDER_STYLE or "agnes").lower()
    if style == "deepseek":
        return _sanitize_input_deepseek(payload, keep_images=keep_images, image_mode=image_mode)
    items = payload.get("input")
    if not isinstance(items, list):
        return False, [], []

    ALLOWED = {"message", "function_call", "function_call_output"}
    # 直连路径保留 reasoning；bridge 路径仍丢弃（Chat 转换会 400）
    REASONING_FIELDS = ("type", "id", "summary", "content", "encrypted_content")
    changed = False
    notes = []
    extracted = []
    kept = []

    def flatten_output(v):
        """把 output 字段归一化为字符串。"""
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            parts = []
            for seg in v:
                if isinstance(seg, dict):
                    t = seg.get("type", "")
                    if t in ("output_text", "input_text", "text", "summary_text"):
                        parts.append(seg.get("text") or "")
                    elif t == "refusal":
                        parts.append(seg.get("refusal") or "")
                    elif t in ("output_image", "input_image"):
                        parts.append("[image omitted]")
                    else:
                        parts.append(json.dumps(seg, ensure_ascii=False))
                else:
                    parts.append(str(seg))
            return "".join(parts)
        if isinstance(v, dict):
            return flatten_output([v])
        return "" if v is None else str(v)

    for it in items:
        if not isinstance(it, dict):
            changed = True
            notes.append("dropped non-dict item")
            continue
        itype = it.get("type")
        if itype == "reasoning":
            # 直连（prepass）：默认原样回传推理状态；只剥掉 Agnes 不需要的私有字段。
            # bridge：转 Chat 会变成 thinking part 触发 role 校验 400，仍按旧行为丢弃。
            if not keep_images and not DROP_REASONING:
                clean = {k: v for k, v in it.items() if k in REASONING_FIELDS}
                if clean != it:
                    changed = True
                    notes.append("cleaned reasoning(%s)" % it.get("id", ""))
                kept.append(clean)
                continue
            if keep_images and KEEP_BRIDGE_REASONING:
                kept.append(it)
                continue
            # 默认丢弃（bridge 或显式回退开关）
            changed = True
            notes.append("dropped item type='reasoning'")
            continue
        if itype == "additional_tools":
            # Codex 新版把工具定义内嵌在 input 里，提取合并到顶层 tools
            for key in ("tools", "additional_tools"):
                v = it.get(key)
                if isinstance(v, list) and v:
                    extracted.extend(x for x in v if isinstance(x, dict))
            changed = True
            notes.append("extracted %d tools from additional_tools" % len(extracted))
            continue
        if itype not in ALLOWED:
            changed = True
            notes.append("dropped item type=%r" % itype)
            continue
        if itype == "function_call_output":
            new_out = flatten_output(it.get("output"))
            if new_out != it.get("output"):
                it = dict(it)
                it["output"] = new_out
                changed = True
                notes.append("flattened function_call_output(%s)" % it.get("call_id"))
        if itype == "message" and isinstance(it.get("content"), list) and not keep_images:
            parts, imgs = [], 0
            for seg in it["content"]:
                if isinstance(seg, str):
                    parts.append(seg)
                    continue
                if not isinstance(seg, dict):
                    continue
                t = seg.get("type", "")
                if t in ("input_text", "output_text", "text", "summary_text"):
                    parts.append(seg.get("text") or "")
                elif t == "refusal":
                    parts.append(seg.get("refusal") or "")
                elif t in ("input_image", "output_image", "image_url"):
                    imgs += 1
                # 其余 part 类型丢弃
            if imgs:
                parts.append("[用户消息中包含 %d 张图片，已省略]" % imgs)
            new_content = "".join(parts)
            if new_content != it.get("content"):
                it = dict(it)
                it["content"] = new_content
                changed = True
                note = "flattened message.content"
                if imgs:
                    note += " (%d image dropped)" % imgs
                notes.append(note)
        kept.append(it)

    if changed:
        payload["input"] = kept
    return changed, notes, extracted


def rewrite_request(body_bytes, default_model):
    """改写请求体：模型名映射 + namespace 工具展平 + input 清洗。
    返回 (新body, ns_map, 是否改写, 是否需走 chat 协议桥)。"""
    try:
        j = json.loads(body_bytes)
    except Exception:
        return body_bytes, {}, False, False
    if not isinstance(j, dict):
        return body_bytes, {}, False, False

    if PROVIDER_STYLE == "deepseek":
        # DeepSeek Responses 原生支持 input_image 与工具调用，图片不再触发 Chat 桥；
        # 只有显式 wire_api=chat / image_mode=bridge 才走桥。
        chat_mode = FORCE_CHAT_BRIDGE or (IMAGE_MODE == "bridge" and responses_input_has_image(j))
    else:
        chat_mode = FORCE_CHAT_BRIDGE or responses_input_has_image(j)
    changed = False
    ns_map = {}

    old_model = j.get("model")
    new_model = map_model(old_model)
    if new_model != old_model:
        j["model"] = new_model
        changed = True
        with _lock:
            _stats["mapped_models"] += 1

    # 注入回合规则，防止模型输出空消息就收工（直通与桥接都生效）
    instr = j.get("instructions")
    if isinstance(instr, str) and TURN_RULE_MARK not in instr:
        j["instructions"] = instr + TURN_RULE
        changed = True
        with _lock:
            _stats["turn_rule_injected"] = _stats.get("turn_rule_injected", 0) + 1

    input_changed, notes, extracted = sanitize_input(
        j, keep_images=chat_mode, provider=PROVIDER_STYLE, image_mode=IMAGE_MODE)
    if input_changed:
        changed = True

    # 合并 input 内嵌工具到顶层 tools
    tools = j.get("tools")
    tools = tools if isinstance(tools, list) else []
    if extracted:
        tools = tools + extracted
        changed = True

    # namespace 展平（合并后统一处理）
    if tools:
        new_tools, ns_map = flatten_tools(tools, provider=PROVIDER_STYLE)
        if ns_map:
            with _lock:
                _stats["flattened_tools"] += 1
            changed = True
        j["tools"] = new_tools
    else:
        # tools 为空/缺失：Agnes 要求此时不得携带 tool_choice
        if j.pop("tool_choice", None) is not None:
            changed = True
            notes.append("dropped tool_choice (empty tools)")
        if not tools and "tools" not in j:
            pass  # 原请求就没有 tools 字段，保持原样
        else:
            j["tools"] = []

    if input_changed or notes:
        with _lock:
            _stats["inputs_sanitized"] = _stats.get("inputs_sanitized", 0) + 1
        log("input sanitized: %s" % "; ".join(notes[:6]))

    if chat_mode:
        with _lock:
            _stats["chat_bridged"] = _stats.get("chat_bridged", 0) + 1
        return json.dumps(convert_to_chat(j), ensure_ascii=False).encode("utf-8"), ns_map, True, True
    if not changed:
        return body_bytes, {}, False, False
    return json.dumps(j, ensure_ascii=False).encode("utf-8"), ns_map, True, False


def _iter_output_image_urls(output):
    """从 function_call_output.output（str/list/dict）中抽出图片 URL 列表。"""
    urls = []
    if isinstance(output, str):
        return urls
    segs = output if isinstance(output, list) else [output]
    for seg in segs:
        if not isinstance(seg, dict):
            continue
        if seg.get("type") in ("input_image", "output_image", "image_url"):
            u = seg.get("image_url")
            if isinstance(u, dict):
                u = u.get("url")
            if not u:
                u = seg.get("url")
            if u:
                urls.append(u)
    return urls


def responses_input_has_image(j):
    """input 里是否带图片 part（Agnes 只有 chat/completions 收图片）。

    覆盖两种形态：message.content 里的图片 part，以及
    function_call_output.output 数组里的图片 part（Codex 桌面端截屏形态）。
    """
    items = j.get("input")
    if not isinstance(items, list):
        return False
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("type") == "function_call_output":
            if _iter_output_image_urls(it.get("output")):
                return True
            continue
        if it.get("type") != "message":
            continue
        c = it.get("content")
        if isinstance(c, list):
            for seg in c:
                if isinstance(seg, dict) and seg.get("type") in (
                        "input_image", "output_image", "image_url"):
                    return True
    return False


def _image_bytes_for_hash(url):
    """取出图片原始字节用于内容哈希：data URI / 本地文件 / http URL。失败返回 None。"""
    try:
        if not isinstance(url, str):
            return None
        s = url.strip()
        if s.lower().startswith("data:"):
            # data:[<mime>];base64,<payload> —— 只哈希解码后的字节，忽略 mime/base64 变体
            comma = s.find(",")
            if comma < 0:
                return None
            meta, payload = s[:comma], s[comma + 1:]
            if ";base64" in meta.lower():
                return base64.b64decode(payload)
            return payload.encode("utf-8", "replace")
        if s.lower().startswith("file://"):
            path = s[7:]
            with open(path, "rb") as f:
                return f.read(VISION_FINGERPRINT_MAX)
        if s.lower().startswith(("http://", "https://")):
            req = urllib.request.Request(s, headers={"User-Agent": "agnes-proxy-vision/1"})
            with _opener.open(req, timeout=5) as r:
                return r.read(VISION_FINGERPRINT_MAX)
        if os.path.isfile(s):
            with open(s, "rb") as f:
                return f.read(VISION_FINGERPRINT_MAX)
    except Exception:
        return None
    return None


def _vision_fingerprint(url):
    """按图片内容算短指纹：同一张图换 data URI/base64 变体/路径/URL 也能命中缓存。

    拿不到内容时退回原 URL 字符串哈希，保证不缓存解析失败。
    """
    raw = _image_bytes_for_hash(url)
    if raw:
        return hashlib.sha256(raw).hexdigest()[:20]
    return hashlib.sha256(str(url).encode("utf-8", "replace")).hexdigest()[:20]


def _vision_describe_one(image_url, headers):
    """调 Chat Completions 做一次性图片理解，返回描述文本；失败返回 None。"""
    user_content = [
        {"type": "text", "text": VISION_PROMPT},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]
    body = json.dumps({
        "model": DEFAULT_MODEL,
        "messages": [{"role": "user", "content": user_content}],
        "stream": False,
        "max_tokens": 2048,
    }, ensure_ascii=False).encode("utf-8")
    h = {k: v for k, v in headers.items()
         if k.lower() not in ("content-length", "host", "accept-encoding")}
    h["Content-Type"] = "application/json"
    h["Accept"] = "application/json"
    h["Content-Length"] = str(len(body))
    req = urllib.request.Request(_upstream_url("/v1/chat/completions"),
                                 data=body, method="POST", headers=h)
    t0 = time.monotonic()
    try:
        resp = _open_with_ratelimit(req, "vision describe")
        raw = resp.read()
        j = json.loads(raw)
        desc = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if isinstance(desc, list):
            desc = "".join(
                (seg.get("text") or "") if isinstance(seg, dict) else str(seg)
                for seg in desc
            )
        desc = str(desc).strip()
        log("vision described in %.1fs (%d chars)" % (time.monotonic() - t0, len(desc)))
        return desc or None
    except Exception as e:
        log("vision describe failed: %r" % (e,))
        return None


def _vision_describe_urls(urls, headers):
    """对一组图片 URL 逐一做视觉转写（带指纹缓存），返回描述文本列表。"""
    descs = []
    for u in urls:
        fp = _vision_fingerprint(u)
        if fp in VISION_CACHE:
            VISION_CACHE.move_to_end(fp)
            descs.append(VISION_CACHE[fp])
            continue
        d = _vision_describe_one(u, headers)
        if d is None:
            # 失败不写入缓存：否则模型按提示重新截图后命中同一条失败缓存，永远读不到图。
            # 给可执行指令而非"无法解析"死结论，让主模型重新取图而不是盲猜。
            log("vision describe failed -> inject retry hint (not cached): %s" % fp)
            descs.append(VISION_FAIL_MSG)
            continue
        VISION_CACHE[fp] = d
        while len(VISION_CACHE) > VISION_CACHE_MAX:
            VISION_CACHE.popitem(last=False)
        descs.append(d)
    return descs


def _merge_image_desc_block(texts, descs):
    """文本 + 各图描述拼成带防脑补条款的合并文本。"""
    parts = list(texts)
    for idx, d in enumerate(descs, 1):
        parts.append(
            "\n[图片 %d 内容｜视觉模型转写]\n%s\n"
            "[图片规则] 以上是这张图全部的可靠视觉信息。引用画面内容必须以此为准："
            "描述未提及的文字、命令、按钮一律视为图中不存在，禁止凭常识或记忆补充；"
            "需要精确核对画面细节时，先重新截取/抽帧并把图片再发一次，不要依赖旧描述断言。"
            % (idx, d))
    return "\n".join(x for x in parts if x)


def prepass_images(j, headers):
    """有图时：图片 -> Chat 一次性理解 -> 文字描述注入回 input；返回是否改动。

    完成后 input 里不再有图片 part，后续全程走原生 /v1/responses 直连，
    工具调用与 SSE 都不再经过 Chat 桥。

    覆盖两种形态：
    1. message.content 里的图片 part（用户贴图）；
    2. function_call_output.output 数组里的图片 part（Codex 桌面端截屏，
       形态如 [{"type":"input_image","image_url":"data:..."}]）。
       若不处理，sanitize_input 会把它降级成 "[image omitted]"，模型完全看不到图。
    """
    items = j.get("input")
    if not isinstance(items, list):
        return False
    changed = False
    new_items = []
    for it in items:
        if not isinstance(it, dict):
            new_items.append(it)
            continue

        # ---- 形态 2：function_call_output.output 数组带图（Codex 截屏）----
        if it.get("type") == "function_call_output":
            urls = _iter_output_image_urls(it.get("output"))
            if not urls:
                new_items.append(it)
                continue
            # 收集这条 output 里的文本 part（其余类型按 sanitize 的规则序列化兜底）
            texts = []
            for seg in (it.get("output") if isinstance(it.get("output"), list)
                        else [it.get("output")]):
                if not isinstance(seg, dict):
                    if isinstance(seg, str):
                        texts.append(seg)
                    else:
                        texts.append(str(seg))
                    continue
                st = seg.get("type", "")
                if st in ("output_text", "input_text", "text", "summary_text"):
                    texts.append(seg.get("text") or "")
                elif st == "refusal":
                    texts.append(seg.get("refusal") or "")
                elif st in ("input_image", "output_image", "image_url"):
                    pass  # 图片已收集到 urls，由描述替代
                else:
                    texts.append(json.dumps(seg, ensure_ascii=False))
            descs = _vision_describe_urls(urls, headers)
            new_it = dict(it)
            new_it["output"] = _merge_image_desc_block(texts, descs)
            new_items.append(new_it)
            changed = True
            with _lock:
                _stats["vision_prepassed"] = _stats.get("vision_prepassed", 0) + 1
            log("vision prepass (tool_output): %d image(s) -> %d chars text"
                % (len(urls), len(new_it["output"])))
            continue

        # ---- 形态 1：message.content 带图（用户贴图）----
        if it.get("type") != "message":
            new_items.append(it)
            continue
        c = it.get("content")
        if not isinstance(c, list):
            new_items.append(it)
            continue
        has_img = any(isinstance(s, dict) and s.get("type") in (
            "input_image", "output_image", "image_url") for s in c)
        if not has_img:
            new_items.append(it)
            continue
        # 收集这条消息里的文本 + 图片，合并成一次理解请求
        texts = []
        urls = []
        for seg in c:
            if not isinstance(seg, dict):
                continue
            st = seg.get("type")
            if st in ("input_text", "output_text", "text", "summary_text"):
                texts.append(seg.get("text") or "")
            elif st in ("input_image", "output_image", "image_url"):
                u = seg.get("image_url")
                if isinstance(u, dict):
                    u = u.get("url")
                if not u:
                    u = seg.get("url")
                if u:
                    urls.append(u)
        if not urls:
            new_items.append(it)
            continue
        descs = _vision_describe_urls(urls, headers)
        merged = _merge_image_desc_block(texts, descs)
        new_it = dict(it)
        new_it["content"] = merged
        new_items.append(new_it)
        changed = True
        with _lock:
            _stats["vision_prepassed"] = _stats.get("vision_prepassed", 0) + 1
        log("vision prepass: %d image(s) -> %d chars text" % (len(urls), len(merged)))
    if changed:
        j["input"] = new_items
    return changed


def convert_to_chat(j):
    """
    Responses 请求 -> Chat Completions 请求。

    Agnes 的 /v1/responses 不收图片（Responses 字段表只有 model/input/
    max_output_tokens），图片只支持 /v1/chat/completions 的 image_url 块。
    检测到图片时整体切换协议；响应侧由 _bridge_chat 把 Chat SSE 转回
    Responses SSE。
    """
    msgs = []
    instr = j.get("instructions")
    if isinstance(instr, str) and instr:
        msgs.append({"role": "system", "content": instr})

    pending = []
    pending_reasoning = []

    def flush():
        if pending:
            m = {"role": "assistant", "content": "", "tool_calls": list(pending)}
            if pending_reasoning:
                # Agnes chat 收 DeepSeek 风格的 reasoning_content（已实测接受）。
                # 保留推理链是 flash 模型在长任务里"持续干下去"的关键。
                m["reasoning_content"] = "\n".join(pending_reasoning)
                del pending_reasoning[:]
            msgs.append(m)
            del pending[:]

    items = j.get("input")
    if isinstance(items, str):
        msgs.append({"role": "user", "content": items})
    elif isinstance(items, list):
        for it in items:
            if not isinstance(it, dict):
                continue
            t = it.get("type")
            if t == "reasoning":
                # Codex 回传的推理块 -> reasoning_content，挂到紧随其后的
                # assistant 消息（tool_calls 或文本）上，保住任务连续性。
                texts = []
                for seg in (it.get("summary") or []):
                    if isinstance(seg, dict) and seg.get("text"):
                        texts.append(seg["text"])
                rc = it.get("content")
                if isinstance(rc, list):
                    for seg in rc:
                        if isinstance(seg, dict) and seg.get("text") and seg.get("type") in (
                                "reasoning_text", "text", "output_text"):
                            texts.append(seg["text"])
                if texts:
                    pending_reasoning.extend(texts)
                continue
            if t == "message":
                flush()
                role = it.get("role", "user")
                crole = "system" if role in ("system", "developer") else (
                    "assistant" if role == "assistant" else "user")
                content = it.get("content")
                parts = []
                if isinstance(content, str):
                    parts.append({"type": "text", "text": content})
                elif isinstance(content, list):
                    for seg in content:
                        if isinstance(seg, str):
                            parts.append({"type": "text", "text": seg})
                            continue
                        if not isinstance(seg, dict):
                            continue
                        st = seg.get("type")
                        if st in ("input_text", "output_text", "text", "summary_text"):
                            parts.append({"type": "text", "text": seg.get("text") or ""})
                        elif st == "refusal":
                            parts.append({"type": "text", "text": seg.get("refusal") or ""})
                        elif st in ("input_image", "output_image", "image_url"):
                            url = seg.get("image_url")
                            if isinstance(url, dict):
                                url = url.get("url")
                            if not url:
                                url = seg.get("url")
                            if url:
                                parts.append({"type": "image_url", "image_url": {"url": url}})
                        # 其余 part 丢弃
                msgs.append({"role": crole, "content": parts})
                if crole == "assistant" and pending_reasoning:
                    msgs[-1]["reasoning_content"] = "\n".join(pending_reasoning)
                    del pending_reasoning[:]
            elif t == "function_call":
                pending.append({
                    "id": it.get("call_id") or ("call_%d" % len(pending)),
                    "type": "function",
                    "function": {"name": it.get("name") or "",
                                 "arguments": it.get("arguments") or "{}"},
                })
            elif t == "function_call_output":
                flush()
                out = it.get("output")
                if isinstance(out, list):
                    segs = []
                    for seg in out:
                        if isinstance(seg, dict):
                            if seg.get("type") in ("output_text", "input_text", "text"):
                                segs.append(seg.get("text") or "")
                            elif seg.get("type") == "refusal":
                                segs.append(seg.get("refusal") or "")
                        else:
                            segs.append(str(seg))
                    out = "".join(segs)
                if not isinstance(out, str):
                    out = "" if out is None else str(out)
                msgs.append({"role": "tool", "tool_call_id": it.get("call_id"), "content": out})
            # reasoning / additional_tools / 其它类型：跳过
    flush()

    chat = {"model": j.get("model"), "messages": msgs, "stream": True}
    if j.get("max_output_tokens"):
        chat["max_tokens"] = j["max_output_tokens"]
    for k in ("temperature", "top_p"):
        if k in j:
            chat[k] = j[k]

    ctools = []
    for t in j.get("tools") or []:
        if not isinstance(t, dict) or t.get("type") != "function":
            continue  # chat 端点只认 function 工具
        if isinstance(t.get("function"), dict):
            ctools.append(t)
        else:
            f = {k: t[k] for k in ("name", "description", "parameters") if k in t}
            ctools.append({"type": "function", "function": f})
    if ctools:
        chat["tools"] = ctools
        tc = j.get("tool_choice")
        if tc:
            if isinstance(tc, dict) and tc.get("type") == "function" and "name" in tc:
                tc = {"type": "function", "function": {"name": tc["name"]}}
            chat["tool_choice"] = tc
    return chat


BRIDGE_DUMP = os.path.expanduser("~/.codex/agnes-proxy/bridge_events.log")


def _dump_bridge(label, obj):
    """桥接调试: 完整记录转写事件与上游原始输出。"""
    try:
        with open(BRIDGE_DUMP, "a") as f:
            f.write("[%s] %s\n" % (label, obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)))
    except Exception:
        pass


def _is_plan_only(text, has_tool_calls):
    """识别「只写计划/交接摘要就收工」的回合（有实质文本但零工具调用）。

    只在强特征下触发，避免误伤正常的长篇问答：
      - 显式 CONTEXT CHECKPOINT 摘要；
      - 长文本 + 明确的「执行计划/下一步」章节标记。
    """
    if has_tool_calls or not text:
        return False
    t = text.strip()
    if len(t) < 800:
        return False
    upper = t.upper()
    if "CONTEXT CHECKPOINT" in upper:
        return True
    plan_marks = ("## 下一步执行顺序", "## 下一步", "## NEXT STEPS", "## EXECUTION",
                  "- [ ]", "执行计划", "## TODO")
    return len(t) >= 1200 and sum(m in t or m in upper for m in plan_marks) >= 2


def _is_stall_only(text, has_tool_calls):
    """识别「只说一句过渡承诺就收工」的短句回合（有文本、零工具调用）。

    真实案例（flash 带图长任务）："先定位这个场景" / "继续。先定位这个场景" /
    "收到，我继续。我先把每个场景复查一遍" —— 8~60 字，零工具，finish_reason=stop。
    只在「短 + 零工具 + 明确的未来时承诺措辞」时触发，避免误伤正常的简短回答
    （如用户问"这是什么颜色"答"橙色"这类没有"我接下来要做事"意味的话）。
    """
    if has_tool_calls or not text:
        return False
    t = text.strip()
    # 上限放宽到 240：真实案例里存在"复述需求 + 我会先...验证"的长承诺句
    # （约 75 字），旧 160 字上限虽然够，但更长的复述式承诺也会漏。
    if not (4 <= len(t) <= 240):
        return False
    # 明确"我接下来要去做"的未来时承诺信号。
    # 2026-12-08 实测漏判案例："我看到你指的是...我会先按截图里的文案定位
    # 对应合成页，再直接修掉重叠并做一轮布局验证。" —— 含"我会先按"但旧表
    # 只有"我先"，整句未命中，被当作正常回答放行后停住。补上"我会/我会先/
    # 先按/再直接/接着/然后我"等变体。
    intent = ("我先", "我会先", "我会", "我先去", "我先按", "我来", "我先来",
              "我继续", "继续。", "收到", "明白了", "好的，我",
              "接下来我", "下一步我", "我现在", "现在开始", "刚要动手", "马上",
              "我先把", "先定位", "先查", "先找", "先看一下", "先确认", "先按",
              "先做", "先把", "先去", "先看", "再直接", "接着我", "然后我",
              "我将", "我准备", "我打算", "我再")
    if not any(k in t for k in intent):
        return False
    # 未来时动作动词（要去做 X），且句子不是已完成的陈述
    future = ("定位", "查清", "复查", "确认", "看看", "检查", "处理", "修", "改",
              "渲染", "验证", "逐一", "逐个", "继续", "动手", "开始", "排查", "读取",
              "执行", "完成", "解决", "修复", "调整", "跟进", "写", "跑")
    return any(k in t for k in future)


def _is_noop_turn(text, has_tool_calls):
    """三类"没真正干活就收工"的回合统一判定：空由调用方单独处理，这里管有文本的两种。"""
    return _is_plan_only(text, has_tool_calls) or _is_stall_only(text, has_tool_calls)


def _remap_sse_ids(raw, tag):
    """续跑的第二段流重新编号 item id，避免与第一段流撞 id。"""
    if not tag:
        return raw
    return re.sub(rb'("(?:item_id|id)"\s*:\s*")((?:msg|fc)_[0-9]+)(")',
                  lambda m: m.group(1) + tag.encode() + m.group(2) + m.group(3), raw)


def _build_nudged_body(body_bytes, nudge_msg=None):
    """给原请求追加一条续跑指令消息，返回新 body；解析失败返回 None。"""
    try:
        j = json.loads(body_bytes)
    except Exception:
        return None
    if not isinstance(j, dict):
        return None
    nudge = {"type": "message", "role": "user", "content": nudge_msg or NUDGE_MSG}
    inp = j.get("input")
    if isinstance(inp, str):
        j["input"] = [{"type": "message", "role": "user", "content": inp}, nudge]
    elif isinstance(inp, list):
        j["input"] = inp + [nudge]
    else:
        return None
    j["stream"] = True
    return json.dumps(j, ensure_ascii=False).encode("utf-8")


def _build_nudged_chat_body(chat_body, nudge_msg=None):
    """给 Chat 请求追加一条续跑指令消息，返回新 body；解析失败返回 None。"""
    try:
        j = json.loads(chat_body)
    except Exception:
        return None
    msgs = j.get("messages")
    if not isinstance(msgs, list):
        return None
    msgs.append({"role": "user", "content": nudge_msg or NUDGE_MSG})
    return json.dumps(j, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgnesProxy/1.0"

    def log_message(self, fmt, *args):
        pass

    def handle(self):
        # Runtime 在 make_server() 创建 server 时已绑定一次；一个 server 实例
        # 只有一个 runtime（切 profile 会重建 server）。绝不能在每个请求里再调
        # bind_runtime()：它会重建全局 _rate_slots，导致并发请求在旧 semaphore
        # 上 acquire、在新 semaphore 上 release，抛
        # "Semaphore released too many times" → 上游 200 被改成 502。
        # 每请求的 thread-local 上下文由 _relay() 中的 set_request_context() 设置。
        active = getattr(self.server, "active_handlers", None)
        if active is not None:
            active.add(self)
        try:
            return super().handle()
        finally:
            if active is not None:
                active.discard(self)

    def _relay(self, method):
        rt = getattr(self.server, "runtime", CURRENT_RUNTIME)
        request_id = _new_request_id()
        try:
            body_len = int(self.headers.get("Content-Length") or 0)
        except Exception:
            body_len = 0
        set_request_context(rt, request_id, method, self.path, getattr(rt, "event_bus", None))
        emit_event("request.started", "running", "request started", {
            "body_bytes": body_len,
            "content_type": self.headers.get("Content-Type", ""),
        })
        try:
            return self._relay_impl(method)
        except ProxyStopped:
            set_request_status("cancelled", reason="proxy stopped")
            emit_event("request.cancelled", "cancelled", "proxy stopped", level="warn")
        except Exception as exc:
            if _is_stopped():
                # resp.close() 打断 read() 时 http.client 内部状态可能已置空，
                # 属预期取消，绝不能记成 500 或触发上层重试。
                set_request_status("cancelled", reason="proxy stopped", error=str(exc))
                emit_event("request.cancelled", "cancelled", "proxy stopped",
                           {"error": str(exc)}, level="warn")
                return
            set_request_status("upstream_error", response_code=500, error=str(exc))
            emit_event("request.error", "upstream_error", str(exc), level="error")
            raise
        finally:
            finish_request()

    def _relay_impl(self, method):
        _raise_if_stopped()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""

        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in ("host", "content-length", "accept-encoding")
        }
        # Ignore Codex login key / auth.json completely.  The active Profile's
        # key is the only upstream credential.
        headers = effective_headers(headers)

        ns_map = {}
        is_stream = False
        chat_mode = False
        if body:
            # ---- 图片前置（默认）：一次性 Chat 理解 -> 文字注入 -> 原生 Responses 直连 ----
            # 图片被替换成文本后，rewrite_request 里的图片检测为 False，天然走直连，
            # 工具调用/SSE 都不再经过 Chat 桥。设 AGNES_IMAGE_MODE=bridge 回滚旧行为。
            if IMAGE_MODE == "prepass" and not FORCE_CHAT_BRIDGE and (getattr(CURRENT_RUNTIME, "features", {}) or {}).get("vision_prepass", True):
                try:
                    _pj = json.loads(body)
                    if isinstance(_pj, dict) and responses_input_has_image(_pj):
                        emit_event("vision.prepass.started", "running", "vision prepass started",
                                   {"body_bytes": len(body)})
                        _v0 = time.monotonic()
                        try:
                            _vok = bool(prepass_images(_pj, headers))
                            if _vok:
                                body = json.dumps(_pj, ensure_ascii=False).encode("utf-8")
                            emit_event("vision.prepass.finished", "success" if _vok else "upstream_error",
                                       "vision prepass finished",
                                       {"ok": _vok, "body_bytes": len(body)},
                                       duration_ms=int((time.monotonic() - _v0) * 1000))
                        except Exception as ve:
                            emit_event("vision.prepass.finished", "upstream_error", str(ve), level="error")
                            raise
                except Exception as e:
                    log("vision prepass skipped: %r" % (e,))
            body, ns_map, changed, chat_mode = rewrite_request(body, DEFAULT_MODEL)
            if ns_map:
                emit_event("tool.namespace.flattened", "success", "namespace tools flattened",
                           {"count": len(ns_map), "names": list(ns_map)[:20]})
            try:
                is_stream = bool(json.loads(body).get("stream"))
            except Exception:
                is_stream = False
            if changed:
                headers["Content-Length"] = str(len(body))
                headers.pop("Accept-Encoding", None)
                headers.pop("accept-encoding", None)

        # ---- 带图片：Responses -> Chat Completions 协议桥 ----
        if chat_mode:
            log("chat bridge start %s (%d bytes)" % (self.path, len(body)))
            _dump_bridge("=== bridge start ===", "body %d bytes" % len(body))
            set_request_status("running", link="bridge")
            self._bridge_chat(body, headers, ns_map)
            set_request_status("success", response_code=200, link="bridge")
            return

        req = urllib.request.Request(
            _upstream_url(self.path), data=body if body else None, method=method, headers=headers
        )

        t0 = time.monotonic()
        try:
            resp = _open_with_ratelimit(req, "upstream %s" % self.path)
        except urllib.error.HTTPError as e:
            data = getattr(e, "_agnes_body", b"") or e.read()
            with _lock:
                _stats["errors"] += 1
            set_request_status("rate_limited" if e.code == 429 else "upstream_error",
                               response_code=e.code, error_body=data[:500].decode("utf-8", "replace"))
            log("upstream %s -> %s: %s" % (self.path, e.code, data[:400].decode("utf-8", "replace")))
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        except Exception as e:
            with _lock:
                _stats["errors"] += 1
            set_request_status("upstream_error", response_code=502, error=str(e))
            log("upstream error %s: %r" % (self.path, e))
            data = json.dumps({"error": {"message": "agnes-proxy upstream error: %r" % (e,),
                                         "type": "proxy_error"}}).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        ctype = resp.headers.get("Content-Type", "application/json")
        chunked = "chunked" in (resp.headers.get("Transfer-Encoding") or "").lower()

        # ---- 流式响应：产出检测 + 自动续跑 + namespace 还原 ----
        if is_stream or "text/event-stream" in ctype:
            log("upstream %s 200 (direct, %.1fs)" % (self.path, time.monotonic() - t0))
            set_request_status("running", response_code=resp.status, link="prepass" if IMAGE_MODE == "prepass" else "direct")
            emit_event("stream.output.started", "running", "stream output started",
                       {"response_code": resp.status, "link": "prepass" if IMAGE_MODE == "prepass" else "direct"})
            self.send_response(resp.status)
            self.send_header("Content-Type", ctype or "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self._relay_stream(resp, body, headers, ns_map, t0, AUTO_CONTINUE_MAX)
            with _lock:
                _stats["requests"] += 1
            return

        # ---- 非流式响应 ----
        data = resp.read()
        code = resp.status
        resp.close()
        # [diag] 非流式响应不走 _relay_stream，无产出检测/续跑。记录体大小与输出文本供定位。
        try:
            _dj = json.loads(data) if data[:1] == b"{" else {}
            _dtxt = "".join(
                c.get("text", "") for o in _dj.get("output", [])
                if isinstance(o, dict) and o.get("type") == "message"
                for c in o.get("content", []) if isinstance(c, dict))
            _dtypes = [o.get("type") for o in _dj.get("output", []) if isinstance(o, dict)]
            log("[diag] non-stream response %s code=%s output_types=%s text_len=%d text=%r"
                % (self.path, code, _dtypes, len(_dtxt), _dtxt[:120]))
        except Exception as _e:
            log("[diag] non-stream response %s code=%s (parse skipped: %r)"
                % (self.path, code, _e))

        if ns_map and data[:1] == b"{":
            try:
                j = json.loads(data)
                j = restore_namespace_calls(j, ns_map)
                data = json.dumps(j, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass

        set_request_status("success", response_code=code, response_bytes=len(data),
                           link="prepass" if IMAGE_MODE == "prepass" else "direct",
                           output_types=_dtypes if '_dtypes' in locals() else [])
        emit_event("request.response.ready", "success", "response ready",
                   {"response_code": code, "response_bytes": len(data)})
        # Emit completion before the client receives the final byte so the UI
        # row is already settled when Codex continues.
        finish_request()

        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

        with _lock:
            _stats["requests"] += 1

    def _send_fail_event(self, code, message):
        """合成 response.failed SSE 事件（对齐 litellm 错误规范化）。"""
        try:
            fail_ev = {
                "type": "response.failed",
                "response": {
                    "id": "resp_upstream_%d" % threading.get_ident(),
                    "status": "failed",
                    "error": {"code": code, "message": message},
                },
            }
            self.wfile.write(b"data: " + json.dumps(fail_ev, ensure_ascii=False).encode("utf-8") + b"\n\n")
            self.wfile.flush()
        except Exception:
            pass

    @staticmethod
    def _sse_json(raw):
        """从 SSE 事件块提取 data: JSON；无/坏 data 返回 None。"""
        for line in raw.split(b"\n"):
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                payload = line[5:].strip()
                if not payload or payload == b"[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except Exception:
                    return None
                # 兼容仅带 event 字段（而非 type）的 SSE JSON
                if isinstance(obj, dict) and not obj.get("type") and isinstance(obj.get("event"), str):
                    obj["type"] = obj["event"]
                return obj
        return None

    @staticmethod
    def _is_output_event(ev):
        """该事件是否代表模型实际产出。

        注意：纯空白文本不算产出——真实案例里模型"空回合"输出的就是
        一段 \\n\\n，必须识别为空，否则防护失效。
        """
        if not isinstance(ev, dict):
            return False
        t = ev.get("type") or ""
        if t == "response.output_text.delta":
            return bool((ev.get("delta") or "").strip())
        if t == "response.function_call_arguments.delta":
            return True
        if t == "response.output_item.added":
            it = ev.get("item") or {}
            # message 项不算产出（等文本增量），reasoning 也不算；
            # 只有真正的工具调用项才算
            return isinstance(it, dict) and it.get("type") in (
                "function_call", "custom_tool_call", "local_shell_call", "mcp_call")
        return False

    def _relay_stream(self, resp, body, headers, ns_map, t0, nudges_left, id_tag=""):
        try:
            return self._relay_stream_impl(resp, body, headers, ns_map, t0, nudges_left, id_tag)
        finally:
            emit_event("stream.output.finished", getattr(_thread_ctx, "status", "running"),
                       "stream output finished", {
                           "tools_seen": getattr(_thread_ctx, "tools_seen", 0),
                           "text_chars": getattr(_thread_ctx, "text_chars", 0),
                       })

    def _relay_stream_impl(self, resp, body, headers, ns_map, t0, nudges_left, id_tag=""):
        """
        直通流转发，带三层回合防护：

        1. 产出检测：看见第一个实际产出事件前，把已到达事件扣在手里不发
           （Codex 无感）；响应结束时若没有任何产出（空回合），整个丢弃。
        2. 计划回合检测：输出了实质文本但零工具调用且像交接摘要/执行计划时，
           扣住 completed，带「立即执行」指令重发；Codex 看到的是同一条流。
        3. 自动续跑：两种情况都向上游重发，最多 AUTO_CONTINUE_MAX 次，
           Codex 不消耗自己的回合和重试预算。
        """
        hold = []          # 扣留的事件（产出出现前不发）
        got_output = False
        saw_completed = False
        saw_tool_call = False
        text_buf = []
        completed_raw = None
        cont_tag = id_tag
        et_counts = {}   # [diag] 事件类型计数，仅可疑回合输出

        def send(raw):
            self.wfile.write(_remap_sse_ids(raw, cont_tag) + b"\n\n")
            self.wfile.flush()

        buf = b""
        try:
            while True:
                if _is_stopped():
                    set_request_status("cancelled", reason="proxy stopped")
                    emit_event("request.cancelled", "cancelled", "proxy stopped", level="warn")
                    return
                chunk = resp.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n\n" in buf:
                    raw, buf = buf.split(b"\n\n", 1)
                    raw = self._rewrite_sse(raw, ns_map)
                    ev = self._sse_json(raw)
                    if isinstance(ev, dict):
                        et = ev.get("type") or ""
                        et_counts[et] = et_counts.get(et, 0) + 1
                        if et in ("response.completed", "response.incomplete", "response.failed"):
                            saw_completed = True
                        if et == "response.output_text.delta":
                            text_buf.append(ev.get("delta") or "")
                        if et in ("response.function_call_arguments.delta",
                                  "response.custom_tool_call_input.delta"):
                            saw_tool_call = True
                        if et == "response.output_item.added":
                            it = ev.get("item") or {}
                            if isinstance(it, dict) and it.get("type") in (
                                    "function_call", "custom_tool_call",
                                    "local_shell_call", "mcp_call"):
                                saw_tool_call = True
                    if not got_output and self._is_output_event(ev):
                        got_output = True
                        for h in hold:
                            send(h)
                        hold.clear()
                    if et == "response.completed":
                        completed_raw = raw  # 先扣住：判定是否计划回合后再决定发不发
                    elif got_output:
                        send(raw)
                    else:
                        hold.append(raw)
        except (BrokenPipeError, ConnectionResetError):
            log("client disconnected mid-stream %s (%.1fs)" % (self.path, time.monotonic() - t0))
            set_request_status("cancelled", tools_seen=1 if saw_tool_call else 0,
                               text_chars=len("".join(text_buf)))
            return

        _thread_ctx.tools_seen = 1 if saw_tool_call else 0
        _thread_ctx.text_chars = len("".join(text_buf))

        # 停止后绝不进入自动续跑（plan/stall 与 empty 两条路径）
        if _is_stopped():
            set_request_status("cancelled", reason="proxy stopped")
            emit_event("request.cancelled", "cancelled", "proxy stopped", level="warn")
            return

        if got_output:
            # 没真正干活的回合（长计划/短承诺）：文本照常发给用户，但扣住 completed，
            # 追加执行指令重发。三类判定统一到 _is_noop_turn。
            _txt = "".join(text_buf)
            # [diag] 可疑回合：有文本产出但零工具调用（空转/放弃执行的高发形态）。
            # 记录完整事件序列 + 文本原文 + 各判定，弄清为何未被 nudge 拦住。
            log("[diag] stream turn: got_output=%s saw_tool=%s text_len=%d text=%r "
                "completed=%s noop=%s plan=%s stall=%s nudges_left=%d events=%s"
                % (got_output, saw_tool_call, len(_txt), _txt[:160], saw_completed,
                   _is_noop_turn(_txt, saw_tool_call),
                   _is_plan_only(_txt, saw_tool_call),
                   _is_stall_only(_txt, saw_tool_call),
                   nudges_left, et_counts))
            if nudges_left > 0 and _is_noop_turn(_txt, saw_tool_call):
                _kind = "plan" if _is_plan_only(_txt, saw_tool_call) else "stall"
                _msg = PLAN_NUDGE_MSG if _kind == "plan" else STALL_NUDGE_MSG
                log("%s-only output on %s (%.1fs), nudges_left=%d"
                    % (_kind, self.path, time.monotonic() - t0, nudges_left))
                try:
                    resp.close()
                except Exception:
                    pass
                new_body = _build_nudged_body(body, _msg)
                if new_body:
                    emit_event("auto_continue.started", "running", "plan/stall continue",
                               {"kind": _kind, "nudges_left": nudges_left})
                    h = dict(headers)
                    h["Content-Length"] = str(len(new_body))
                    req = urllib.request.Request(_upstream_url(self.path), data=new_body,
                                                 method="POST", headers=h)
                    try:
                        resp2 = _open_with_ratelimit(req, "plan-continue %s" % self.path)
                    except ProxyStopped:
                        return
                    except Exception as e:
                        log("plan-continue upstream error: %r" % (e,))
                        if completed_raw:
                            send(completed_raw)
                        return
                    self._relay_stream(resp2, new_body, headers, ns_map, t0,
                                       nudges_left - 1, "c%d_" % (AUTO_CONTINUE_MAX - nudges_left))
                    return
            if completed_raw:
                send(completed_raw)
            if not saw_completed:
                log("WARNING: upstream %s stream ended WITHOUT response.completed (%.1fs)"
                    % (self.path, time.monotonic() - t0))
                self._send_fail_event("upstream_stream_incomplete",
                                      "upstream stream ended without response.completed")
                set_request_status("stream_incomplete", tools_seen=1 if saw_tool_call else 0,
                                   text_chars=len(_txt))
            else:
                set_request_status("success", tools_seen=1 if saw_tool_call else 0,
                                   text_chars=len(_txt))
            return

        # ---- 空响应：丢弃，自动续跑 ----
        log("[diag] EMPTY turn: saw_tool=%s text_len=%d text=%r completed=%s nudges_left=%d events=%s"
            % (saw_tool_call, len("".join(text_buf)), "".join(text_buf)[:160], saw_completed,
               nudges_left, et_counts))
        log("empty output response on %s (%.1fs), nudges_left=%d"
            % (self.path, time.monotonic() - t0, nudges_left))
        try:
            resp.close()
        except Exception:
            pass

        if nudges_left > 0:
            new_body = _build_nudged_body(body)
            if new_body:
                emit_event("auto_continue.started", "running", "empty-turn continue",
                           {"kind": "empty", "nudges_left": nudges_left})
                h = dict(headers)
                h["Content-Length"] = str(len(new_body))
                req = urllib.request.Request(_upstream_url(self.path), data=new_body,
                                             method="POST", headers=h)
                try:
                    resp2 = _open_with_ratelimit(req, "auto-continue %s" % self.path)
                except ProxyStopped:
                    return
                except Exception as e:
                    log("auto-continue upstream error: %r" % (e,))
                    self._send_fail_event("auto_continue_failed", repr(e))
                    return
                log("auto-continue -> %s 200 (%.1fs)" % (self.path, time.monotonic() - t0))
                self._relay_stream(resp2, new_body, headers, ns_map, t0, nudges_left - 1)
                return

        # 续跑次数用尽/构造失败：丢弃空响应（含扣留事件），合成 failed 收尾
        hold.clear()
        set_request_status("stream_incomplete", tools_seen=1 if saw_tool_call else 0,
                           text_chars=0)
        self._send_fail_event("empty_output",
                              "model returned empty output; auto-continue exhausted")

    @staticmethod
    def _rewrite_sse(raw, ns_map):
        """重写单个 SSE 事件块：data: 里的 JSON 需还原 namespace 形式。"""
        if not ns_map:
            return raw
        lines = raw.split(b"\n")
        out = []
        for line in lines:
            if line.startswith(b"data: ") and not line.startswith(b"data: [DONE]"):
                try:
                    j = json.loads(line[6:])
                    j = restore_namespace_calls(j, ns_map)
                    line = b"data: " + json.dumps(j, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
            out.append(line)
        return b"\n".join(out)

    def _bridge_chat(self, chat_body, headers, ns_map, nudges_left=AUTO_CONTINUE_MAX, id_tag=""):
        """
        把已转换好的 Chat Completions 请求发往 /v1/chat/completions，
        并把 Chat 的流式响应实时转写成 Responses SSE 事件流回给 Codex。
        """
        t0 = time.monotonic()
        url = _upstream_url("/v1/chat/completions")
        h = dict(headers)
        h["Content-Type"] = "application/json"
        h["Accept"] = "text/event-stream"
        h["Content-Length"] = str(len(chat_body))
        h.pop("Transfer-Encoding", None)
        req = urllib.request.Request(url, data=chat_body, method="POST", headers=h)

        try:
            resp = _open_with_ratelimit(req, "chat bridge")
        except urllib.error.HTTPError as e:
            data = getattr(e, "_agnes_body", b"") or e.read()
            with _lock:
                _stats["errors"] += 1
            log("chat bridge -> %s: %s" % (e.code, data[:400].decode("utf-8", "replace")))
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        except Exception as e:
            with _lock:
                _stats["errors"] += 1
            log("chat bridge error: %r" % (e,))
            data = json.dumps({"error": {"message": "agnes-proxy chat bridge error: %r" % (e,),
                                         "type": "proxy_error"}}).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        try:
            _cb = json.loads(chat_body)
            model = _cb.get("model", DEFAULT_MODEL)
            # 诊断：确认图片桥请求里工具定义/图片/推理块的实际数量，便于定位"只说不做"
            _n_tools = len(_cb.get("tools") or [])
            _n_rc = sum(1 for m in (_cb.get("messages") or [])
                        if isinstance(m, dict) and m.get("reasoning_content"))
            log("chat bridge payload: %d msgs, %d tools, %d reasoning_content"
                % (len(_cb.get("messages") or []), _n_tools, _n_rc))
        except Exception:
            model = DEFAULT_MODEL
        resp_id = "resp_bridge_%d" % threading.get_ident()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        log("chat bridge upstream 200 (%.1fs)" % (time.monotonic() - t0))

        _ev_count = [0]
        _rc = 0
        try:
            for m in json.loads(chat_body).get("messages") or []:
                if isinstance(m, dict) and m.get("reasoning_content"):
                    _rc += 1
        except Exception:
            pass
        log("chat bridge: %d messages with reasoning_content" % _rc)

        def raw_send(data):
            self.wfile.write(data)

        pending_emit = []   # 产出出现前扣留的事件
        got_out = [False]

        def emit(ev):
            _ev_count[0] += 1
            _dump_bridge("emit", ev)
            data = b"data: " + json.dumps(ev, ensure_ascii=False).encode("utf-8") + b"\n\n"
            if got_out[0]:
                raw_send(data)
                return
            # 产出检测：第一个实际产出事件触发放行
            if self._is_output_event(ev):
                got_out[0] = True
                pending_emit.append(data)
                for p in pending_emit:
                    raw_send(p)
                pending_emit[:] = []
                self.wfile.flush()
                return
            if ev.get("type") == "response.completed":
                return  # 空响应的 completed 扣住不发
            pending_emit.append(data)

        emit({"type": "response.created",
              "response": {"id": resp_id, "model": model, "status": "in_progress", "output": []}})

        out_slots = []            # 最终 output 数组（占位 None）
        msg_state = None          # {"id", "output_index", "full": [str]}
        calls = {}                # chat tool_call index -> 状态
        usage = {}

        def finalize():
            """产出最终事件；completed 由调用方决定何时发出（计划回合要扣住）。"""
            if msg_state is not None:
                text = "".join(msg_state["full"])
                item = {"id": msg_state["id"], "type": "message", "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}
                out_slots[msg_state["output_index"]] = item
                emit({"type": "response.output_text.done",
                      "item_id": msg_state["id"],
                      "output_index": msg_state["output_index"],
                      "content_index": 0, "text": text})
                emit({"type": "response.output_item.done",
                      "output_index": msg_state["output_index"], "item": item})
            for idx in sorted(calls):
                st = calls[idx]
                name, args = st["name"], st["args"]
                if name in ns_map:
                    # 保持标准 function_call 形态，只注入 namespace 字段供 Codex 派发
                    item = {"id": st["item_id"], "type": "function_call", "call_id": st["id"],
                            "name": name, "namespace": ns_map[name],
                            "tool_name": name.split("__", 1)[1],
                            "arguments": args, "status": "completed"}
                else:
                    item = {"id": st["item_id"], "type": "function_call", "call_id": st["id"],
                            "name": name, "arguments": args, "status": "completed"}
                out_slots[st["output_index"]] = item
                emit({"type": "response.function_call_arguments.done",
                      "item_id": st["item_id"], "output_index": st["output_index"],
                      "arguments": args})
                emit({"type": "response.output_item.done",
                      "output_index": st["output_index"], "item": item})
        def emit_completed():
            pt = usage.get("prompt_tokens", 0)
            ct = usage.get("completion_tokens", 0)
            emit({"type": "response.completed",
                  "response": {"id": resp_id, "model": model, "status": "completed",
                               "output": [x for x in out_slots if x is not None],
                               "usage": {"input_tokens": pt, "output_tokens": ct,
                                         "total_tokens": usage.get("total_tokens", pt + ct)}}})

        buf = b""
        try:
            while True:
                if _is_stopped():
                    set_request_status("cancelled", reason="proxy stopped")
                    emit_event("request.cancelled", "cancelled", "proxy stopped", level="warn")
                    return
                chunk = resp.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == b"[DONE]":
                        continue
                    try:
                        ev = json.loads(payload)
                    except Exception:
                        continue
                    _dump_bridge("chat-raw", payload.decode("utf-8", "replace")[:600])
                    if ev.get("usage"):
                        usage = ev["usage"]
                    choices = ev.get("choices") or []
                    if not choices:
                        continue
                    d = choices[0].get("delta") or {}

                    txt = d.get("content")
                    if txt:
                        if msg_state is None:
                            msg_state = {"id": "msg_%s0" % id_tag,
                                         "output_index": len(out_slots), "full": []}
                            out_slots.append(None)
                            emit({"type": "response.output_item.added",
                                  "output_index": msg_state["output_index"],
                                  "item": {"id": msg_state["id"], "type": "message",
                                           "role": "assistant", "status": "in_progress",
                                           "content": []}})
                        msg_state["full"].append(txt)
                        emit({"type": "response.output_text.delta",
                              "item_id": msg_state["id"],
                              "output_index": msg_state["output_index"],
                              "content_index": 0, "delta": txt})

                    for tc in d.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        idx = tc.get("index", 0)
                        fn = tc.get("function") or {}
                        st = calls.get(idx)
                        if st is None:
                            st = {"id": tc.get("id") or ("call_%d" % idx),
                                  "name": "", "args": "",
                                  "item_id": "fc_%s%d" % (id_tag, idx),
                                  "output_index": None}
                            calls[idx] = st
                        if tc.get("id"):
                            st["id"] = tc["id"]
                        n = fn.get("name")
                        if n:
                            st["name"] += n
                        a = fn.get("arguments")
                        if a:
                            st["args"] += a
                        if st["output_index"] is None:
                            st["output_index"] = len(out_slots)
                            out_slots.append(None)
                            emit({"type": "response.output_item.added",
                                  "output_index": st["output_index"],
                                  "item": {"id": st["item_id"], "type": "function_call",
                                           "call_id": st["id"], "name": st["name"],
                                           "arguments": "", "status": "in_progress"}})
                        if a:
                            emit({"type": "response.function_call_arguments.delta",
                                  "item_id": st["item_id"],
                                  "output_index": st["output_index"], "delta": a})
            finalize()
            plan_text = "".join(msg_state["full"]) if msg_state else ""
            if got_out[0] and nudges_left > 0 and _is_noop_turn(plan_text, bool(calls)):
                _kind = "plan" if _is_plan_only(plan_text, bool(calls)) else "stall"
                _msg = PLAN_NUDGE_MSG if _kind == "plan" else STALL_NUDGE_MSG
                log("chat bridge %s-only output -> auto-continue (left=%d, %.1fs)"
                    % (_kind, nudges_left, time.monotonic() - t0))
                nb = _build_nudged_chat_body(chat_body, _msg)
                if nb:
                    self._bridge_chat(nb, headers, ns_map, nudges_left - 1,
                                      "c%d_" % (AUTO_CONTINUE_MAX - nudges_left))
                    return
            if not got_out[0]:
                # 空响应：自动续跑，或次数用尽后放行扣留事件并补 completed
                nb = _build_nudged_chat_body(chat_body) if nudges_left > 0 else None
                if nb:
                    log("chat bridge empty output -> auto-continue (left=%d, %.1fs)"
                        % (nudges_left, time.monotonic() - t0))
                    self._bridge_chat(nb, headers, ns_map, nudges_left - 1,
                                      "c%d_" % (AUTO_CONTINUE_MAX - nudges_left))
                    return
            if got_out[0]:
                emit_completed()
            else:
                for p in pending_emit:
                    raw_send(p)
                pending_emit[:] = []
                raw_send(b"data: " + json.dumps({
                    "type": "response.completed",
                    "response": {"id": resp_id, "model": model, "status": "completed",
                                 "output": [], "usage": {"input_tokens": 0, "output_tokens": 0}},
                }, ensure_ascii=False).encode("utf-8") + b"\n\n")
            self.wfile.flush()
            log("chat bridge done (%.1fs, %d events, usage=%s)" % (
                time.monotonic() - t0, _ev_count[0], usage or "none"))
        except (BrokenPipeError, ConnectionResetError):
            log("chat bridge client disconnected mid-stream (%.1fs, %d events)" % (
                time.monotonic() - t0, _ev_count[0]))
        except Exception as e:
            log("chat bridge stream error: %r" % (e,))
            try:
                for p in pending_emit:
                    raw_send(p)
                pending_emit[:] = []
                self._send_fail_event("bridge_stream_error", repr(e))
            except Exception:
                pass
        finally:
            try:
                resp.close()
            except Exception:
                pass
        with _lock:
            _stats["requests"] += 1

    def do_POST(self):
        self._relay("POST")

    def do_GET(self):
        self._relay("GET")


def main():
    global DEFAULT_MODEL
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    args = ap.parse_args()

    DEFAULT_MODEL = args.model
    for k in list(MODEL_ALIASES):
        MODEL_ALIASES[k] = args.model

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    log("listening on http://127.0.0.1:%d/v1 -> %s (model=%s)" % (args.port, UPSTREAM, args.model))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
