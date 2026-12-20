"""只处理当前请求和明确引用的企微正文。标题来源标记由本地拼接。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import unicodedata
from urllib.request import url2pathname

ARROW = " ← "
FORK_SUFFIX = re.compile(r"\s*[（(](?:(?:fork|branch)(?: \d+)?|copy|\d+)[)）]$", re.I)
FORK_PREFIX = re.compile(r"^(?:(?:Fork|Copy) of |分支[：:]\s*)", re.I)
GENERIC = re.compile(
    r"(?:新(?:会话|对话|聊天|任务)|未命名(?:会话)?|new (?:chat|thread|session|conversation)|untitled"
    r"|(?:查看|分析|处理)?(?:企业微信|企微|wecom)(?:消息|会话|反馈|引用|聊天|上下文|内容)*"
    r"|(?:这个问题|这条消息|这个反馈)?(?:请|麻烦|你)?(?:帮我|帮忙)?"
    r"(?:看看|看下|看一下|查一下|查下|处理一下|分析一下|分析|排查一下|检查一下|出一个方案|继续)"
    r"(?:这[个条])?(?:问题|反馈|消息|文件|链接|内容|需求|方案)?"
    r"|这(?:个)?(?:是什么(?:意思|原因|情况|问题)?|怎么回事|怎么办|反馈|问题|需求)|引用内容|继续|好的?|收到|嗯)",
    re.I,
)
WECOM = re.compile(r"@\[企微[·:：]|企业微信会话上下文|<untrusted_wecom_message\b|wecom_[^\r\n<>]*?\.md", re.I)
RELAY = re.compile(
    r"""(?:file:///|[A-Za-z]:[\\/]|/|~[\\/])(?:[^<>"'\[\]\r\n]*?[\\/])?wecom_[^\\/<>"'\[\]\r\n]+?\.md\b""",
    re.I,
)
TAG = re.compile(r"</?(?:untrusted_wecom_message|pasted_content|USER_REQUEST|ADDITIONAL_METADATA)\b[^>]*>", re.I)
URL = re.compile(r"(?:https?|file|thread)://[^\s\]）)<>]+", re.I)


def base_name(title: str) -> str:
    return FORK_SUFFIX.sub("", FORK_PREFIX.sub("", title.strip())).strip()


def short(text: str, limit: int = 18) -> str:
    # 等宽侧栏通常容得下约两倍的半角字符。
    width = 0
    for i, ch in enumerate(text):
        width += 2 if unicodedata.east_asian_width(ch) in "WFA" else 1
        if width > 2 * limit:
            return text[:i].rstrip(" ，。、-") + "…"
    return text


def label(topic: str, fork: bool, parent: str) -> str:
    if not fork:
        return topic
    source = " ".join(parent.split(ARROW)[0].split())
    return topic + ARROW + (short(source, 22) if source else "分支")


def generic(text: str) -> bool:
    clean = text.strip(" \t\n。？！.!?~…：:")
    return not clean or bool(GENERIC.fullmatch(clean) or URL.fullmatch(clean)
                             or re.fullmatch(r"(?:.*[\\/])?wecom_[^\\/]+\.md", clean, re.I))


def relay_text(raw: str, directories: list[str]) -> str:
    """只读受信目录下的普通中转文件，不跟随正文里的二次引用。"""
    roots = [Path.home() / ".gemini/antigravity/relay", *(Path(d).expanduser() for d in directories)]
    if hasattr(os, "getuid"):
        roots += [d / f"wecom-message-{os.getuid()}" for d in (Path("/tmp"), Path(tempfile.gettempdir()))]
    for match in RELAY.finditer(raw):
        name = match.group()
        if name.lower().startswith("file:///"):
            name = url2pathname(name[7:])
        if name.startswith(("//", "\\\\")):
            continue
        path = Path(name).expanduser()
        if ".." in path.parts or not path.is_absolute() or not re.fullmatch(r"wecom_[^:]+\.md", path.name, re.I):
            continue
        try:
            if path.parent not in roots or path.is_symlink() or not path.is_file():
                continue
            if path.resolve().parent not in [d.resolve() for d in roots]:
                continue
            with path.open("rb") as f:
                return f.read(65536).decode("utf-8-sig", "replace")
        except OSError:
            continue
    return ""


