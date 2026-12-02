---
name: history-session-search
description: 按标题、提问或回答检索本机 DSH 会话，返回相关原文、时间和可点击的会话链接。
disable-model-invocation: true
user-invocable: true
---

# 检索 DSH 历史会话

用户主动调用 `/history-session-search` 时，使用本技能目录内的 `search_dsh_history.py`。用 Python 3 运行。脚本从 `DSH_HOME` 读取本机的 DSH 历史，默认目录是 `~/.dsh`。读取压缩日志需要系统提供 `zstd` 或 `unzstd`。

如果技能安装在用户技能目录，可用下面的命令。安装在项目或自定义技能目录时，使用本技能文件旁边的脚本路径。

```sh
search_script="${DSH_HOME:-$HOME/.dsh}/skills/history-session-search/search_dsh_history.py"
python3 "$search_script" --titles '关键词'
python3 "$search_script" --quick '关键词一' '关键词二'
```

先用 `--titles` 或 `--quick` 定位。查逐字原文时，用 `--role U` 查用户消息、`--role A` 查回答、`--role C` 查压缩摘要。首次全文检索先运行一次 `--update` 创建本地索引。使用 `--group` 可匹配分散在同一会话不同消息中的关键词，`--path` 可显示证据文件路径。用 `--cluster <会话 ID>` 查找所属主会话及其侧边栏，用 `--dump <完整会话 ID> --role U` 核对引文。

在答复中列出命中的会话标题和完整 ID，并原样保留搜索输出的 Markdown 链接。普通记录使用 **打开会话**。侧边栏记录同时保留 **打开侧边栏会话** 和 **打开所属主会话**。从日志引用的文字注明时间和来源。链接指向 `DSH_WEB_URL` 对应的 Web 实例，需要该实例启用 Sidebar Agent v0.5.0 或更高版本。
