# 可选的双 API 示例

[返回首页](../README.md) · [改用官方客户端登录](../subscription/CODEX_SETUP.md) · [查看脚本](../collaborate.py)

`collaborate.py` 把同一段文字分别发给 Anthropic Messages API 和 xAI Responses API，并行取回两份结果。由你或主控 AI 对照原始资料和计算过程，决定采纳哪些内容。脚本不注册 MCP，没有客户端方案的持久任务账本，重新运行会发起新请求。

**两家 API 可能分别按量计费，程序没有美元硬上限。** 如果你想用官方客户端登录，请直接走[首次配置指南](../subscription/CODEX_SETUP.md)，无需执行这里的命令。

## 先看一遍离线输出

在仓库根目录用 Python 3.10 或更高版本运行以下命令。只使用标准库。Windows 若找不到可用的 Python，请先做[解释器自检](../README.md#第二步准备环境)。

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

1. 分别确认 API 账号、可用模型和费用设置。聊天订阅不保证包含 API 额度。可参考 [Anthropic API](https://platform.claude.com/docs/en/api/overview)、[Claude 定价](https://platform.claude.com/docs/en/about-claude/pricing)、[xAI API](https://docs.x.ai/developers/quickstart)、[Grok 模型](https://docs.x.ai/developers/models)和 [xAI 定价](https://docs.x.ai/developers/pricing)。
2. 只使用允许发给两家的文字。脚本对 xAI 设置 `store: false`，关闭后续检索存储。默认审计保留仍可能持续 30 天，零保留另有条件。见[文本请求存储](https://docs.x.ai/developers/model-capabilities/text/generate-text)和[安全说明](https://docs.x.ai/developers/faq/security)。
3. 请本人在可信、独立的交互终端运行。不要把密钥发到聊天、命令历史、截图或仓库。有终端权限的程序、同系统账号或管理员仍可能访问进程或环境中的数据。需要更强保护时请使用隔离环境。

## 如何输入密钥和任务

将示例中的两个模型占位符换成本人 API 账号支持的模型 ID。只选一种终端运行一次。`--ask-keys` 会在终端中隐藏输入，脚本不保存密钥，不能使用交互终端时会停止。`--confirm-paid` 只是防止误触的开关，运行前仍须获得使用者对发送任务和费用的明确同意。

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

在提示时输入一行任务。若想改用 UTF-8 文件，先在本地保存任务，在上面的命令中追加 `--task-file task.txt`。支持 UTF-8 BOM。空任务、无效 UTF-8 或超过 20,000 个字符的任务会在发送前被拦截。

<details>
<summary>使用环境变量、Windows 管道与发送前检查</summary>

- 自动化脚本可用 `COLLAB_ANTHROPIC_KEY` 和 `COLLAB_XAI_KEY` 代替 `--ask-keys`。模型变量仍为 `CLAUDE_MODEL` 和 `GROK_MODEL`。在私有环境中设置，注意子进程可继承这些变量。
- 示例不读取 `ANTHROPIC_API_KEY` 或 `XAI_API_KEY`。专用变量名能减少与其他客户端的冲突，但不能隔离密钥。若日常终端中已设置 `ANTHROPIC_API_KEY`，启动 Claude Code 时还要核对认证选择与 `/status`，防止误用按量计费。见 [Claude Code 认证说明](https://code.claude.com/docs/en/authentication)。
- 发送前检查两家的配置和密钥格式。任一方配置缺失或无效、识别出两家常见密钥前缀填反、任务含任一已配置的完整密钥时，两家都不发。此前缀检查仅识别 `sk-ant-` 和 `xai-`，无法确认凭据归属、模型权限或额度。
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

- **返回字段**包括供应商提供且符合格式检查的 `response_id`、`request_id`、`usage` 等。缺失不等于零。xAI 的 `cost_in_usd_ticks` 每 100 亿单位对应 1 美元，最终以账单为准。思考强度缺证据时显示 `not_verified`。[用量与费用](https://docs.x.ai/developers/cost-tracking) · [Claude 停止原因](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)
- **输出上限**用 `--max-tokens` 设置，默认每家 512，可选 1–4096。xAI 的 `max_output_tokens` 仅限制可见输出，推理 token 仍可能计费。[Responses 参数](https://docs.x.ai/developers/rest-api-reference/inference/responses.md) · [推理计费](https://docs.x.ai/developers/model-capabilities/text/reasoning)
- **网络超时**用 `--timeout` 设置，默认 60 秒，可选 1–300 秒。它限制单次网络操作，整个任务可能更久。每家最多请求一次。HTTP 408、5xx 和网络中断按提交情况不明处理。HTTP 400 只在条件允许时输出白名单内的 `error_type`，不回显错误正文。
- **中断**时，按一次 Ctrl+C 会尽力保留已记录的结果，未完成项标为 `submission_uncertain`，退出码为 130。远端可能仍在执行，强制退出、重复中断或迟到的结果仍可能丢失。详见 [Windows 键盘测试](WINDOWS_KEYBOARD_TEST.md)。
- **分享前**先解析脚本的 ASCII 兼容 JSON，再检查内容。中文和表情符号可还原。程序对已知完整密钥的遮盖无法识别所有变形、片段或其他敏感资料。

正常完成时，两家均返回完整待核对文本的退出码为 0。其他请求结果或线程启动异常通常为 1，本地预检失败通常为 2。退出码只说明程序状态。对照原始资料检查每份回答，保留分歧与缺失项。

测试命令见[首页离线验证](../README.md#离线验证与许可)。测试不连接真实供应商。用完后清除临时环境变量，妥善保管或移除本地任务文件。若同时注册了客户端协作服务，请先确认其使用的目录，避免删除仍在使用的源码。
