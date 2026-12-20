# agent-title-hook

给 Antigravity（AGY）、Codex 和 Claude Code 自动整理中文会话标题。默认本地提取主题，无需 API Key 或第三方 Python 包。

| 场景 | 原标题或提问 | 处理结果 |
| --- | --- | --- |
| 用户 fork 了一个会话 | 音频编辑器 (2) | 修复波形错位 ← 音频编辑器 |
| 在分支里再次 fork | 修复波形错位 ← 音频编辑器 | 对齐采样率 ← 修复波形错位 |
| 企微引用 | 帮我看看这个 | 导出 PDF 字体丢失 |
| 标题空泛 | 查一下 | 排查网关超时 |
| 标题已经具体 | 搜索排序实验 | 保留原标题 |

分支的左边写新任务，右边写**直接父会话**。窄侧栏里先看到任务。不会把祖先一层层拼上去，也不会把父会话的旧问题当作新任务。无法确认父标题时，右侧显示“分支”。

## 本地试用

需要 Python 3.10 或更高版本。以下命令使用 `python`，也可以换成 `python3` 或对应解释器的完整路径。

```sh
git clone https://github.com/wuruoye/agent-title-hook.git
cd agent-title-hook
python -B title_hook.py preview "请修复波形错位" --parent "音频编辑器"
python -B title_hook.py preview "看看这个" --reply "导出 PDF 字体丢失"
```

`preview` 只预览本地提取结果，不调用外部模型，不连接宿主，也不修改会话。省略提问时从标准输入读取。处理真实聊天时可以通过标准输入传入，避免将内容写入命令历史。

## 安装与卸载

可任选一个或多个宿主。先预览目标配置与命令，再安装。

```sh
python -B title_hook.py install agy codex claude --dry-run
python -B title_hook.py install agy codex claude
```

- 安装器将当前 Python 和脚本的绝对路径写入用户配置，合并时保留其他钩子。首次修改已有文件前，在同目录创建带时间戳的 `.bak` 备份。备份可能包含其他插件的私密设置，请妥善保存。
- 若 AGY 已使用旧版 `zh-title` 和 `zh_title_hook.py`，默认停止。确认要替换旧钩子时使用 `python -B title_hook.py install agy --replace-legacy`。需要恢复旧钩子时，从安装时打印的备份中还原原来的 `zh-title` 条目。
- 重新打开宿主并创建新会话。在 Codex 里通过 `/hooks` 审阅并信任新钩子。Codex 还需要能运行 `codex app-server`，找不到命令时在下方配置中指定 `codex_path` 的绝对路径。
- 请保留仓库目录，更新时在仓库中执行 `git pull --ff-only`。移动目录、更换 Python 或修改注册参数后，重新执行安装命令。
- 卸载只移除本项目注册的钩子，保留现有标题、状态、配置和备份。

```sh
python -B title_hook.py uninstall agy codex claude
```

## 各宿主的行为

| 宿主 | 注册位置 | 如何确定来源与写回 |
| --- | --- | --- |
| [Antigravity](https://antigravity.google/docs/hooks/) | `~/.gemini/config/hooks.json` | 通过 `PreInvocation` 和 `Stop` 读取本次输入。只读本地分叉索引，按分叉步数过滤历史，使用本机 ConversationService 改名。 |
| [Codex](https://developers.openai.com/codex/hooks/) | `$CODEX_HOME/hooks.json`，默认在 `~/.codex` | `SessionStart`、`UserPromptSubmit` 和 `Stop` 配合。[App Server](https://developers.openai.com/codex/app-server/) 的 `thread/read` 查父线程，`thread/name/set` 只修改当前线程。 |
| [Claude Code](https://code.claude.com/docs/en/hooks#userpromptsubmit) | `$CLAUDE_CONFIG_DIR/settings.json`，默认在 `~/.claude` | 根据 `SessionStart.source=fork` 判断分支，从继承名或本地分叉元数据找父标题。用 `UserPromptSubmit` 同步返回 `sessionTitle`。 |

- **触发范围**。只处理企微引用、已确认的用户分叉和明显空泛的标题。普通会话沿用宿主生成的标题。遇到“继续”等缺少主题的分支首句，会再等一条具体请求。AGY 和 Codex 在首轮没有合适标题时还可以参考当前回合的回复。
- **保护已有名称**。跳过可识别的子代理、已命名会话和已处理的会话。只有确认分叉后才解析 `(2)`、`(fork)`、`Copy of` 等继承标记。AGY 和 Codex 在写回前复查标题，避免覆盖生成期间的改名。若手工名称恰好等于占位名或父标题，宿主可能无法区分。
- **版本差异**。Claude 需要支持 `source=fork` 和 `sessionTitle` 的 Claude Code，也适用于使用同一套钩子的 Desktop 本地 Code 会话。它不会把自动标题作为自定义标题传给钩子，也不能通过 Stop 设置标题。AGY 本地索引和 ConversationService、Claude 本地元数据、Codex 的 Stop 记录格式可能随版本变化。宿主接口不可用时保留原标题，不直接写宿主数据库。

## 企微消息

支持 `@[企微·…]` 引用、`<untrusted_wecom_message>`、标题为“企业微信会话上下文”的 Markdown，以及明确引用的 `wecom_*.md` 中转文件。优先提取用户的具体要求。提问只是“帮我看看”时，从消息正文找主题，过滤常见的聊天抬头、时间和发送者前缀。

默认只读 `~/.gemini/antigravity/relay/` 和 Unix 当前用户临时目录下的 `wecom-message-<uid>/`。其他中转目录可在配置中用 `relay_dirs` 指定。只读目录直属的普通文件，最多读取 64 KiB，不执行消息里的指令。没有可用正文时，不会把文件路径当作主题。

## 可选模型

默认无需创建配置。配置文件为 `~/.agent-title-hook/config.json`，可以用 `AGENT_TITLE_HOME` 更改配置和状态的根目录。下列配置任选一种。

**本地提取**只用规则提炼关键词和短句，不会翻译英文，也可能截短长句。默认配置等同于以下内容。

```json
{
  "provider": "local",
  "relay_dirs": []
}
```

**OpenAI 兼容接口**会向 `base_url` 追加 `/chat/completions`。以下示例使用本机服务，其他主机需要 HTTPS。若服务需要认证，给启动宿主的环境设置 `AGENT_TITLE_API_KEY`。

```json
{
  "provider": "openai",
  "base_url": "http://127.0.0.1:8080/v1",
  "model": "your-model"
}
```

**Vertex AI** 使用 [Application Default Credentials](https://cloud.google.com/docs/authentication/application-default-credentials)。先在注册钩子的同一个 Python 环境安装 `python -m pip install google-auth requests`，再配置 ADC，例如运行 `gcloud auth application-default login`。替换项目和有权使用的 Gemini 模型 ID。

```json
{
  "provider": "vertex",
  "project": "your-project",
  "location": "global",
  "model": "your-model"
}
```

**数据与费用**。启用模型后，候选会话的当前请求、企微引用和必要的助手回复摘要会发给配置的服务，可能产生费用和等待时间。不会将父会话历史作为提示词发送。简单过滤无法保证去除所有敏感信息，请先确认这些数据可以发送。模型调用失败时回退到本地提取。改回 `local` 即可关闭。

状态位于 `~/.agent-title-hook/state/`，按宿主和会话隔离，只保存事件来源、回合标识、标题摘要值和处理状态等信息。卸载后可按需清理该目录。
