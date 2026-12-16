#!/usr/bin/env python3
"""codex-spring 离线单测：零第三方依赖，python3 -m unittest discover -s tests -v"""
import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("spring_proxy", ROOT / "spring_proxy.py")
spring = importlib.util.module_from_spec(spec)
sys.modules["spring_proxy"] = spring
spec.loader.exec_module(spring)


def sse(ev):
    return b"data: " + json.dumps(ev, ensure_ascii=False).encode("utf-8") + b"\n\n"


class FakeResp:
    def __init__(self, events):
        self.buf = b"".join(sse(e) for e in events)
        self.closed = False

    def read(self, n=4096):
        if not self.buf:
            return b""
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self):
        self.closed = True


PLAN = "# CONTEXT CHECKPOINT — 任务摘要\n" + ("列了任务但没执行的长篇计划。" * 80)


class ProtocolTests(unittest.TestCase):
    def test_map_model(self):
        spring.DEFAULT_MODEL = "upstream-model"
        spring.MODEL_ALIASES = {"gpt-5.2-codex": "upstream-model"}
        self.assertEqual(spring.map_model("gpt-5.2-codex"), "upstream-model")
        self.assertEqual(spring.map_model("whatever"), "upstream-model")
        self.assertEqual(spring.map_model("upstream-model"), "upstream-model")

    def test_flatten_namespace_tools(self):
        tools = [{"type": "namespace", "name": "ns", "tools": [
            {"type": "function", "name": "read", "parameters": {}},
            {"type": "weird", "name": "nope"},
        ]}]
        out, ns_map = spring.flatten_tools(tools)
        self.assertEqual([t["name"] for t in out], ["ns__read"])
        self.assertEqual(ns_map["ns__read"], "ns")

    def test_sanitize_function_call_output(self):
        payload = {"input": [
            {"type": "function_call_output", "call_id": "c1",
             "output": [{"type": "output_text", "text": "ok"}, {"type": "output_text", "text": "!"}]},
            {"type": "reasoning", "summary": ["x"]},
        ]}
        changed, notes, extracted = spring.sanitize_input(payload)
        self.assertTrue(changed)
        self.assertEqual(payload["input"], [
            {"type": "function_call_output", "call_id": "c1", "output": "ok!"},
            {"type": "reasoning", "summary": ["x"]}])
        self.assertFalse(any("dropped item type='reasoning'" == n for n in notes))

    def test_reasoning_passthrough_and_drop_switch(self):
        """直连路径原样回传 reasoning（含 encrypted_content），仅剥私有字段；开关可回退。"""
        item = {"type": "reasoning", "id": "rs_1", "summary": [],
                "content": [{"type": "reasoning_text", "text": "先读文件"}],
                "encrypted_content": "sglang-reasoning-v1.XXXX",
                "internal_chat_message_metadata_passthrough": {"turn_id": "t1"}}
        payload = {"input": [item]}
        spring.sanitize_input(payload)
        r = payload["input"][0]
        self.assertEqual(r["encrypted_content"], "sglang-reasoning-v1.XXXX")
        self.assertNotIn("internal_chat_message_metadata_passthrough", r)

        spring.DROP_REASONING = True
        try:
            payload = {"input": [dict(item)]}
            spring.sanitize_input(payload)
            self.assertEqual(payload["input"], [])
        finally:
            spring.DROP_REASONING = False

    def test_retry_after_formats(self):
        self.assertEqual(spring._parse_retry_after("3"), 3.0)
        self.assertIsNotNone(spring._parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"))
        self.assertIsNone(spring._parse_retry_after("nonsense"))

    def test_stall_only_detection(self):
        """短承诺句（我先定位/继续）识别为无产出，正常短回答不误伤。"""
        stalls = ["先定位这个场景是哪个文件，看布局代码。", "继续。先定位这个场景。",
                  "收到，我继续。我先把每个场景逐格复查一遍。",
                  "没断，刚要动手。现在开始定位这个场景。",
                  # 2026-12-08 实测："复述需求 + 我会先按...验证" 长承诺句，
                  # 旧 intent 表只有"我先"，整句漏判后直接停住。
                  "我看到你指的是画面里的四个分镜标题/大标题互相叠到正文和控件上了。"
                  "我会先按截图里的文案定位对应合成页，再直接修掉重叠并做一轮布局验证。"]
        normals = ["橙色", "这个场景有重叠问题，建议调整标题位置。",
                   "已修复，字幕关键词改为 #FF7A18。",
                   "这是一份完整的项目总结报告，包含三个部分：架构、实现和测试。"]
        for t in stalls:
            self.assertTrue(spring._is_stall_only(t, False), t)
        for t in normals:
            self.assertFalse(spring._is_stall_only(t, False), t)
        # 有工具调用时不算空转
        self.assertFalse(spring._is_stall_only("先定位这个场景", True))
        # 统一判定函数覆盖两类
        self.assertTrue(spring._is_noop_turn("继续。先定位这个场景。", False))
        self.assertTrue(spring._is_noop_turn(PLAN, False))

    def test_plan_only_detection(self):
        self.assertTrue(spring._is_plan_only(PLAN, False))
        self.assertFalse(spring._is_plan_only(PLAN, True))       # 已调用工具
        self.assertFalse(spring._is_plan_only("好的，已改完。", False))  # 正常短回复
        self.assertFalse(spring._is_plan_only("\n\n", False))    # 空回合另有判定

    def test_rewrite_request_merges_additional_tools(self):
        body = json.dumps({
            "model": "gpt-5.2-codex", "instructions": "You are Codex.", "stream": True,
            "input": [{"type": "additional_tools", "tools": [
                {"type": "function", "name": "read", "parameters": {}}]}],
        }).encode()
        new, ns_map, changed, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        out = json.loads(new)
        self.assertTrue(changed)
        self.assertFalse(chat_mode)
        self.assertIn("read", [t["name"] for t in out["tools"]])
        self.assertIn(spring.TURN_RULE_MARK, out["instructions"])

    def test_rewrite_request_drops_tool_choice_without_tools(self):
        body = json.dumps({
            "model": "m", "stream": True, "tool_choice": "auto",
            "input": [{"type": "message", "role": "user", "content": "hi"}],
        }).encode()
        new, _, changed, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        self.assertTrue(changed)
        self.assertFalse(chat_mode)
        self.assertNotIn("tool_choice", json.loads(new))

    def test_prepass_images_replaces_image_with_description(self):
        """默认策略：图片经一次性理解后以文本注入，不再走 chat 协议桥。"""
        spring.VISION_CACHE.clear()
        spring._vision_describe_one = lambda u, h: "截图显示标题叠在正文上"
        try:
            j = {"input": [{"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "帮我修这个重叠"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
            ]}]}
            changed = spring.prepass_images(j, {})
            self.assertTrue(changed)
            self.assertFalse(spring.responses_input_has_image(j))
            content = j["input"][0]["content"]
            self.assertIsInstance(content, str)
            self.assertIn("帮我修这个重叠", content)
            self.assertIn("截图显示标题叠在正文上", content)
        finally:
            del spring._vision_describe_one

    def test_prepass_images_cache_avoids_repeat_vision_call(self):
        """同一张图片只理解一次，后续命中缓存。"""
        spring.VISION_CACHE.clear()
        calls = []
        def fake(u, h):
            calls.append(u)
            return "描述"
        spring._vision_describe_one = fake
        try:
            j = {"input": [{"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64,SAME"},
            ]}]}
            spring.prepass_images(j, {})
            self.assertEqual(len(calls), 1)  # 第一次理解
            spring.prepass_images(j, {})
            self.assertEqual(len(calls), 1)  # 第二次图片已变文本，不再调用
            # 缓存命中场景：新消息里放同一张图，直接走缓存不重复理解
            j2 = {"input": [{"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64,SAME"},
            ]}]}
            spring.prepass_images(j2, {})
            self.assertEqual(len(calls), 1)
        finally:
            del spring._vision_describe_one

    def test_vision_fingerprint_is_content_based(self):
        """同一张图换成 data URI / 本地路径 / file:// 应算同一指纹。"""
        raw = b"\x89PNG\r\n\x1a\nFIXTURE"
        uri = "data:image/png;base64," + base64.b64encode(raw).decode()
        fd, path = tempfile.mkstemp(suffix=".png")
        try:
            os.write(fd, raw); os.close(fd)
            fps = {spring._vision_fingerprint(uri), spring._vision_fingerprint(path),
                   spring._vision_fingerprint("file://" + path)}
            self.assertEqual(len(fps), 1, "跨形态内容指纹应一致")
            other = "data:image/png;base64," + base64.b64encode(b"DIFFERENT").decode()
            self.assertNotEqual(spring._vision_fingerprint(other), fps.pop())
        finally:
            os.unlink(path)

    def test_vision_cache_hits_across_url_forms(self):
        """先用 data URI 转写，再换成同一张图的本地路径，应命中缓存不重复调用。"""
        spring.VISION_CACHE.clear()
        calls = []
        spring._vision_describe_one = lambda u, h: (calls.append(u) or "描述")
        try:
            raw = b"same-bytes"
            uri = "data:image/png;base64," + base64.b64encode(raw).decode()
            fd, path = tempfile.mkstemp(suffix=".png")
            try:
                os.write(fd, raw); os.close(fd)
                self.assertEqual(spring._vision_describe_urls([uri], {})[0], "描述")
                spring._vision_describe_urls([path], {})
                self.assertEqual(len(calls), 1, "换路径应命中缓存")
            finally:
                os.unlink(path)
        finally:
            del spring._vision_describe_one

    def test_vision_failure_hints_retry_and_not_cached(self):
        """转写失败给可执行的重试提示，且不写缓存（否则重新截图仍命中失败）。"""
        spring.VISION_CACHE.clear()
        spring._vision_describe_one = lambda u, h: None
        try:
            uri = "data:image/jpeg;base64," + base64.b64encode(b"fail").decode()
            msg = spring._vision_describe_urls([uri], {})[0]
            self.assertIn("view_image", msg)
            self.assertNotIn("[图片内容无法解析]", msg)
            self.assertEqual(len(spring.VISION_CACHE), 0, "失败不应写入缓存")
        finally:
            del spring._vision_describe_one

    def test_rewrite_request_stays_responses_for_sanitized_input(self):
        """清洗后的纯文本 input 保持 Responses 直连，不切 chat。"""
        body = json.dumps({
            "model": "m", "stream": True,
            "input": [{"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "看图"},
            ]}],
        }).encode()
        new, _, changed, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        self.assertFalse(chat_mode)
        self.assertEqual(json.loads(new)["input"][0]["content"], "看图")

    def test_convert_to_chat_keeps_reasoning_chain(self):
        """底层函数仍能把 reasoning item 转成 reasoning_content（回滚开关用）。"""
        chat = spring.convert_to_chat({
            "model": "m",
            "input": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先想一步"}]},
                {"type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": "答案"}]},
            ],
        })
        self.assertEqual(chat["messages"][0]["reasoning_content"], "先想一步")

    def test_image_bridge_drops_reasoning_by_default(self):
        """图片桥默认丢弃历史推理块（防"承诺不执行"复读），但保留图片与工具。"""
        from unittest.mock import patch
        body = json.dumps({
            "model": "m", "stream": True,
            "tools": [{"type": "function", "function": {"name": "exec", "parameters": {}}}],
            "input": [
                {"type": "reasoning", "summary": [
                    {"type": "summary_text", "text": "我要去定位代码（未执行）"}]},
                {"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "看图"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                ]},
            ],
        }).encode()
        with patch.object(spring, "KEEP_BRIDGE_REASONING", False):
            new, _, _, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        self.assertTrue(chat_mode)
        chat = json.loads(new)
        # 推理块已丢弃：没有任何消息带 reasoning_content
        self.assertFalse(any(m.get("reasoning_content") for m in chat["messages"]))
        # 图片与工具仍在
        parts = chat["messages"][-1]["content"]
        self.assertIn("image_url", [p["type"] for p in parts])
        self.assertIn("exec", [t["function"]["name"] for t in chat["tools"]])

    def test_image_bridge_keeps_reasoning_when_opted_in(self):
        """回滚开关打开时，图片桥恢复保留 reasoning_content。"""
        from unittest.mock import patch
        body = json.dumps({
            "model": "m", "stream": True,
            "input": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先想一步"}]},
                {"type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": "上一步的回复"}]},
                {"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "看图"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                ]},
            ],
        }).encode()
        with patch.object(spring, "KEEP_BRIDGE_REASONING", True):
            new, _, _, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        self.assertTrue(chat_mode)
        chat = json.loads(new)
        self.assertTrue(any(m.get("reasoning_content") for m in chat["messages"]))

    def test_restore_namespace_calls(self):
        # Codex 桌面端要求保持标准 function_call 形态，只靠 namespace 字段派发；
        # 改 item type 或改事件 type 都会让工具调用卡死（2026-12-11 实测）。
        payload = {"type": "response.output_item.added",
                   "item": {"id": "i1", "type": "function_call", "name": "ns__sub"}}
        out = spring.restore_namespace_calls(payload, {"ns__sub": "ns"})
        self.assertEqual(out["item"]["type"], "function_call")
        self.assertEqual(out["item"]["name"], "ns__sub")
        self.assertEqual(out["item"]["namespace"], "ns")
        self.assertEqual(out["item"]["tool_name"], "sub")

        # .done 事件名必须保持标准名，Codex 靠它收尾工具调用
        done = {"type": "response.function_call_arguments.done",
                "name": "ns__sub", "arguments": "{}"}
        out2 = spring.restore_namespace_calls(done, {"ns__sub": "ns"})
        self.assertEqual(out2["type"], "response.function_call_arguments.done")
        self.assertNotIn("namespace_call_arguments", out2["type"])
        self.assertEqual(out2["namespace"], "ns")

    def test_output_event_ignores_whitespace(self):
        self.assertFalse(spring.Handler._is_output_event(
            {"type": "response.output_text.delta", "delta": "\n\n"}))
        self.assertTrue(spring.Handler._is_output_event(
            {"type": "response.output_text.delta", "delta": "hi"}))
        self.assertTrue(spring.Handler._is_output_event(
            {"type": "response.output_item.added", "item": {"type": "function_call"}}))

    def test_nudge_body(self):
        body = json.dumps({"model": "m", "input": [{"type": "message", "role": "user", "content": "hi"}]}).encode()
        out = json.loads(spring._build_nudged_body(body, "请继续"))
        self.assertEqual(out["input"][-1]["content"], "请继续")
        self.assertTrue(out["stream"])

    def test_version_matches_changelog(self):
        self.assertEqual(spring.__version__, "0.5.1")


