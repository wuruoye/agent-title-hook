# agent-title-hook

跨宿主中文会话标题钩子。运行环境为 Python 3.10+。

- 命令行入口在 `title_hook.py`。配置合并在 `install.py`，事件处理与状态在 `hook.py`。
- `session_titles.py` 管理当前模型的命名指引和一次性候选提交。默认在 Stop 核对后写回。`titles.py` 提供本地兜底，`models.py` 对接可选模型。父会话标题只用于本地拼接。
- `agy.py` 与 `codex_host.py` 封装宿主接口。Claude Code 优先使用官方 SDK，没有 SDK 时在下次可用的原生事件中返回标题。
- 使用 `python -B title_hook.py preview "修复波形错位" --parent "音频编辑"` 检查标题，使用 `python -B title_hook.py install codex claude --dry-run` 检查注册命令。
- 写回验证使用独立的测试会话和临时配置，避免修改工作中的会话。覆盖有效提交、未提交、过期与重复提交，确认子代理、手工标题和父会话保持不变。
- 样例使用虚构消息。不要提交本地状态、配置备份、凭据、真实会话或日志。
