"""按宿主合并钩子，支持预览和撤销。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time

from hook import EVENTS

ENTRY = Path(__file__).resolve().with_name("title_hook.py")
TAG = "agent-title-hook"


def paths():
    return {
        "agy": Path.home() / ".gemini/config/hooks.json",
        "codex": Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "hooks.json",
        "claude": Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json",
    }


def command(host):
    def quote(path):
        if os.name != "nt":
            return shlex.quote(str(path))
        value = Path(path).as_posix()
        if any(c in value for c in ('"', "%", "$", chr(96), "!", "\r", "\n")):
            raise ValueError("请将项目放在不含 shell 特殊符号的路径")
        return f'"{value}"' if any(c in value for c in " ()&") else value

    return f"{quote(sys.executable)} -E -B {quote(ENTRY)} run {host} --{TAG}"


def edit(doc, host, remove, replace):
    spec = {"type": "command", "command": command(host), "timeout": 18}
    if host == "agy":
        if remove:
            doc.pop(TAG, None)
            return
        legacy = doc.get("zh-title")
        if legacy and "zh_title_hook.py" in json.dumps(legacy):
            if not replace:
                raise ValueError("发现旧版 zh-title。确认替换时加 --replace-legacy，原配置将备份。")
            del doc["zh-title"]
        doc[TAG] = {event: [spec] for event in EVENTS[host]}
        return
    hooks = doc.setdefault("hooks", {})
    for event in EVENTS[host]:
        groups = []
        for group in hooks.get(event, []):
            commands = group.get("hooks", [])
            keep = [item for item in commands if not item.get("command", "").endswith(f" run {host} --{TAG}")]
            if len(keep) == len(commands):
                groups.append(group)
            elif keep:
                groups.append({**group, "hooks": keep})
        if not remove:
            groups.append({"hooks": [spec]})
        if groups:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    if not hooks:
        doc.pop("hooks", None)


def save(path, content, original):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(content)
    try:
        if (path.read_bytes() if path.exists() else None) != original:
            raise ValueError(f"配置已被修改，请重新运行 {path}")
        if original is not None:
            backup = path.with_name(f"{path.name}.{TAG}-{time.time_ns()}.bak")
            with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(original)
            print(f"备份 {backup}")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def configure(hosts, *, remove=False, replace=False, dry_run=False):
    changes = []
    for host in dict.fromkeys(hosts):
        path = paths()[host].resolve()
        raw = path.read_bytes() if path.exists() else None
        doc = json.loads(raw) if raw is not None else {}
        before = json.dumps(doc, sort_keys=True)
        edit(doc, host, remove, replace)
        if before == json.dumps(doc, sort_keys=True):
            print(f"{host} 无需修改")
            continue
        changes.append((path, (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode(), raw))
        print(f"{host} {'移除' if remove else '注册'} {path}")
        if not remove:
            print("  " + command(host))
    if not dry_run:
        for change in changes:
            save(*change)
        if not remove and "codex" in hosts:
            print("请在 Codex 的 /hooks 中审阅并信任新钩子。")