class StreamTests(unittest.TestCase):
    def test_plan_only_turn_auto_continues(self):
        """模拟：第一轮只输出 checkpoint，第二轮调用工具；应自动续跑且不发第一轮的 completed。"""
        first = FakeResp([
            {"type": "response.created", "response": {"id": "r1", "status": "in_progress", "output": []}},
            {"type": "response.output_text.delta", "item_id": "msg_0", "output_index": 0,
             "delta": PLAN},
            {"type": "response.completed", "response": {"id": "r1", "status": "completed", "output": []}},
        ])
        second = FakeResp([
            {"type": "response.output_item.added", "output_index": 0,
             "item": {"id": "msg_0", "type": "function_call", "name": "exec"}},
            {"type": "response.function_call_arguments.delta", "item_id": "msg_0",
             "output_index": 0, "delta": "{}"},
            {"type": "response.completed", "response": {"id": "r2", "status": "completed", "output": []}},
        ])
        seen = {}

        def fake_open(req, what):
            seen["what"] = what
            seen["body"] = json.loads(req.data)
            return second

        orig = spring._open_with_ratelimit
        spring._open_with_ratelimit = fake_open
        try:
            handler = SimpleNamespace(path="/v1/responses", wfile=io.BytesIO(),
                             _rewrite_sse=spring.Handler._rewrite_sse,
                             _sse_json=spring.Handler._sse_json,
                             _is_output_event=spring.Handler._is_output_event)
            handler._relay_stream = lambda *a, **kw: spring.Handler._relay_stream(handler, *a, **kw)
            body = json.dumps({"model": "m", "input": [], "stream": True}).encode()
            spring.Handler._relay_stream(handler, first, body, {}, {}, __import__("time").monotonic(), 2)
        finally:
            spring._open_with_ratelimit = orig

        text = handler.wfile.getvalue().decode("utf-8")
        self.assertIn("plan-continue", seen["what"])
        self.assertEqual(seen["body"]["input"][-1]["content"], spring.PLAN_NUDGE_MSG)
        self.assertIn("function_call", text)
        self.assertIn("c0_msg_0", text)          # 第二段流 id 已重编号
        self.assertEqual(text.count('"type": "response.completed"'), 1)  # 第一段 completed 被扣住
        self.assertTrue(first.closed)

    def test_empty_turn_auto_continues(self):
        first = FakeResp([
            {"type": "response.created", "response": {"id": "r1", "status": "in_progress", "output": []}},
            {"type": "response.output_text.delta", "item_id": "msg_0", "delta": "\n\n"},
            {"type": "response.completed", "response": {"id": "r1", "status": "completed", "output": []}},
        ])
        second = FakeResp([
            {"type": "response.output_text.delta", "item_id": "msg_0", "delta": "已继续"},
            {"type": "response.completed", "response": {"id": "r2", "status": "completed", "output": []}},
        ])
        seen = {}

        def fake_open(req, what):
            seen["what"] = what
            return second

        orig = spring._open_with_ratelimit
        spring._open_with_ratelimit = fake_open
        try:
            handler = SimpleNamespace(path="/v1/responses", wfile=io.BytesIO(),
                             _rewrite_sse=spring.Handler._rewrite_sse,
                             _sse_json=spring.Handler._sse_json,
                             _is_output_event=spring.Handler._is_output_event)
            handler._relay_stream = lambda *a, **kw: spring.Handler._relay_stream(handler, *a, **kw)
            body = json.dumps({"model": "m", "input": [], "stream": True}).encode()
            spring.Handler._relay_stream(handler, first, body, {}, {}, __import__("time").monotonic(), 2)
        finally:
            spring._open_with_ratelimit = orig

        text = handler.wfile.getvalue().decode("utf-8")
        self.assertIn("auto-continue", seen["what"])
        self.assertIn("已继续", text)
        self.assertNotIn("\\n\\n", text)

    def test_exhausted_plan_turn_lets_original_response_finish(self):
        """续跑预算用尽时不应再发请求，原 completed 正常放行。"""
        first = FakeResp([
            {"type": "response.output_text.delta", "item_id": "msg_0", "delta": PLAN},
            {"type": "response.completed", "response": {"id": "r1", "status": "completed", "output": []}},
        ])
        called = []
        handler = SimpleNamespace(path="/v1/responses", wfile=io.BytesIO(),
                                  _rewrite_sse=spring.Handler._rewrite_sse,
                                  _sse_json=spring.Handler._sse_json,
                                  _is_output_event=spring.Handler._is_output_event,
                                  _send_fail_event=lambda *a: called.append(a))
        handler._relay_stream = lambda *a, **kw: spring.Handler._relay_stream(handler, *a, **kw)
        body = json.dumps({"model": "m", "input": [], "stream": True}).encode()
        spring.Handler._relay_stream(handler, first, body, {}, {}, __import__("time").monotonic(), 0)

        text = handler.wfile.getvalue().decode("utf-8")
        self.assertEqual(text.count('"type": "response.completed"'), 1)
        self.assertEqual(called, [])


