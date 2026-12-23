"""Antigravity 本地适配。只读会话索引，改名通过 ConversationService。"""
from __future__ import annotations

from contextlib import closing, suppress
import http.client
import io
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

HOME = Path.home() / ".gemini/antigravity"
HAN = re.compile(r"[\u3400-\u9fff]")
GREETING = re.compile(r"(?:哈[喽啰罗囉]|嗨|嘿|你们好|你好|您好|早安|早上好|中午好|下午好|晚上好|在吗)[呀啊啦嘛吗~～]*")
GREETING_TITLE = "日常问候"
USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
INJECTED_BANNER = re.compile(
    r"^(?:🔔 后台任务回调|🧭 助手验收引导|📨 助手派发消息|📨 跨会话投递|📣 跨会话通知|⏰ 定时任务汇总|💬 跨会话消息)"
)
# AGY 没有返回标题来源。识别常见的纯 ASCII 英文自动标题（含 64-bit、iOS、v2 等词形）。
_ENGLISH_STOPWORDS = frozenset({
    "a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "via", "vs", "with",
})
_ENGLISH_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+#&'-]*")


def auto_english_title(title: str) -> bool:
    words = title.strip().split()
    if not 2 <= len(words) <= 12 or not title.isascii() or not any(ch.isalpha() for ch in title):
        return False
    if not all(_ENGLISH_TOKEN.fullmatch(word) for word in words):
        return False
    styled = content = 0
    for word in words:
        if word.lower() in _ENGLISH_STOPWORDS:
            continue
        content += 1
        if word[0].isupper() or word[0].isdigit() or any(ch.isupper() for ch in word[1:]):
            styled += 1
    return content >= 2 and styled * 2 >= content


def varint(stream):
    value = 0
    for shift in range(0, 70, 7):
        byte = stream.read(1)[0]
        value |= (byte & 127) << shift
        if byte < 128:
            return value
    raise ValueError("varint")


def field_map(blob, keep):
    """读取本地索引里与用户分叉有关的少数字段。"""
    stream, fields = io.BytesIO(blob), {}
    with suppress(IndexError, ValueError, OverflowError):
        while stream.tell() < len(blob):
            key = varint(stream)
            field, wire = key >> 3, key & 7
            if wire == 0:
                value = varint(stream)
            elif wire == 2:
                size = varint(stream)
                if size > len(blob) - stream.tell():
                    break
                value = stream.read(size)
            elif wire in (1, 5):
                stream.seek(8 if wire == 1 else 4, 1)
                continue
            else:
                break
            if field in keep:
                fields[field] = value
    return fields


def rows(path, query, args=()):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        return db.execute(query, args).fetchall()


def origin(sid):
    summary = rows(HOME / "conversation_summaries.db",
                   "SELECT parent_conversation_id, nesting_depth, raw_summary "
                   "FROM conversation_summaries WHERE conversation_id=?", (sid,))
    parent = ""
    if summary:
        agent_parent, depth, blob = summary[0]
        if agent_parent or depth:
            return True, "", None
        parent = field_map(blob or b"", {24}).get(24, b"").decode()
        if parent == sid:
            parent = ""
    with suppress(sqlite3.OperationalError):
        for (blob,) in rows(HOME / "conversations" / f"{sid}.db",
                            "SELECT data FROM parent_references ORDER BY idx DESC"):
            ref = field_map(blob, {2, 3, 6})
            candidate = ref.get(6, b"").decode()
            if not candidate or candidate == sid:
                continue
            if (parent and candidate == parent) or (not parent and ref.get(3) == 4):
                return False, candidate, ref.get(2)
    return False, parent, None


def endpoints():
    address = os.getenv("ANTIGRAVITY_LS_ADDRESS", "")
    token = os.getenv("ANTIGRAVITY_CSRF_TOKEN")
    url = urlsplit(address if "://" in address else "http://" + address)
    if url.hostname in ("127.0.0.1", "localhost") and url.port and token and url.scheme == "http":
        yield url.port, token
    hubs = sorted((HOME / "daemon").glob("hub_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for hub in hubs[:4]:
        with suppress(OSError, ValueError, KeyError):
            data = json.loads(hub.read_bytes())
            if data["csrfToken"]:
                yield int(data["httpPort"]), data["csrfToken"]


def rpc(method, **body):
    for port, token in endpoints():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
        try:
            conn.request("POST", "/product.v1.ConversationService/" + method, json.dumps(body),
                         {"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                          "x-antigravity-csrf-token": token, "x-codeium-csrf-token": token})
            response = conn.getresponse()
            if response.status == 200:
                result = json.loads(response.read() or b"{}")
                if "error" not in result:
                    return result.get("conversation", result)
        except (OSError, http.client.HTTPException, ValueError):
            continue
        finally:
            conn.close()
    raise RuntimeError("AGY conversation service unavailable")


def read(sid, *, use_summary=False):
    conv = rpc("GetConversation", conversationId=sid)
    annotations = conv.get("annotations") or {}
    meta = conv.get("metadata") or {}
    # 新会话的 summary 常是首问预览，不能据此判断用户已命名。
    title = annotations.get("title") or ""
    if use_summary and not title:
        title = (conv.get("state") or {}).get("summary") or ""
    protected = bool(meta.get("parentConversationId") or meta.get("tags") or annotations.get("pinned"))
    return title, protected


def write(sid, title):
    rpc("UpdateConversation", conversationId=sid, annotations={"title": title})


def _is_injected_banner(text):
    match = USER_REQ.search(text or "")
    inner = (match.group(1) if match else (text or "")).lstrip()
    return bool(INJECTED_BANNER.match(inner))


def turn(event, parent, step):
    """不确定历史边界时只能使用本次钩子明确给出的新请求。"""
    prompt = event.get("lastUserInput") or ""
    if parent and step is None:
        return prompt, "", 0
    logs = HOME / "brain" / event["conversationId"] / ".system_generated/logs"
    path = Path(event.get("transcriptPath") or logs / "transcript.jsonl")
    full = path.with_name("transcript_full.jsonl")
    count, latest, reply, quote = 0, "", "", ""
    seen_reply, last_ts = False, ""
    with suppress(FileNotFoundError), (full if full.is_file() else path).open(encoding="utf-8") as f:
        for line in f:
            with suppress(ValueError):
                item = json.loads(line)
                if parent and item.get("step_index", -1) <= step:
                    continue
                kind, body = item.get("type"), item.get("content") or ""
                if kind == "USER_INPUT":
                    if _is_injected_banner(body):
                        continue
                    ts = item.get("timestamp") or item.get("created_at") or ""
                    if count and not seen_reply and ts and ts == last_ts:
                        latest = f"{latest}\n{body}" if latest else body
                    else:
                        count += 1
                        latest, reply, quote = body, "", ""
                        seen_reply, last_ts = False, ts
                elif kind == "PLANNER_RESPONSE" and count:
                    seen_reply = True
                    reply = body
                elif kind == "GENERIC" and count and "企业微信会话上下文" in body:
                    quote = body
            if count > 2:
                break
    if not prompt or (latest and (prompt.strip() in latest or _is_injected_banner(prompt))):
        prompt = latest or prompt
    if quote and ("wecom_" in prompt or "企微·" in prompt):
        prompt += "\n" + quote
    return prompt, reply, count
