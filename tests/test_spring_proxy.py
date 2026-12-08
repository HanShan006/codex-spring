#!/usr/bin/env python3
"""codex-spring 离线单测：零第三方依赖，python3 -m unittest discover -s tests -v"""
import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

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
            {"type": "function_call_output", "call_id": "c1", "output": "ok!"}])
        self.assertTrue(any("dropped item type='reasoning'" == n for n in notes))

    def test_retry_after_formats(self):
        self.assertEqual(spring._parse_retry_after("3"), 3.0)
        self.assertIsNotNone(spring._parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"))
        self.assertIsNone(spring._parse_retry_after("nonsense"))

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

    def test_rewrite_request_switches_to_chat_for_images(self):
        body = json.dumps({
            "model": "m", "stream": True,
            "input": [{"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "看图"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
            ]}],
        }).encode()
        new, _, changed, chat_mode = spring.rewrite_request(body, spring.DEFAULT_MODEL)
        self.assertTrue(changed)
        self.assertTrue(chat_mode)
        chat = json.loads(new)
        parts = chat["messages"][-1]["content"]
        self.assertEqual([p["type"] for p in parts], ["text", "image_url"])
        self.assertEqual(parts[1]["image_url"]["url"], "data:image/png;base64,AAAA")

    def test_convert_to_chat_keeps_reasoning_chain(self):
        chat = spring.convert_to_chat({
            "model": "m",
            "input": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先想一步"}]},
                {"type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": "答案"}]},
            ],
        })
        self.assertEqual(chat["messages"][0]["reasoning_content"], "先想一步")

    def test_restore_namespace_calls(self):
        payload = {"type": "response.output_item.added",
                   "item": {"id": "i1", "type": "function_call", "name": "ns__sub"}}
        out = spring.restore_namespace_calls(payload, {"ns__sub": "ns"})
        self.assertEqual(out["item"]["type"], "namespace")
        self.assertEqual(out["item"]["name"], "ns")
        self.assertEqual(out["item"]["tool_name"], "sub")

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
        self.assertEqual(spring.__version__, "0.3.0")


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


if __name__ == "__main__":
    unittest.main()
