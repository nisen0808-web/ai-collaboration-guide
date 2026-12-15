# 可选的双 API 示例

[返回首页](../README.md) · [改用官方客户端登录](../subscription/CODEX_SETUP.md) · [查看脚本](../collaborate.py)

`collaborate.py` 把同一段文字分别发给 Anthropic Messages API 和 xAI Responses API，并行取回两份结果。由你或主控 AI 对照原始资料和计算过程，决定采纳哪些内容。脚本不注册 MCP，没有客户端方案的持久任务账本，重新运行会发起新请求。

**两家 API 可能分别按量计费，程序没有美元硬上限。** 如果你想用官方客户端登录，请直接走[首次配置指南](../subscription/CODEX_SETUP.md)，无需执行这里的命令。

## 先看一遍离线输出

在仓库根目录用 Python 3.11 或更高版本运行以下命令。只使用标准库。Windows 若找不到可用的 Python，请先做[解释器自检](../README.md#第二步准备环境)。

```sh
python demo_offline.py
```

示例使用模拟网络和假凭据。Claude 返回了待核验文本，Grok 的请求状态不明，预期退出码为 1。下面仅列关键字段。

```json
{
  "providers": {
    "claude": {"status": "complete_unreviewed", "output": "17 * 23 = 391", "effort": "not_verified"},
    "grok": {"status": "submission_uncertain", "reason": "transport_error", "retry": "not_attempted"}
  }
}
```

## 准备真实请求

1. 分别确认 API 账号、可用模型和费用设置。聊天订阅不保证包含 API 额度。可参考 [Anthropic API](https://platform.claude.com/docs/en/api/overview)、[Claude 定价](https://platform.claude.com/docs/en/about-claude/pricing)、[xAI API](https://docs.grok.com/developers/quickstart)、[Grok 模型](https://docs.grok.com/developers/models)和 [xAI 定价](https://docs.grok.com/developers/pricing)。
2. 只使用允许发给两家的文字。脚本对 xAI 设置 `store: false`，关闭后续检索存储。默认审计保留仍可能持续 30 天，零保留另有条件。见[文本请求存储](https://docs.grok.com/developers/model-capabilities/text/generate-text)和[安全说明](https://docs.grok.com/developers/faq/security)。
3. 请本人在可信、独立的交互终端运行。不要把密钥发到聊天、命令历史、截图或仓库。有终端权限的程序、同系统账号或管理员仍可能访问进程或环境中的数据。需要更强保护时请使用隔离环境。

## 提交前选好输出上限

| API | 默认上限 | 要改哪个参数 |
| --- | --- | --- |
| Claude Messages | 4096 个 token，含思考和正文 | `--claude-max-tokens` |
| Grok Responses | 512 个可见输出 token，推理另计 | `--grok-max-tokens` |

**Claude 旧默认值为 512，升级后允许更长的输出，实际费用可能增加。** 保留旧的 token 上限可用 `--max-tokens 512`。两家分别设置时，例如 `--claude-max-tokens 8192 --grok-max-tokens 1024`，把参数加到下方同一条命令，别多跑一次。单独设置一家时另一家用默认值。统一参数不能和分家参数混用。三个参数只接受 1–16000 的整数，各模型可能还有更低的上限。

Claude 采用 [Messages API 2026-10-21](https://platform.claude.com/docs/en/api/migration-2026-10-21) 的纯文本请求。思考可能先耗尽上限，调高后仍可能截断。Grok 的 `max_output_tokens` 不限制推理费用。两种上限都不能保证花费金额。[Claude 截断排查](https://platform.claude.com/docs/en/build-with-claude/thinking-troubleshooting) · [Grok Responses 参数](https://docs.grok.com/developers/rest-api-reference/inference/responses.md) · [推理计费](https://docs.grok.com/developers/model-capabilities/text/reasoning)

## 如何输入密钥和任务

将示例中的两个模型占位符换成本人 API 账号支持的模型 ID。只选一种终端运行一次。`--ask-keys` 会在终端中隐藏输入，脚本不保存密钥，不能使用交互终端时会停止。必须完整写出 `--confirm-paid`，缩写不会触发请求。运行前仍须获得使用者对发送任务和费用的明确同意。

**Windows PowerShell**

```powershell
$env:CLAUDE_MODEL = '<Claude 模型 ID>'
$env:GROK_MODEL = '<Grok 模型 ID>'
python collaborate.py --ask-keys --confirm-paid
```

**macOS 或 Linux 的 Bash**

```bash
export CLAUDE_MODEL='<Claude 模型 ID>'
export GROK_MODEL='<Grok 模型 ID>'
python3 collaborate.py --ask-keys --confirm-paid
```

短任务可在提示时输入一行。**长任务和多行任务请直接使用文件**。将原文保存为 UTF-8，在上面的命令中追加 `--task-file task.txt`。支持 UTF-8 BOM。指定 `--task-file` 后，路径为空或文件无法读取时，脚本会停止，不会改读终端或管道。空任务、无效 UTF-8 或超过 20,000 个字符的任务会在发送前被拦截。

[Linux 终端的规范输入模式](https://man7.org/linux/man-pages/man3/termios.3.html)可能丢弃超出一行缓存的内容，仍向程序返回换行符。交互输入缺少行尾换行，或正文达到 4,095 个 UTF-8 字节（macOS 保守取 1,023 字节）时，脚本在读取密钥和联网前停止。终端设置各异，低于阈值也不能保证原文无损。文件和管道不受这一行阈值限制。

<details>
<summary>使用环境变量、Windows 管道与发送前检查</summary>

- 自动化脚本可用 `COLLAB_ANTHROPIC_KEY` 和 `COLLAB_XAI_KEY` 代替 `--ask-keys`。模型变量仍为 `CLAUDE_MODEL` 和 `GROK_MODEL`。在私有环境中设置，注意子进程可继承这些变量。
- 示例不读取 `ANTHROPIC_API_KEY` 或 `XAI_API_KEY`。专用变量名能减少与其他客户端的冲突，但不能隔离密钥。日常 Claude Code 还可能优先使用云平台配置、令牌或 `apiKeyHelper`。请在本机核对 [认证顺序](https://code.claude.com/docs/en/authentication#authentication-precedence) 和 `/status`，不要把配置贴进聊天。
- 发送前检查两家的配置和密钥格式。配置缺失或无效、两把密钥相同、密钥前缀明显填反、模型名以常见密钥前缀开头，或者任务和模型名中含任一已配置的完整密钥时，两家都不发。前缀检查仅识别 `sk-ant-` 和 `xai-`，无法确认凭据归属、模型权限或额度。
- 若已收到响应头，随后读取正文超时或连接中断，脚本会尽量保留格式有效的请求编号，报告 `submission_uncertain`，不重试。收到的正文短于有效的 `Content-Length` 时，即使已有内容能解析成 JSON，也按连接中断处理。遇到重复字段等歧义 JSON 时，报告 `invalid_response`。
- Windows 默认拒绝管道输入，避免上游将中文变成问号。确认整条管道正确传递 UTF-8 后才使用 `--stdin-utf8`。若连续 `??` 是原文，可再指定 `--allow-suspect-question-marks`。程序无法修复上游已经发生的乱码，优先使用文件。

</details>

## 如何读结果

| 状态 | 含义 |
| --- | --- |
| `complete_unreviewed` | 已收到完整文本，仍须核验其内容。 |
| `truncated`、`incomplete` | 输出截断或未完整返回。可保留已有部分及可用编号，不将其当作完整答案。 |
| `refused`、`invalid_response` | 供应商拒绝，或响应无法解释。 |
| `not_submitted` | 该请求未发出，检查本地配置。 |
| `failed` | 收到明确失败响应。 |
| `submission_uncertain` | 无法确认远端执行情况，可能已经计费。不要自动重试。 |

- **返回字段**包括供应商提供且符合格式检查的 `response_id`、`request_id`、`usage` 等。缺失不等于零。xAI 的 `cost_in_usd_ticks` 每 100 亿单位对应 1 美元，最终以账单为准。思考强度缺证据时显示 `not_verified`。[用量与费用](https://docs.grok.com/developers/cost-tracking) · [Claude 停止原因](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)
- **Claude 截断且没有正文**时，输出保留 `status=truncated` 和 `reason=max_tokens`，并标记 `diagnostic=token_limit_reached_before_text`、`retry=not_attempted`。若收到有效的 `usage.output_tokens_details.thinking_tokens`，只保留计数。缺失计数时无法判断思考消耗了多少。脚本不会自动加预算或重发。
- **网络超时**用 `--timeout` 设置，默认 60 秒，可选 1–300 秒。它限制单次网络操作，整个任务可能更久。每家最多请求一次。HTTP 408、5xx 和网络中断按提交情况不明处理。HTTP 400 只在条件允许时输出白名单内的 `error_type`，不回显错误正文。
- **Grok 状态冲突**时，例如顶层标记 `completed`，消息却标记 `incomplete`，脚本保留可读片段，报告 `invalid_response` 和 `conflicting_status`。消息省略状态字段时仍可正常解析。
- **启动或等待请求线程期间**，按一次 Ctrl+C 会尽力保留已记录的结果，未完成项标为 `submission_uncertain`，退出码为 130。远端可能仍在执行。若在生成或写出最终 JSON 时中断，结果可能丢失。强制退出、重复中断或迟到的结果也有同样风险。详见 [Windows 键盘测试](WINDOWS_KEYBOARD_TEST.md)。
- **分享前**先解析脚本的 ASCII 兼容 JSON，再检查内容。中文和表情符号可还原。程序对已知完整密钥的遮盖无法识别所有变形、片段或其他敏感资料。

正常完成时，两家均返回完整待核对文本的退出码为 0。其他请求结果或线程启动异常通常为 1，本地预检失败通常为 2。退出码只说明程序状态。对照原始资料检查每份回答，保留分歧与缺失项。

测试命令见[首页离线验证](../README.md#离线验证与许可)。测试不连接真实供应商。用完后清除临时环境变量，妥善保管或移除本地任务文件。若同时注册了客户端协作服务，请先确认其使用的目录，避免删除仍在使用的源码。
