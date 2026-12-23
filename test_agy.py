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

    def test_manual_title_after_first_turn_is_protected(self):
        self.begin("哈喽")
        self.title = "Casual Greeting"
        self.event("Stop")
        self.assertEqual(self.writes, ["日常问候"])
        # 首轮结束后用户手动改名，后续请求不再覆盖。
        self.title = "我的自定义名称"
        self.prompt = "请修复波形错位"
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": self.prompt}) + "\n")
        self.assertEqual(self.event("PreInvocation"), {})
        self.event("Stop")
        self.assertEqual(self.writes, ["日常问候"])

    def test_manual_title_during_non_empty_turn_is_protected(self):
        self.begin("哈喽")
        self.event("Stop")
        self.begin("请修复波形错位")
        self.title = "我的自定义名称"
        self.event("Stop")
        self.assertEqual(self.writes, ["日常问候"])

    def test_candidate_overrides_mid_turn_chinese_and_digit_english_titles(self):
        # 复现 AGY 首轮中途自动生成含数字的英文标题（如 64-bit）
        key = self.begin("看看这个问题")
        self.title = "Audio 64-bit Export Review"
        self.assertTrue(hook.propose("agy", "example", key, "排查64位导出、采样异常"))
        self.event("Stop")
        self.assertEqual(self.writes, ["排查64位导出、采样异常"])

    def test_candidate_overrides_mid_turn_chinese_auto_title(self):
        # 复现 AGY 首轮中途按附件名自动生成浅层中文标题
        key = self.begin("这个符合预期吗")
        self.title = "导出模块改造效果评估"
        self.assertTrue(hook.propose("agy", "example", key, "排查列表计数不实时刷新"))
        self.event("Stop")
        self.assertEqual(self.writes, ["排查列表计数不实时刷新"])

    def test_resumed_first_turn_with_english_auto_title(self):
        # 复现首轮中断后次轮发“继续”时 AGY 已提前落盘英文自动标题
        self.title = "Audio Buffer Wrapper Crash Issue"
        key = self.begin("继续")
        self.assertTrue(hook.propose("agy", "example", key, "排查缓冲封装空指针异常"))
        self.event("Stop")
        self.assertEqual(self.writes, ["排查缓冲封装空指针异常"])

    def test_preset_chinese_title_is_protected(self):
        # 预置中文标题不应被覆盖
        self.title = "复核搜索排序实验指标"
        self.prompt = "请复核这组数据"
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": self.prompt}) + "\n")
        self.assertEqual(self.event("PreInvocation"), {})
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
