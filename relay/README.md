# 三方接力 relay · 0.1.0 原型

[返回首页](../README.md)

`relay.py` 让 Grok、ChatGPT 和 Claude 轮流处理同一个任务。每一轮，下一位会收到原始任务和之前所有人的发言，写完再交给下一位。你只需要给任务、定好谁先说和跑几轮。

## 和 v0.5.2 有什么不同

v0.5.2 由 Codex 当中枢，通过 MCP 给 Claude 和 Grok 派单。按设计，**系统不会把上一份回答自动转给下一家**。每一步都要 Codex 取回、核对，再手写下一份任务。ChatGPT 只以 Codex 宿主的身份参与。根目录的 `collaborate.py` 只是把同一段话并行发给 Claude 和 Grok 两家 API，一次就结束。

relay 不依附任何一个聊天窗口。它在本机跑一个循环，自动把上一家的输出转给下一家，并把全过程写成记录。代价是：**转发不再经过人工核对**，三家都会看到全部发言。需要逐步把关时加 `--step`。

## 三种接法

| 接法 | 怎么接 | 计费 | 风险 |
| --- | --- | --- | --- |
| 官方命令行（推荐先用） | `grok`、`codex exec`、`claude -p` 的无头模式 | 用你已有的订阅登录，不需要 API 密钥 | 消耗订阅额度。relay 会去掉所有 API 密钥变量，并在发题前核对 Claude 和 Codex 的登录方式，防止悄悄改走 API 计费。 |
| 官方 API | xAI Responses、OpenAI Responses、Anthropic Messages | 三家分别按量计费，没有美元硬上限 | 需要三把 API 密钥，必须加 `--confirm-paid`。条款最清楚，适合无人值守。 |
| 网页版自动化 | 不提供 | — | OpenAI 使用条款禁止"自动或程序化提取数据或输出"。Anthropic 消费者条款 3.7 禁止用脚本访问服务，API 密钥除外。还容易因页面改版失效，有封号风险。 |

两种可用接法可以混用，例如 Grok 走 API、另外两家走命令行。

## 先看一遍离线效果

在仓库根目录运行。用的是模拟回答，不联网、不登录。

```sh
python relay/relay.py --config relay/relay.mock.example.json --task "13、21、8、5 的中位数是多少？"
```

记录写到当前目录的 `relay-runs/`：一份 `.jsonl` 逐轮记录，一份 `.md` 可读的全文。在 Linux 和 macOS 上两份文件只有本人可读。

## 用订阅登录跑真实接力

1. 先在你自己的终端分别登录三个官方客户端（`grok`、`codex login`、`claude`）。不要把验证码或配置贴到聊天里。
2. 复制 `relay.cli.example.json`，按你账号实际可用的模型改 `model`。不填 `model` 就用客户端默认模型。
3. 先预览顺序，不会发送任何内容：

```sh
python relay/relay.py --config relay/relay.cli.example.json --plan --first claude
```

4. 把任务写进 UTF-8 文件再跑：

```sh
python relay/relay.py --config relay/relay.cli.example.json --task-file task.txt --first grok --step
```

`--step` 会在每一轮发送前问你。熟悉后可以去掉。

## 用 API 跑

```sh
export RELAY_XAI_KEY=...       # 只在本人终端设置，不要写进文件或聊天
export RELAY_OPENAI_KEY=...
export RELAY_ANTHROPIC_KEY=...
python relay/relay.py --config relay/relay.api.example.json --task-file task.txt --confirm-paid
```

也可以用 `--ask-keys` 在终端隐藏输入。relay 只读 `RELAY_*_KEY` 这三个专用变量，不读 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`XAI_API_KEY`，避免和其他工具串用。

## 配置项

| 字段 | 说明 |
| --- | --- |
| `participants` | 2–6 位。每位有 `name`、`backend`、`model`、`role`（分工说明），可选 `max_tokens`（API 输出上限，默认 4096）、`effort`、`cli`（客户端可执行文件的绝对路径）。 |
| `backend` | `grok-cli`、`codex-cli`、`claude-cli`、`xai`、`openai`、`anthropic`、`mock`。 |
| `order` | 发言顺序。省略时按 `participants` 的顺序。`--first` 从指定的人开始轮转。 |
| `rounds` | 跑几轮，1–20。每轮所有人各说一次。`--rounds` 可临时覆盖。 |
| `context` | `full` 把全部发言转给下一位，`last` 只转上一位的发言。 |
| `max_context_chars` | 转给下一位的字数上限。超出时先丢最早的发言，并注明省略了几条。 |
| `stop_marker` | 默认 `[[DONE]]`。某一位认为已经完成时在最后一行单独写它，接力提前结束。 |
| `timeout` | 单次调用的等待秒数，5–1800。 |
| `language` | 提示语用 `zh` 或 `en`。 |

## 安全和计费上的处理

- **密钥**：只从专用环境变量或隐藏输入读取，不写进代码、配置或记录。两家用了同一把密钥、前缀明显填反、任务或配置里出现密钥时，一律不发送。写入记录前再遮盖一次已知密钥。
- **防止误走 API 计费**：命令行子进程只继承白名单里的环境变量，所有 `*_API_KEY` 和令牌变量都会被去掉。Claude Code 加 `--setting-sources ""`，跳过可能配置了 `apiKeyHelper` 的设置文件。第一次调用前检查 `claude auth status` 是否为 claude.ai 订阅登录，`codex login status` 是否不是 API 密钥登录，不符合就停止。
- **不自动重试**：任何一轮失败、超时或结果不明（`uncertain`，可能已经计费）都会让整个接力停下，不会重发。
- **工具权限**：Claude 关闭全部工具，Codex 用只读沙箱，Grok 拒绝全部工具权限。三家只能读写文字，不会改你的文件。
- **记录**：命令行报错只记退出码，不记 stderr，因为 stderr 可能回显提示词或路径。

## 已知限制和未在真机验证的部分

- 本原型只在模拟客户端和模拟网络下测试过，**没有在真实账号上跑过**。
- `codex exec --model` 和 Grok 的 `--prompt-file`、`--deny`、`--permission-mode`、`--max-turns` 参数取自 v0.5.2 适配器和各家文档，换版本后可能变化。先用 `--step` 跑一轮短任务确认。
- `codex login status` 的输出格式没有官方固定格式，relay 只看是否提到 API key。
- Grok 命令行没有做登录方式检查，只靠去掉 `XAI_API_KEY` 等变量。
- 每轮都是一次独立调用，靠转发全文保持上下文，不使用各家的会话续接功能。长任务会随轮数线性增加输入量。

## 离线测试

```sh
python -m unittest -v relay/test_relay.py
```

或者在 `relay` 目录运行 `python -m unittest -v test_relay`。测试不联网、不调用真实客户端。