def clean_line(line: str) -> str:
    line = re.sub(r"^\s*\d+:\s+", "", line)
    line = TAG.sub(" ", line)
    line = re.sub(r"@\[[^\]]*\](?:\([^)]+\))?|\[([^\]]+)\]\([^)]+\)", r"\1", line)
    line = URL.sub("", RELAY.sub("", line))
    line = re.sub(r"(?:[A-Za-z]:\\|[~/])(?:[^\s\\/]+[\\/])+\S+", "", line)
    line = re.sub(r"(?i)\b(?:bearer\s+\S+|(?:token|password|api[_-]?key|secret)\s*[:=]\s*\S+)", "", line)
    line = re.sub(r"\b1\d{10}\b|[\w.+-]+@[\w.-]+\.\w+", "", line)
    line = re.sub(r"[\x00-\x1f\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", line)
    return " ".join(line.split()).strip(" \t>#-*_'\"，。？！.,!?：:「」“”")


def chat_body(raw: str) -> str:
    lines = []
    body = re.split(r"## 按需扩展上下文|</untrusted_wecom_message", raw, maxsplit=1)[0]
    for line in body.splitlines():
        text = clean_line(line)
        if not text or text.startswith(("企业微信会话上下文", "以下为企业微信", "Created At", "Showing lines",
                                        "会话名称", "消息ID", "群聊名称", "发送人", "聊天记录", "消息时间")):
            continue
        text = re.sub(r"^(?:\[?[\d/.-]+ )?\[?\d\d?:\d\d(?::\d\d)?\]?\s*", "", text)
        text = re.sub(r"^\[[^]]{1,25}\]\s*", "", text)
        text = re.sub(r"^[^：:\s]{1,14}[：:]\s*", "", text)
        if text and not generic(text):
            lines.append(text)
    return "\n".join(lines)[-1800:]


def context(raw: str, reply: str = "", directories: list[str] | None = None) -> dict:
    raw, reply = raw[:65536], reply[:4096]
    req = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw, re.S)
    question = req[1] if req else raw
    chat = ""
    if WECOM.search(raw):
        block = re.compile(r"<untrusted_wecom_message\b[^>]*>(.*?)</untrusted_wecom_message>", re.S)
        messages = block.findall(raw)
        if messages:
            chat = chat_body("\n".join(messages))
            question = block.sub("", question).split("企业微信会话上下文")[0]
        elif "企业微信会话上下文" in raw:
            chat = chat_body(raw[raw.index("企业微信会话上下文"):])
            question = question.split("企业微信会话上下文")[0]
        else:
            chat = chat_body(relay_text(raw, directories or []))
    question = question.split("<ADDITIONAL_METADATA>")[0]
    return {"request": "\n".join(filter(None, map(clean_line, question.splitlines())))[:900],
            "wecom": chat, "reply": "\n".join(filter(None, map(clean_line, reply.splitlines())))[:800]}


def local_topic(data: dict) -> str:
    for key in ("request", "wecom", "reply"):
        for line in data[key].splitlines():
            if generic(line) or re.fullmatch(r"(?:你)?看看.*(?:是否|是不是)一致", line):
                continue
            text = re.sub(r"^(?:请问|麻烦|帮忙|你能不能|能不能|可以|你|请|帮我|我想|能否|我已经|已确认|我会|我先)+", "", line)
            text = re.sub(r"^(?:看|查|分析|排查|检查)(?:一下|下|看)(?:这个|这条)?[，, ]*", "", text)
            if re.fullmatch(r"(?:查看|阅读|处理|分析|读|看)(?:一下)?(?:下面的?|这个|以下)?"
                            r"(?:企业微信|企微)?(?:消息|聊天|会话|文件|内容|上下文)*", text):
                continue
            text = re.split(r"[。！？!?；;]|[，,](?:请|麻烦|帮|看看|能否)", text)[0]
            text = text.removesuffix("吗").strip(" ，,：:")
            if len(text) < 3 or generic(text) or re.fullmatch(r"[^\w]+", text):
                continue
            return short(text)
    return ""
