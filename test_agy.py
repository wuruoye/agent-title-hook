"""用临时状态测试 AGY 首轮命名，不连接真实宿主或模型。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import agy
import hook


class AgyTitles(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.log = root / "transcript.jsonl"
        self.title = ""
        self.writes = []
        for replacement in (patch.object(hook, "HOME", root), patch.object(agy, "HOME", root),
                            patch.object(agy, "rpc", self.rpc)):
            replacement.start()
            self.addCleanup(replacement.stop)

    def rpc(self, method, *, conversationId, **kwargs):
        self.assertEqual(conversationId, "example")
        if method == "UpdateConversation":
            self.title = kwargs["annotations"]["title"]
            self.writes.append(self.title)
        else:
            self.assertEqual(method, "GetConversation")
        return {"annotations": {"title": self.title}, "state": {"summary": self.prompt}}

    def event(self, name):
        return hook.handle("agy", {"conversationId": "example", "hookEventName": name,
                                   "transcriptPath": str(self.log), "lastUserInput": self.prompt})

    def begin(self, prompt):
        self.prompt = prompt
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": prompt}) + "\n")
        self.assertIn("injectSteps", self.event("PreInvocation"))
        with hook.session("agy", "example") as state:
            return state["pending"]["key"]

    def test_greeting_then_task(self):
        self.begin("哈喽")
        self.title = "Casual Greeting"
        self.event("Stop")
        self.assertEqual(self.writes, ["日常问候"])
        self.begin("请修复波形错位")
        self.event("Stop")
        self.assertEqual(self.writes, ["日常问候", "修复波形错位"])

    def test_candidate_overrides_generated_title_once(self):
        key = self.begin("请解释雨滴如何折射光线")
        self.title = "Light Refraction in Raindrops"
        self.assertTrue(hook.propose("agy", "example", key, "雨滴折射原理"))
        self.assertFalse(hook.propose("agy", "example", key, "重复提交"))
        self.event("Stop")
        self.assertFalse(hook.propose("agy", "example", key, "过期提交"))
        self.event("Stop")
        self.assertEqual(self.writes, ["雨滴折射原理"])

    def test_manual_title_during_turn(self):
        self.begin("翻译")
        self.title = "我的自定义名称"
        self.event("Stop")
        self.assertFalse(self.writes)

    def test_short_task_without_candidate(self):
        self.begin("翻译")
        self.title = "Translation Request"
        self.event("Stop")
        self.assertEqual(self.writes, ["翻译"])

    def test_injected_banner_and_same_ts_input_do_not_lock_first_turn(self):
        self.prompt = "💬 跨会话消息 · Message from External Agent 15:28 · 历史同步"
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 508,
                "type": "USER_INPUT",
                "timestamp": "2026-12-22T08:16:03Z",
                "content": "<USER_REQUEST>\n梳理流程图交互偏好\n</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 509,
                "type": "USER_INPUT",
                "timestamp": "2026-12-22T08:16:03Z",
                "content": "<USER_REQUEST>\n💬 跨会话消息 · Message from External Agent 15:28 · 历史同步\n</USER_REQUEST>",
            }) + "\n")
        self.title = "父会话原标题"
        with patch.object(agy, "origin", return_value=(False, "parent", 506)), \
             patch.object(agy, "read", side_effect=lambda sid, **_: (self.title if sid == "example" else "父会话原标题", False)):
            res = self.event("PreInvocation")
            self.assertIn("injectSteps", res)
            self.event("Stop")
        self.assertEqual(self.writes, ["梳理流程图交互偏好 ← 父会话原标题"])

    def test_same_timestamp_consecutive_user_inputs_merge_as_one_turn(self):
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 1,
                "type": "USER_INPUT",
                "timestamp": "2026-12-22T08:16:03Z",
                "content": "修复波形错位",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "type": "USER_INPUT",
                "timestamp": "2026-12-22T08:16:03Z",
                "content": "补充边界条件",
            }) + "\n")
        prompt, _, count = agy.turn(
            {"conversationId": "example", "transcriptPath": str(self.log), "lastUserInput": "修复波形错位"},
            "",
            None,
        )
        self.assertEqual(count, 1)
        self.assertIn("修复波形错位", prompt)
        self.assertIn("补充边界条件", prompt)
