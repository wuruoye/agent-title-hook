"""三个宿主共用的会话决策与生命周期。"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import agy
import codex_host as codex
import models
from titles import WECOM, base_name, context, generic, label, local_topic

HOME = Path(os.getenv("AGENT_TITLE_HOME") or Path.home() / ".agent-title-hook")
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
EVENTS = {"agy": ("PreInvocation", "Stop"), "claude": ("SessionStart", "UserPromptSubmit"),
          "codex": ("SessionStart", "UserPromptSubmit", "Stop")}


def settings():
    path = HOME / "config.json"
    return json.loads(path.read_bytes()) if path.exists() else {}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def session(host, sid):
    # 分会话加锁。原子替换，状态不保存提示、回复、标题原文。
    directory = HOME / "state" / host
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / (digest(sid) + ".json")
    with target.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(target.read_bytes()) if target.exists() else {}
        before = state.copy()
        yield state
        if state != before:
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(state), encoding="utf-8")
            temp.replace(target)


def inherited(current, parent):
    if parent:
        return current == parent or base_name(current) == parent
    return current != base_name(current)


def choose(state, current, prompt, reply, fork, parent, config, final=False):
    """只给有证据的继承标题、占位标题或未命名的企微/分支会话改名。"""
    if not prompt or prompt.lstrip().startswith(("/fork", "/branch", "/rename", "/clear")):
        return ""
    signature = digest(current)
    if state.get("baseline", signature) != signature and not (fork and inherited(current, parent)):
        state["done"] = True
        return ""
    placeholder = generic(current) or current.startswith(("@[企微·", "<untrusted_wecom_message", "# 企业微信会话上下文"))
    if not placeholder and not (fork and inherited(current, parent)):
        state["done"] = True
        return ""
    data = context(prompt, reply, config.get("relay_dirs"))
    if not (fork or current or WECOM.search(prompt) or generic(data["request"])):
        state["done"] = True
        return ""
    state.setdefault("baseline", signature)
    if not final:
        state["attempts"] = state.get("attempts", 0) + 1
    # 过于泛化的第一问，等回复或下一条具体请求，避免把“继续”写进侧栏。
    if fork and not local_topic({**data, "reply": ""}) and state.get("attempts", 0) < 2:
        return ""
    try:
        topic = models.generate(data, config)
    except Exception as error:
        print("[agent-title-hook] model:", type(error).__name__, file=sys.stderr)
        topic = local_topic(data)
    if not topic:
        return ""
    title = label(topic, fork, parent)
    if title == current:
        state["done"] = True
        return ""
    return title


def claude_parent(event):
    """部分 Claude 版本把 forkedFrom 写在复制的事件中，仅利用它定位父标题。"""
    if not event.get("transcript_path"):
        return ""
    path = Path(event["transcript_path"])
    with suppress(OSError, ValueError):
        with path.open(encoding="utf-8") as f:
            for _ in range(32):
                ref = json.loads(f.readline() or "{}").get("forkedFrom")
                sid = ref.get("sessionId") if isinstance(ref, dict) else ref
                if isinstance(sid, str) and ID.fullmatch(sid) and sid != event["session_id"]:
                    break
            else:
                return ""
        title = generated = ""
        with path.with_name(sid + ".jsonl").open(encoding="utf-8") as f:
            for line in f:
                if "custom-title" not in line and "ai-title" not in line:
                    continue
                row = json.loads(line)
                if row.get("type") == "custom-title":
                    title = row.get("customTitle", "")
                elif row.get("type") == "ai-title":
                    generated = row.get("aiTitle", "")
        return title or generated
    return ""


def claude_event(event, state, config):
    current = event.get("session_title") or ""
    fork = state.get("source") == "fork"
    parent = claude_parent(event) if fork else ""
    if fork and not parent and current != base_name(current):
        parent = base_name(current)
    if current and not (fork and inherited(current, parent)):
        state["done"] = True
        return {}
    title = choose(state, current, event.get("prompt"), "", fork, parent, config)
    if not title:
        return {}
    state["done"] = True
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": title}}


def codex_event(event, state, config, meta, final):
    sid = event["session_id"]
    if final and ("turn" not in state or state["turn"] != event.get("turn_id")):
        return
    prompt = codex.stop_prompt(event) if final else event.get("prompt")
    if not prompt:
        return
    if not final:
        if state.get("turn") == event.get("turn_id") and event.get("turn_id"):
            return
        state["turn"] = event.get("turn_id")
    fork = state.get("source") == "fork" or bool(meta.get("forked_from_id"))
    if not (fork or final or generic(prompt) or WECOM.search(prompt)):
        # 普通请求延迟到 Stop，在宿主生成标题后再判断。
        return
    with codex.server(config) as rpc:
        info = codex.read(rpc, sid)
        if codex.child(info):
            return
        current = info.get("name") or ""
        origin = info.get("forkedFromId") or meta.get("forked_from_id")
        parent = ""
        if origin and origin != sid:
            with suppress(RuntimeError):
                parent = codex.read(rpc, origin).get("name") or ""
        fork = fork or bool(origin)
        if fork and not parent and current != base_name(current):
            parent = base_name(current)
        title = choose(state, current, prompt, event.get("last_assistant_message") or "",
                       fork, parent, config, final)
        if not title:
            return
        latest = codex.read(rpc, sid)
        if (latest.get("name") or "") == current and not codex.child(latest):
            rpc("thread/name/set", threadId=sid, name=title)
        state["done"] = True


def agy_event(event, state, config, final):
    sid = event["conversationId"]
    child, origin, step = agy.origin(sid)
    if child:
        state["done"] = True
        return
    prompt, reply, count = agy.turn(event, origin, step)
    if count > (2 if "baseline" in state else 1):
        state["done"] = True
        return
    current, protected = agy.read(sid)
    if protected:
        state["done"] = True
        return
    if not (current or origin or final or WECOM.search(prompt)):
        # 等待原生标题出现，避免在首轮开始时误判。
        return
    parent = ""
    if origin:
        with suppress(RuntimeError):
            parent, _ = agy.read(origin)
        if not parent and current != base_name(current):
            parent = base_name(current)
    title = choose(state, current, prompt, reply if final else "", bool(origin), parent, config, final)
    if title:
        if agy.read(sid) == (current, False):
            agy.write(sid, title)
        state["done"] = True


def handle(host, event):
    name = event.get("hookEventName") or event.get("hook_event_name")
    sid = event.get("conversationId") if host == "agy" else event.get("session_id")
    if name not in EVENTS[host] or not isinstance(sid, str) or not ID.fullmatch(sid):
        return {}
    if event.get("agent_id") or event.get("rootConversationId") not in (None, "", sid):
        return {}
    if name == "PreInvocation" and event.get("invocationNum", 0) != 0:
        return {}
    meta = codex.metadata(event) if host == "codex" else {}
    if codex.child(meta) or meta.get("id", sid) != sid:
        return {}
    with session(host, sid) as state:
        if state.get("done"):
            return {}
        if name == "SessionStart":
            source = event.get("source")
            if source not in ("fork", "startup", "clear"):
                state["done"] = True
            else:
                state.setdefault("source", source)
                if event.get("session_title"):
                    state.setdefault("baseline", digest(event["session_title"]))
            return {}
        final = name == "Stop"
        if not final and state.get("attempts", 0) >= 2:
            state["done"] = True
            return {}
        config = settings()
        if host == "claude":
            return claude_event(event, state, config)
        if host == "agy":
            agy_event(event, state, config, final)
        else:
            # 首条消息的 rollout 可能还未落盘。保留 turn_id，供 Stop 重试。
            try:
                codex_event(event, state, config, meta, final)
            except (OSError, RuntimeError) as error:
                print("[agent-title-hook] codex:", type(error).__name__, file=sys.stderr)
        return {}
