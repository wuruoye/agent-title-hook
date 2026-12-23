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
import session_titles
from titles import ARROW, WECOM, base_name, context, generic, label, local_topic

HOME = Path(os.getenv("AGENT_TITLE_HOME") or Path.home() / ".agent-title-hook")
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
EVENTS = {"agy": ("PreInvocation", "Stop"), "claude": ("SessionStart", "UserPromptSubmit", "Stop"),
          "codex": ("SessionStart", "UserPromptSubmit", "Stop")}


def settings():
    path = HOME / "config.json"
    return json.loads(path.read_bytes()) if path.exists() else {}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def session(host, sid):
    # 跨进程按会话串行。只暂存本轮候选标题，不保存请求或回复原文。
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
            with os.fdopen(os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as f:
                json.dump(state, f)
            temp.replace(target)


def inherited(current, parent):
    if parent:
        return current == parent or base_name(current) == parent
    return current != base_name(current)


def propose(host, sid, key, text):
    if not ID.fullmatch(sid):
        return False
    with session(host, sid) as state:
        return session_titles.submit(state, key, text)


def protect(state):
    state.clear()
    state["done"] = True


def remember(state, title):
    state.pop("pending", None)
    state.pop("deferred", None)
    state["managed"] = digest(title)
    state["attempts"] = 0


def decide(host, sid, event, state, current, prompt, fork, parent, config):
    """在模型读取请求前决定是否委托。显式指定的其他提供商仍按原方式工作。"""
    if not prompt or prompt.lstrip().startswith(("/fork", "/branch", "/rename", "/clear")):
        return {}
    switch = "managed" in state and not state.get("greeting")
    expected = state.get("managed") or state.get("baseline")
    if expected and expected != digest(current):
        protect(state)
        return {}
    if switch and fork and not parent:
        parent = current.partition(ARROW)[2]
    if fork and not parent and current != base_name(current):
        parent = base_name(current)
    inherited_name = fork and inherited(current, parent)
    auto_english = (host == "agy" and not state and agy.auto_english_title(current)
                    and bool(agy.HAN.search(prompt) or WECOM.search(prompt)))
    placeholder = (generic(current) or auto_english
                   or current.startswith(("@[企微·", "<untrusted_wecom_message", "# 企业微信会话上下文")))
    if not switch and not state.get("greeting") and not inherited_name and (not placeholder or (host == "claude" and current)):
        protect(state)
        return {}
    data = context(prompt, directories=config.get("relay_dirs"))
    provider = config.get("provider", "session")
    if switch:
        if not session_titles.SWITCH.match(data["request"]):
            return {}
        data["request"] = session_titles.SWITCH.sub("", data["request"])
    elif host == "agy" and provider in ("session", "local") and agy.HAN.search(data["request"]):
        # 普通中文首问也命名。兜底时优先用用户的中文要求，跳过前面的英文日志。
        if not fork and not WECOM.search(prompt) and agy.GREETING.fullmatch(data["request"]):
            data["request"] = agy.GREETING_TITLE
        else:
            data["request"] = "\n".join(line for line in data["request"].splitlines() if agy.HAN.search(line))
    elif not (fork or current or WECOM.search(prompt) or generic(data["request"])):
        protect(state)
        return {}
    state.setdefault("baseline", digest(current))
    state["attempts"] = state.get("attempts", 0) + 1
    if provider == "session":
        output = session_titles.begin(host, sid, state, data, fork, parent, digest(current),
                                      event.get("turn_id"), switch)
        if (host == "agy" and not state["pending"]["fallback"] and not generic(data["request"])
                and re.fullmatch(r"[\u3400-\u9fff]{2}", data["request"])):
            state["pending"]["fallback"] = data["request"]
        return output
    try:
        topic = models.generate(data, config)
    except Exception as error:
        print("[agent-title-hook] model:", type(error).__name__, file=sys.stderr)
        topic = local_topic(data)
    return label(topic, fork, parent) if topic else {}


def finalize(state, current, reply):
    request = state.pop("pending")
    result = session_titles.finish(request, reply or "")
    if not result:
        return ""
    # 三端宿主都会在首轮异步自动起名且不区分来源；首轮开始时标题为空则允许 Stop 覆盖，后续改名仍受保护。
    if digest(current) != request["before"] and request["before"] != digest(""):
        protect(state)
        return ""
    return result


def claude_output(name, title):
    return {"hookSpecificOutput": {"hookEventName": name, "sessionTitle": title}}


def claude_stop(event, state):
    """Stop 不接受 sessionTitle。优先由官方 SDK 立即改名，否则留给下一次原生事件。"""
    request = state.pop("pending")
    title = session_titles.finish(request, event.get("last_assistant_message") or "")
    if not title:
        return {}
    try:
        from claude_agent_sdk import get_session_info, rename_session
        info = get_session_info(event["session_id"])
        if info is None:
            raise FileNotFoundError()
        if digest(info.custom_title or "") != request["before"] and request["before"] != digest(""):
            protect(state)
            return {}
        rename_session(event["session_id"], title)
        remember(state, title)
    except (ImportError, OSError, ValueError, AttributeError):
        state["deferred"] = {"before": request["before"], "title": title}
    return {}


def deliver_claude(event, state):
    saved = state["deferred"]
    if digest(event.get("session_title") or "") != saved["before"] and saved["before"] != digest(""):
        protect(state)
        return {}
    if event.get("hook_event_name") == "SessionStart" and event.get("source") not in ("resume", "startup", "fork"):
        return {}
    remember(state, saved["title"])
    return claude_output(event["hook_event_name"], saved["title"])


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
    result = decide("claude", event["session_id"], event, state, current, event.get("prompt"), fork, parent, config)
    if isinstance(result, dict):
        return result
    remember(state, result)
    return claude_output("UserPromptSubmit", result)


def codex_event(event, state, config, meta, final):
    sid = event["session_id"]
    if not final and codex.internal_prompt(event.get("prompt")):
        protect(state)
        return {}
    with codex.server(config) as rpc:
        try:
            info = codex.read(rpc, sid)
        except RuntimeError:
            # 首次提交时线程可能还未持久化。只有 Stop 能最终决定是否写入。
            if final or state.get("source") not in ("startup", "fork") or config.get("provider", "session") != "session":
                raise
            info = {}
        if codex.child(info):
            return {}
        current = info.get("name") or ""
        origin = info.get("forkedFromId") or meta.get("forked_from_id")
        parent = state["pending"]["parent"] if final else ""
        if not parent and origin and origin != sid:
            with suppress(RuntimeError):
                parent = codex.read(rpc, origin).get("name") or ""
        fork = state.get("source") == "fork" or bool(origin)
        empty_baseline = False
        if final:
            empty_baseline = state["pending"]["before"] == digest("")
            if origin:
                state["pending"] = {**state["pending"], "fork": True, "parent": parent}
            result = finalize(state, current, event.get("last_assistant_message"))
        else:
            result = decide("codex", sid, event, state, current, event.get("prompt"), fork, parent, config)
        if not result or isinstance(result, dict):
            return result or {}
        latest = codex.read(rpc, sid)
        if codex.child(latest) or ((latest.get("name") or "") != current and not empty_baseline):
            protect(state)
            return {}
        rpc("thread/name/set", threadId=sid, name=result)
        remember(state, result)
        return {}


def agy_event(event, state, config, final):
    sid = event["conversationId"]
    child, origin, step = agy.origin(sid)
    if child:
        protect(state)
        return {}
    # 外部模型沿用原来的摘要判断，避免扩大请求发送范围。
    use_summary = config.get("provider", "session") not in ("session", "local")
    current, protected = agy.read(sid, use_summary=use_summary)
    if protected:
        protect(state)
        return {}
    empty_baseline = False
    if final:
        pending = state["pending"]
        empty_baseline = pending["before"] == digest("")
        reply = ""
        source = "candidate" if pending.get("candidate") else "fallback"
        if not (pending.get("candidate") or pending["fallback"]):
            _, reply, _ = agy.turn(event, origin, step)
        result = finalize(state, current, reply)
    else:
        source = "direct"
        prompt, _, count = agy.turn(event, origin, step)
        if not state.get("managed") and count > (2 if "baseline" in state else 1):
            protect(state)
            return {}
        parent = ""
        if origin:
            with suppress(RuntimeError):
                parent, _ = agy.read(origin, use_summary=True)
        result = decide("agy", sid, event, state, current, prompt, bool(origin), parent, config)
    if not result or isinstance(result, dict):
        return result or {}
    latest, latest_protected = agy.read(sid, use_summary=use_summary)
    if latest_protected or (latest != current and not empty_baseline):
        protect(state)
        return {}
    agy.write(sid, result)
    if agy.read(sid)[0] != result:
        protect(state)
        state["outcome"] = "write_unconfirmed"
        return {}
    remember(state, result)
    state["outcome"] = source
    # 问候是临时标题。下一次具体提问可重新命名，手动修改仍由摘要校验保护。
    if result == agy.GREETING_TITLE:
        state["greeting"] = True
    else:
        state.pop("greeting", None)
    return {}


def start(event, state):
    source = event.get("source")
    if source == "compact":
        return
    if source not in ("fork", "startup", "clear") and "managed" not in state:
        protect(state)
        return
    state.setdefault("source", source)
    if event.get("session_title") and "managed" not in state:
        state.setdefault("baseline", digest(event["session_title"]))


def new_request(event, state):
    turn = event.get("turn_id")
    if turn and turn == state.get("turn"):
        return False
    state.pop("pending", None)
    if "managed" in state and not state.get("greeting"):
        raw = event.get("prompt") or event.get("lastUserInput") or ""
        if not session_titles.SWITCH.match(raw.split("<USER_REQUEST>")[-1]):
            return False
    elif state.get("attempts", 0) >= 2:
        protect(state)
        return False
    if turn:
        state["turn"] = turn
    return True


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
        if host == "claude" and "deferred" in state and name != "Stop":
            return deliver_claude(event, state)
        if name == "SessionStart":
            start(event, state)
            return {}
        final = name == "Stop"
        if final:
            pending = state.get("pending")
            if not pending or (host == "codex" and pending["turn"] != event.get("turn_id")):
                return {}
            if host == "claude":
                return claude_stop(event, state)
        elif not new_request(event, state):
            return {}
        config = settings()
        if host == "claude":
            return claude_event(event, state, config)
        if host == "agy":
            return agy_event(event, state, config, final)
        return codex_event(event, state, config, meta, final)
