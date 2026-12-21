#!/usr/bin/env python3
"""agent-title-hook 命令行与钩子入口。"""
from __future__ import annotations

import argparse
import json
import sys

import hook
import install
from titles import context, label, local_topic


def run(host):
    result = {}
    stop = False
    try:
        event = json.load(sys.stdin.buffer)
        stop = host == "agy" and event.get("hookEventName") == "Stop"
        result = hook.handle(host, event)
    except Exception as error:
        # 宿主必须能继续处理用户请求。异常消息中可能含有会话或路径。
        print(f"[agent-title-hook] {host} {type(error).__name__}", file=sys.stderr)
    sys.stdout.write(json.dumps({"decision": "allow"} if stop else result) + "\n")


def main():
    parser = argparse.ArgumentParser(description="为企微引用、分叉会话与空泛标题提炼主题")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "uninstall"):
        cmd = sub.add_parser(name)
        cmd.add_argument("hosts", choices=hook.EVENTS, nargs="+")
        cmd.add_argument("--dry-run", action="store_true")
        if name == "install":
            cmd.add_argument("--replace-legacy", action="store_true")
    preview = sub.add_parser("preview", help="本地预览，不调用模型或修改宿主")
    preview.add_argument("prompt", nargs="?")
    preview.add_argument("--parent")
    preview.add_argument("--reply", default="")
    propose = sub.add_parser("propose", help="由当前会话提交本轮候选标题")
    propose.add_argument("host", choices=hook.EVENTS)
    propose.add_argument("sid")
    propose.add_argument("key")
    propose.add_argument("topic")
    runner = sub.add_parser("run")
    runner.add_argument("host", choices=hook.EVENTS)
    runner.add_argument("--agent-title-hook", action="store_true")
    args = parser.parse_args()
    if args.action == "run":
        run(args.host)
    elif args.action == "propose":
        accepted = hook.propose(args.host, args.sid, args.key, args.topic)
        print("已收到候选标题" if accepted else "已跳过，无需重试")
    elif args.action == "preview":
        raw = args.prompt or sys.stdin.buffer.read().decode("utf-8-sig")
        data = context(raw, args.reply, hook.settings().get("relay_dirs"))
        topic = local_topic(data)
        print(label(topic, args.parent is not None, args.parent or "") if topic else "保留原标题")
    else:
        install.configure(args.hosts, remove=args.action == "uninstall",
                          replace=getattr(args, "replace_legacy", False), dry_run=args.dry_run)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, OSError, TypeError, AttributeError) as error:
        sys.exit(f"配置操作失败，{error}")
