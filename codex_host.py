"""只走 Codex App Server 的线程元数据与改名接口。"""
from contextlib import contextmanager, suppress
import json
from pathlib import Path
import shutil
import subprocess
import threading


@contextmanager
def server(settings):
    binary = settings.get("codex_path") or shutil.which("codex")
    if not binary or not Path(binary).is_absolute():
        raise FileNotFoundError("codex")
    proc = subprocess.Popen([binary, "app-server", "--listen", "stdio://"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, cwd=Path.home(),
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = threading.Timer(12, proc.kill)
    deadline.start()
    sequence = 0

    def rpc(method, **params):
        nonlocal sequence
        sequence += 1
        message = {"method": method, "params": params}
        if method != "initialized":
            message["id"] = sequence
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        proc.stdin.flush()
        if method == "initialized":
            return
        for line in proc.stdout:
            result = json.loads(line)
            if result.get("id") == sequence:
                if "error" in result:
                    raise RuntimeError(method)
                return result["result"]
        raise RuntimeError("codex app-server stopped")

    try:
        rpc("initialize", clientInfo={"name": "agent-title-hook", "version": "1.0.0"})
        rpc("initialized")
        yield rpc
    finally:
        deadline.cancel()
        with suppress(OSError):
            proc.stdin.close()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def read(rpc, sid):
    thread = rpc("thread/read", threadId=sid, includeTurns=False)["thread"]
    if thread.get("id") != sid:
        raise ValueError("thread id mismatch")
    return thread


def metadata(event):
    """早期排除子代理，共享 session_id 时不触碰主会话。"""
    path = event.get("transcript_path")
    if not path:
        return {}
    with suppress(FileNotFoundError, ValueError):
        with open(path, encoding="utf-8-sig") as f:
            line = json.loads(f.readline())
        if line.get("type") == "session_meta":
            return line.get("payload") or {}
    return {}


def child(info):
    source = info.get("source")
    return bool(info.get("parentThreadId") or info.get("parent_thread_id") or info.get("agentNickname")
                or info.get("agent_nickname") or (isinstance(source, dict) and "subAgent" in source)
                or source in ("subAgent", "subagent"))


def stop_prompt(event):
    """仅恢复与 Stop.turn_id 一致的消息，不从文件首部猜测分叉起点。"""
    path, turn = event.get("transcript_path"), event.get("turn_id")
    if not path or not turn:
        return ""
    active = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            if '"event_msg"' not in line:
                continue
            item = json.loads(line).get("payload", {})
            if item.get("type") == "task_started":
                active = item.get("turn_id") == turn
            if active and item.get("type") == "user_message":
                return item.get("message") or ""
            msg = item.get("item") or {}
            if msg.get("type") == "UserMessage" and item.get("turn_id") == turn:
                return "\n".join(p.get("text", "") for p in msg.get("content", []))
    return ""
