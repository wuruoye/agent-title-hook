"""用临时状态测试 Codex、Claude 及候选校验，不连接真实宿主。"""
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import agy
import codex_host
import hook
import session_titles


class CodexAndClaudeTitles(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = patch.object(hook, "HOME", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_codex_fork_empty_baseline_overrides_auto_title(self):
        threads = {
            "parent-1": {"id": "parent-1", "name": "设计图片检索初筛方案"},
            "child-1": {"id": "child-1", "name": "", "forkedFromId": "parent-1"},
        }
        writes = []

        @contextmanager
        def fake_server(_config):
            def rpc(method, **params):
                if method == "thread/read":
                    return {"thread": dict(threads[params["threadId"]])}
                if method == "thread/name/set":
                    threads[params["threadId"]]["name"] = params["name"]
                    writes.append(params["name"])
                    return {}
                raise AssertionError(method)
            yield rpc

        with patch.object(codex_host, "server", fake_server):
            hook.handle("codex", {"hook_event_name": "SessionStart", "session_id": "child-1", "source": "fork"})
            out = hook.handle("codex", {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "child-1",
                "turn_id": "turn-1",
                "prompt": "梳理向量召回与关键词匹配方案",
            })
            self.assertIn("hookSpecificOutput", out)
            with hook.session("codex", "child-1") as state:
                key = state["pending"]["key"]
            self.assertTrue(hook.propose("codex", "child-1", key, "梳理向量召回与匹配方案"))
            # 模拟 Codex Desktop 首轮中途自动生成标题（不含父后缀）
            threads["child-1"]["name"] = "梳理向量召回与关键词匹配方案"
            hook.handle("codex", {
                "hook_event_name": "Stop",
                "session_id": "child-1",
                "turn_id": "turn-1",
                "last_assistant_message": "已梳理完成",
            })
        self.assertEqual(writes, ["梳理向量召回与匹配方案 ← 设计图片检索初筛方案"])

    def test_codex_internal_app_generated_request_is_skipped(self):
        called = False

        @contextmanager
        def fail_server(_config):
            nonlocal called
            called = True
            yield lambda *a, **k: {}

        with patch.object(codex_host, "server", fail_server):
            hook.handle("codex", {"hook_event_name": "SessionStart", "session_id": "ephemeral-1", "source": "fork"})
            out = hook.handle("codex", {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "ephemeral-1",
                "turn_id": "turn-1",
                "prompt": "This is an app-generated request for summarizing the thread.",
            })
        self.assertEqual(out, {})
        self.assertFalse(called)
        with hook.session("codex", "ephemeral-1") as state:
            self.assertEqual(state, {"done": True})

    def test_claude_stop_overrides_mid_turn_custom_title_when_baseline_empty(self):
        renames = []
        fake_sdk = SimpleNamespace(
            get_session_info=lambda sid: SimpleNamespace(custom_title="Web 独立版修复 MR"),
            rename_session=lambda sid, title: renames.append((sid, title)),
        )
        with patch.dict(sys.modules, {"claude_agent_sdk": fake_sdk}):
            hook.handle("claude", {"hook_event_name": "SessionStart", "session_id": "cl-1", "source": "startup"})
            out = hook.handle("claude", {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "cl-1",
                "session_title": "",
                "prompt": "请先阅读企微聊天记录：/tmp/wecom-message-501/wecom_demo_100000.md 看一下什么问题",
            })
            self.assertIn("hookSpecificOutput", out)
            with hook.session("claude", "cl-1") as state:
                key = state["pending"]["key"]
            self.assertTrue(hook.propose("claude", "cl-1", key, "排查Web播放中断"))
            hook.handle("claude", {
                "hook_event_name": "Stop",
                "session_id": "cl-1",
                "last_assistant_message": "问题已定位",
            })
        self.assertEqual(renames, [("cl-1", "排查Web播放中断")])

    def test_claude_stop_protects_manual_rename_when_baseline_non_empty(self):
        renames = []
        fake_sdk = SimpleNamespace(
            get_session_info=lambda sid: SimpleNamespace(custom_title="手工改名"),
            rename_session=lambda sid, title: renames.append((sid, title)),
        )
        with patch.dict(sys.modules, {"claude_agent_sdk": fake_sdk}):
            with hook.session("claude", "cl-2") as state:
                state["managed"] = hook.digest("旧标题")
            out = hook.handle("claude", {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "cl-2",
                "session_title": "旧标题",
                "prompt": "换个话题，排查音频卡顿",
            })
            self.assertIn("hookSpecificOutput", out)
            with hook.session("claude", "cl-2") as state:
                key = state["pending"]["key"]
            self.assertTrue(hook.propose("claude", "cl-2", key, "排查音频卡顿"))
            hook.handle("claude", {
                "hook_event_name": "Stop",
                "session_id": "cl-2",
                "last_assistant_message": "已定位",
            })
        self.assertEqual(renames, [])


class TitleValidation(unittest.TestCase):
    def test_submit_accepts_common_punctuation_and_rejects_paths_or_arrows(self):
        for good in ("排查音频、字幕错位", "iOS/Android 播放适配", "C++编译耗时优化", "排查崩溃（iOS）", "AGY：标题修复"):
            state = {"pending": {"key": "k", "parent": ""}}
            self.assertTrue(session_titles.submit(state, "k", good), good)
        for bad in ("/tmp/wecom_1.md", "排查 ← 父标题", "token=abc123", "候选标题"):
            state = {"pending": {"key": "k", "parent": ""}}
            self.assertFalse(session_titles.submit(state, "k", bad), bad)

    def test_auto_english_title_matching(self):
        for yes in (
            "Audio 64-bit Export Review",
            "Audio Buffer Wrapper Crash Issue",
            "iOS Audio Playback Fix",
            "Fix: gRPC 504 Timeout",
        ):
            self.assertTrue(agy.auto_english_title(yes), yes)
        for no in (
            "导出模块改造效果评估",
            "workflow 20261221 · impl [AGY]",
            "my custom note",
            "Benchmark",
        ):
            self.assertFalse(agy.auto_english_title(no), no)


if __name__ == "__main__":
    unittest.main()