class RateLimitTests(unittest.TestCase):
    """Agnes 免费档 10 RPM：重试不复用脏 Request、429 长退避、滑动窗口限流。"""

    def test_retry_rebuilds_clean_request_and_long_429_backoff(self):
        calls = []
        sleeps = []

        class FakeResp:
            status = 200

        def fake_open(req, timeout=300):
            calls.append((req.get_method(), req.type, req.selector, req.data, id(req)))
            if len(calls) == 1:
                # 模拟 urllib ProxyHandler 原地改写 Request（type/selector/host）
                req.set_proxy("127.0.0.1:1087", "http")
                raise spring.urllib.error.HTTPError(
                    req.full_url, 429, "rate limited", {"Retry-After": None},
                    io.BytesIO(b'{"error":"rl"}'))
            if len(calls) == 2:
                raise spring.urllib.error.HTTPError(
                    req.full_url, 429, "rate limited", {"Retry-After": None},
                    io.BytesIO(b'{"error":"rl"}'))
            return FakeResp()

        req = spring.urllib.request.Request(
            "https://apihub.agnes-ai.com/v1/responses", data=b'{"x":1}', method="POST",
            headers={"Content-Type": "application/json", "Content-Length": "7"})
        fake_time = SimpleNamespace(monotonic=time.monotonic, time=time.time,
                                    sleep=lambda d: sleeps.append(d))
        with mock.patch.object(spring, "_opener", mock.Mock(open=fake_open)), \
             mock.patch.object(spring, "_rate_acquire"), \
             mock.patch.object(spring, "_rate_release"), \
             mock.patch.object(spring, "time", fake_time):
            resp = spring._open_with_ratelimit(req, "upstream /v1/responses")
        self.assertEqual(resp.status, 200)
        self.assertEqual(len(calls), 3)
        for method, rtype, selector, data, _rid in calls:
            self.assertEqual(method, "POST")
            self.assertEqual(rtype, "https", "重试必须保持 HTTPS（未退化成明文绝对 URL）")
            self.assertEqual(selector, "/v1/responses")
            self.assertEqual(data, b'{"x":1}')
        self.assertEqual(len({c[4] for c in calls}), 3, "每次重试必须重建 Request")
        self.assertGreaterEqual(sleeps[0], 10.0, "429 首次退避至少 10s")
        self.assertGreaterEqual(sleeps[1], 20.0, "429 二次退避至少 20s")
        self.assertLessEqual(sleeps[-1], 60.0)

    def test_rpm_sliding_window_blocks_requests_beyond_limit(self):
        old = (spring.RATE_RPM_LIMIT, spring.RATE_RPM_WINDOW, spring.RATE_MIN_INTERVAL)
        spring.RATE_RPM_LIMIT = 2
        spring.RATE_RPM_WINDOW = 0.4
        spring.RATE_MIN_INTERVAL = 0.0
        spring._rpm_times.clear()
        spring._rate_last[0] = 0.0
        try:
            spring._rate_acquire()
            spring._rate_release()
            spring._rate_acquire()
            spring._rate_release()
            t0 = time.monotonic()
            spring._rate_acquire()
            spring._rate_release()
            self.assertGreaterEqual(time.monotonic() - t0, 0.3, "第 3 个请求必须等待滑动窗口空位")
            self.assertLessEqual(len(spring._rpm_times), 2)
        finally:
            spring.RATE_RPM_LIMIT, spring.RATE_RPM_WINDOW, spring.RATE_MIN_INTERVAL = old
            spring._rpm_times.clear()


if __name__ == "__main__":
    unittest.main()
