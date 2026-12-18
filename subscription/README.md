# 本机 AI 协作（0.9.1 测试版）

本版支持[先取回独立结果和统计耗时](#等待与统计)、[讨论提前结束](DISCUSSION.md)、[信箱按进度调整等待](MAILBOX.md)和[升级前检查](CODEX_SETUP.md#升级前检查)。原请求键和旧回执仍可用。

[审批过期恢复](RESUME.md)和[接力复核](DISCUSSION.md)仍按原编号进行。收到 `mail_stale` 或 `review_ref_stale` 时停止该步，先核对状态，不换键补发。

首次使用或希望让新项目默认尝试协作，请先看 [Codex 首次配置指南](CODEX_SETUP.md)。
其中包括官方登录、连接验证和经使用者选择后合并的[通用规则模板](CODEX_GLOBAL_RULES.md)。

让主控 AI 先处理任务，再分别邀请使用者自己的 Claude 和 Grok 协作，并检查各自结果。每个人使用自己的官方客户端和账号；程序不要求使用者生成或向主控提供 API 密钥。

**[审批过期后继续](RESUME.md)**。在原聊天说“继续”，Codex 按原编号查进度，不重发受阻的步骤。已收到的结果仍需核验，其他成员可继续获准的独立工作。客户端可能仍会要求批准。

**[协作信箱](MAILBOX.md)** 可以让 Codex 在授权名单内选人、核对后按计划接力，一起返回每封信的进度、回复摘要和最后结果。用同一个 `collab_mailbox` 工具发信、等回复、查原信和转发。Codex 在当前聊天里主持，每次只联系一家。默认最多发两次，首封也计入。

**[协作者受限时继续工作](#协作者受限时如何继续)。** 一家受限时，另一家和 Codex 继续已获准的独立任务。两家都受限时，Codex 根据能核实的材料完成可交付部分，并说明还缺哪些核验。

**[断线续接](RESUME.md)**。用原聊天、原账本和原请求键找回 Grok 阅读结果。主控核验后继续交给 Claude，已有后项只查询。不会恢复已终止的客户端进程。

**[两步有序接力和第四级论据交换](DISCUSSION.md)**。Codex 在授权范围内核对原回答、回执和收件人，再传一条观点及可选的最多三条依据。保留常规单家、双家及写作流程。

使用者可以启用[最近 30 条公开帖的分页核对](RECENT_POSTS.md)，每页最多 10 条。数据来自使用者授权的来源，工具本身不联网。

0.5.1 在 Windows 已完成从隔离安装到双家真实派单、回答回收和内容验收的测试。[并行开发和完成通知](#并行开发和完成通知)支持两份独立文本文件、状态提醒和断线补查。独立后台与 Windows 桌面提醒分别选开。后台交接仍只用模拟客户端验证。详见[验证记录](EVIDENCE.md)。

## 使用方式

准备 Python 3.11 或更新版本、Codex，以及官方 Claude Code 2.1.285 或更新版本及 Grok Build 命令行客户端。由使用者自行完成各客户端的账号登录，不向聊天发送密码、验证码、令牌或 API 密钥。

Windows 请先运行 `python --version`，确认明确输出 Python 3.11 或更新版本；没有输出时，改用真实解释器的完整路径。在 `subscription` 目录中，PowerShell 写法为 `& "实际路径\python.exe" ai_team.py --help`，看到帮助文字后再继续。以下 `python ...` 均可作同样替换；详见[Python 入口自检](../README.md#第二步准备环境)。

当前以 Windows 和 Linux 为开发验证平台。**macOS 尚无受支持的卡槽恢复路径**：不确定任务占满并发位后，本工具不能释放；因此暂不推荐在 macOS 安装持久协作服务，不要通过删除账本来绕过。

也可以把此仓库交给自己的 Codex，并发送以下指令：

> 请阅读本仓库的 README，检查我的系统是否安装 Claude Code 和 Grok Build，指导我分别使用官方登录流程，随后按文档将本仓库的 MCP 服务接入 Codex。保留我现有的其他服务和任务；不要读取、索取或复制我的密钥、验证码与登录令牌。先仅在当前项目启用自动分工，经我同意再用一个简单问题检验两家的实际结果，并分别报告未完成项。

先在终端进入仓库内的 `subscription` 目录。运行 `python -B ai_team.py setup-check` 检查软件是否存在，再运行 `python -B ai_team.py check-claude` 检查版本与启动选项。确认 `issue` 为 `null` 后，由本人在终端登录。

```text
python ai_team.py login claude
python ai_team.py login grok
```

这会分别打开官方客户端的登录流程，登录信息由官方客户端保存。默认使用项目专用的本机数据目录；不会复制其他客户端已有的登录文件。如果希望使用已经登录的官方客户端配置，也可以显式设置 `--claude-profile` 或 `--grok-profile` 指向各自现有的配置目录，CLI 将自行读取其配置，不需要复制令牌。客户端未在系统路径时，可用 `--claude-cli` 或 `--grok-cli` 指定其位置。

当前 Grok 连接会检查是否加载了额外扩展或资料；只有检查结果明确表示技能已禁用时才会放行，未知状态仍可能导致停止。官方客户端在合成独立配置下会对已禁用技能返回 `disabled: true`；这次非生成检查不能证明模型运行期间的全部行为。若检查停止，主控应继续自己的工作并说明 Grok 未参与，不能把它当作完成的协作。

如果结果的 `inspection_reason` 是 `skills_present_or_unknown`，说明官方检查发现的技能没有全部明确标记为禁用；这并不证明它们已经运行。对**仅供本工具使用的独立 Grok 配置**，可由使用者或其主控依据[官方技能配置说明](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/08-skills.md)选择禁用相应技能，再用官方 `grok inspect --json` 检查是否明确返回 `disabled: true`。技能名称和路径可能属于私密信息，请勿贴到聊天或公开仓库。程序不会自动修改已有或共享配置；设置是否生效以实际官方检查为准，检查后配置仍可能发生变化。其他固定类别表示其他扩展或检查结果未知，不能一律归因于技能。原任务已失败或提交状态不明时，不自动重新发送。

当本工具明确禁用子代理时，检查报告里仅列出的官方内置代理不会单独导致停止；其他来源仍需明确处理。检查报告中的部分元数据尚不能验证，任务结果会标明这一点。

`install` 会将本服务添加到 Codex，并使用独立名称以避免覆盖现有服务；按提示重启连接后生效。也可将以下服务器命令手动添加到支持 MCP stdio 的主控客户端：

安装预检仅按名称识别 `ai_team` 和 `ai_team_` 前缀（不区分大小写），不会自动识别名称不同的旧协作服务，例如 `ai_collaboration` / `hub.py` 方案，也不检查全局规则是否仍指名调用旧服务。预检通过不代表没有旧服务或不会重复派发。安装前请按[配置指南第 1 步](CODEX_SETUP.md#1-准备稳定的源码目录)人工检查全部协作注册和全局 `AGENTS.md` / `AGENTS.override.md`，由使用者决定保留、停用或替换；决定及调用范围未明确前不安装，停用或替换须等使用者确认旧服务没有在途任务，再按确认的迁移步骤处理。

新安装需要同时找到两家客户端。缺少任一家时，`install` 会在注册和写入标记前停止。安装后可按任务选择单家。注册前会在 Codex 配置目录和工具数据目录分别写入尝试标记。遇到失败或中断，请先看[安装失败后如何恢复](CODEX_SETUP.md#安装失败后如何恢复)。

```text
python /absolute/path/to/ai_team.py serve
```

例如，Codex 的 CLI 支持 `codex mcp add <名称> -- <服务器命令>`；桌面应用也可在 MCP 设置中添加本地服务。替换命令中的路径，并在添加后按客户端提示重启连接。[Codex MCP 文档](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

模型和思考强度可通过 `--claude-model`、`--grok-model`、`--claude-effort` 和 `--grok-effort` 调整；默认值只是通用起点，实际可用性以各自账号与客户端为准。两家服务的用量、订阅和可能产生的费用由使用者自己的账号管理。

安装前请用官方客户端列出当前账号可用模型；新安装必须在 `install` 命令中通过 `--grok-model` 显式选择其中一个。已安装连接及其他命令的默认行为不变。[官方设置示例](https://docs.grok.com/build/settings)使用 `grok-build` 作为默认名称，但一次只读检查的模型列表没有列出这个名称；这不能证明它无效，也不能证明其他账号可用相同模型。模型出现在列表中不等于已通过真实任务测试。

直接运行 `grok models` 可能使用另一份配置。请用 `python ai_team.py models grok`，并沿用登录时指定的数据目录、配置目录和客户端路径。成功时每行只显示一个识别出的模型 ID。发现已知的未登录提示、没有识别到模型或客户端报错时，查询失败，不显示原始诊断。详情见[选择模型](CODEX_SETUP.md#3-选择模型并接入-codex)。将下面的 `可用模型名` 替换为使用者选定的名称后安装。

```text
python ai_team.py install --grok-model 可用模型名
```

安装会保留 Python 启动器的路径，不主动解析到符号链接指向的版本目录。如果当前 Python 本身报告的是版本目录，可在 `install` 时用 `--python-cli "稳定的Python启动器路径"` 明确选择，工具会先做不联网的版本检查，再注册服务。不要选择会随升级删除的临时版本目录。省略该参数时仍使用当前解释器，不能保证它的路径长期不变。此设置只影响新安装，不会修改已有服务或运行中的任务。

本工具启动 Claude 客户端时会设置官方的安全模式环境变量，请求不加载所选配置中的 CLAUDE.md、技能、插件、钩子、MCP 服务和自动记忆；官方文档表示认证仍可正常使用。Windows 专用测试配置曾在设置这些变量后完成一次真实简短任务，见[验证记录](EVIDENCE.md)。这不是对实际加载内容的证明：旧版客户端可能忽略该变量，组织托管策略仍然生效。[环境变量说明](https://code.claude.com/docs/en/env-vars)

### Claude 启动检查

`python -B ai_team.py check-claude` 只在临时目录检查版本和启动选项。指定路径时加 `--claude-cli "客户端完整路径"`。选好模型后加 `--claude-model <选定的模型名>`，否则只查通用要求。基础版本为 2.1.285。根据本次[实测](EVIDENCE.md)，指定 `claude-fable-5-2` 时要求至少 2.1.290，安装器也会在写入标记之前检查。此规则只匹配明确的型号，不推测别名或其他型号的要求。每次 Claude 新任务在发送正文前再次检查，再执行 `auth status`。检查失败会释放本次本地占位，Grok 可继续。旧请求不会自动补发。

| `issue` 或任务错误码 | 如何处理 |
| --- | --- |
| `cli_not_found` | 检查安装和路径，必要时指定 `--claude-cli`。 |
| `claude_version_unavailable` | 版本查询失败或输出不符合预期。只在本机核对 `claude --version`。 |
| `claude_version_too_old` | 使用满足 `minimum` 的官方客户端，再带上相同型号和路径重做检查。 |
| `claude_print_mode_unverified` | 帮助读取失败、关键选项缺失或提示默认模式可能变化。核对 `--help` 和[官方说明](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode)，确认适配器兼容后再使用。 |
| `subscription_login_unavailable` | 任务启动前未确认订阅登录，核对专用配置及[认证顺序](https://code.claude.com/docs/en/authentication#authentication-precedence)。 |

`--permission-prompts` 只解决权限提示。最低版本取决于 `CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES=0`，从 2.1.285 起生效。适配器还设置 `CLAUDE_CODE_MAX_RETRIES=0` 和 `CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK=1`，限制常规重试并禁止流式失败后改用非流式请求。以上设置不能证明每笔费用。见[环境变量说明](https://code.claude.com/docs/en/env-vars)。

`--bare` 不使用订阅登录，官方已预告未来可能将其设为 `-p` 的默认模式。适配器不传 `--bare`，也不继承 `CLAUDE_CODE_SIMPLE`。检查会拦截帮助中可识别的变化。客户端未在帮助中披露的行为、托管策略或实际账单仍需另行核实。

适配器还传入 `CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK=1` 和 `--settings '{"switchModelsOnFlag":false}'`。建议使用 [2.1.312](https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md#21312) 或更新版本。启动检查要求客户端列出 `--settings`。这些设置用于限制[遇到标记后切换模型](https://code.claude.com/docs/en/model-config#ask-before-switching)，执行时仍要核对实际记录，不能仅凭参数认定模型未切换。

Claude 的 [`success` 结果](https://code.claude.com/docs/en/agent-sdk/python#resultmessage)也可能带有 `is_error=true`。如果 `stop_reason=refusal`，即使 `terminal_reason=api_error`，工具也会在核对退出状态、会话及其他字段后报告 `refused`。只保留 `result` 中的拒答文字，标记为部分输出。若该字符串为空，工具不会另读会话补全正文。报文同时带有 API 错误标签或 HTTP 错误状态时，按冲突处理并隐藏正文。

确认本机进程退出且 API 错误字段一致时，401 对应 `login_required`，403 对应 `provider_permission_error`，429 对应 `rate_limited`。400、402、404、413、422 统一为 `provider_reported_error`，不凭状态码猜测模型或余额。缺少可核对状态的 API 错误、408、5xx 和矛盾报文仍按提交不明处理。拒答、失败和提交不明均不自动重发。

**登录预检通过后仍可能过期。** 从 0.5.1 起，如果 Claude 已退出，返回的错误或结果无法判定，适配器会在部分原本只显示 `invalid_provider_response` 的情形下复查一次 `auth status`。明确显示已退出登录时，结果为 `submission_uncertain`，错误提示改为 `login_required`。它只说明当前登录已失效，无法判断原任务是否执行。请保留原请求键，核对原任务。重新登录后也不要自动重发。

### Grok 模型和思考强度

[官方 CLI 指南](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md)列出的通用档位为 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`。安装器校验拼写，适配器按原值传参。具体选项取决于客户端、模型与账号。[Grok 4.7](https://docs.grok.com/build/agents-window/models/grok-4-7) 只列 `low`、`medium`、`high` 和 `xhigh`。

核验时比对请求、会话摘要与用量记录中的模型 ID，并检查实际记录的强度。仅保留[历史样本](EVIDENCE.md)支持的单向别名 `grok-4.7` → `grok-4.7-build`。其他模型要求完整 ID 相同，不按后缀猜测。字段缺失时不算通过。客户端记录匹配不能独立证明服务端思考强度。

为减少无关工具调用，适配器用非空 `--tools grep` 限定范围，再用 `--disallowed-tools` 移除 `grep` 及已知工具 ID，保留 `--deny "*"`、`dontAsk` 和扩展预检。[工具过滤说明](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md#tool-filtering)提示，客户端仍可能显示 MCP 元工具。不能凭纯文本输出断定所有工具都已隐藏，或回答一定完整。

### 协作者受限时如何继续

新任务和原聊天里未完成的部分都适用。续办时 Codex 先查原任务。遇到忙碌、限流、超时、拒答、结果不全或证据不足，只停受影响的步骤和依赖它的交接。无需仅因一家受限就询问能否继续。使用者若要求等待、指定成员必须完成或要求全部核验通过后才能交付，仍须满足这些条件。

部分 MCP 回执会在顶层返回 `continuation`。`host_action="continue_independent"` 提醒主控继续独立工作。它不会自动派单、扩大权限或代替验收。没有这个字段也须逐家检查原回执。

| 字段 | Codex 怎么处理 |
| --- | --- |
| `skip` | 按成员和原因暂停受影响的步骤。不要把本机忙碌推断为账号额度用尽。 |
| `remaining` | 仅用于派单前的状态检查。列出的成员仍须核对分工和权限，不能保证实际可用。 |
| `track_original` | 按列出的成员跟踪原请求。提交不明时同一家也可能在 `skip` 中，暂停依赖步骤的同时继续查原单。 |
| `review` | 取回相应成员的原回答，核对内容、退出状态及模型和强度等执行证据。 |

**尚未派单。** 例如两家原定独立检查同一份计算，首次 `collab_status` 返回的 `continuation.remaining` 只有 `grok`。确认任何入口都没尝试提交、原计划为普通并行、使用者允许 Grok 单独做自己的检查后，Codex 用原脱敏目标及 `tier="specialist"`、`specialist="grok"`、`lead="codex"` 重新调用 `collab_plan`。核对新分工后，用新 `assignment` 调用一次 `collab_submit`，仅发 Grok 原有的任务。不再调用 `collab_status`，不把 Claude 的任务或资料转给 Grok。只剩 Claude 时同理。顺序依赖、文件双派、讨论和必须由两家完成的任务不适用。

**已尝试提交或无法确定。** 只查原键，不换键、不拆单补发、不改走其他入口。双家批次登记后，服务在发送前分别检查每家的本机状态。若一家已无空位，这一项会记为 `not_submitted`，原因是 `provider_busy`，另一家仍可继续。状态检查出错、超时或数据格式异常会提示 `status_unavailable`。客户端的 `ready` 为 `null` 仅表示未知，单凭这一项不会判定故障。

用未受影响成员的子请求键查 `collab_wait`，该键的 `after` 从 0 起，之后用它自己的 `cursor`。用同一子请求键和成员名查 `collab_result`，不用等另一家。批次返回 `receipt_pending` 时，`partial_events` 可能已列出有回执成员的完成通知。它不推进批次游标，回执补齐后同一通知可能再次出现。只按原键查结果，不因通知再发任务。回执缺失或未通过核验时，不把这份结果交给下一家。顺序任务若返回 `handoff_issue=evidence_pending` 或 `evidence_mismatch`，表示执行证据待定或冲突。此时旧的交接凭据失效，原结果仍可查看。

**交付。** Codex 用已获准且能独立核实的资料做完可做的部分，只在缺少必要信息或确需新增授权时询问。说明实际参与者、受限原因和未核验项。单家结果或主控自查不能算作两家独立核验。工具审批、分享范围、原模型和计费设置保持不变。

### 任务执行与恢复

**Windows 未启用独立后台或交接未确认时，请等取回所有回答再退出 Codex 或重载连接。** 在早期版本的[隔离测试](EVIDENCE.md)中，退出 Codex 的 app-server 同时中断了两家模拟任务。重开后先用原键查看 `collab_check` 或 `collab_snapshot`，再用成员原键查 `collab_result`。账本中的 `running` 可能滞后，进程退出也不能证明供应商没有接到任务。仍然占位时按下一节操作。

慢任务达到等待阈值后标记为未确认，后台可继续等待原进程并回收结果。服务重启后可以按原任务查询，但进程被系统终止或结果丢失时无法保证恢复。

新任务对 Claude 和 Grok 统一限制为 **100,000 个 UTF-8 字节**，并在保留请求或启动客户端前检查。中文字符通常占多个字节。首次提交前检查长度，必要时缩短或拆分尚未提交的任务。提交后不自动重发已有任务。旧版已接受的超长任务仍可按原请求键查询。用完全相同的原输入重放时只返回原记录，不重新提交。

如果某个任务的运行状态无法确认，它可能继续占用本工具的本地并发位置；此时主控应继续能够完成的部分，并说明缺少的协作。状态接口会分别显示近期有活动迹象的任务数和不确定的占用数；程序不会自动清理未知作业，可由使用者按下一节手动释放。

### 释放卡住的并发位

电脑重启或进程被终止后，未确认的任务会一直占用本地并发位，占满后该供应商只返回 `provider_busy`。先列出占位任务：

```text
python ai_team.py reconcile claude
python ai_team.py reconcile grok
```

由使用者本人确认对应的官方客户端进程已经退出后，再释放指定任务：

```text
python ai_team.py reconcile grok --release 任务编号 --confirm-process-exited
```

释放只修改本工具的本地记录：不结束任何进程，不向供应商取消，也不会重新发送。任务仍显示为提交状态不明，原因码为 `operator_released`；`release_basis=operator_confirmed` 是使用者的确认，不能当作程序观察到客户端退出。只有绑定的工作进程已被程序确认退出、且使用者另行确认该任务的官方客户端进程也已退出时，才能释放。AI 不得自行推测进程已退出或代替使用者添加确认参数；须由使用者对具体任务明确确认。尚未绑定身份、仍在运行、身份不可确认或记录破损的任务会被拒绝；旧版 Claude 任务可能没有身份记录，因此不能安全释放。释放前已有的部分结果尽力保留，释放后才返回的结果无法保证入账；使用者须自行核实该任务的所有相关进程。使用了自定义 `--data-dir` 时，这里也要带上相同的参数。账本应位于可信的私有目录；无法确认其安全性时不要使用释放命令。

如果启动阶段中断，记录可能尚未绑定可验证的工作进程，此时上述命令会拒绝释放。macOS 当前无法核实工作进程身份，也不能用该命令释放。主控应继续其他可完成的工作并说明限制，不要删除数据库、换任务标识重发或猜测进程状态。

#### 没有进程身份的旧任务

Windows 和 Linux 可使用 `legacy_reconcile.py` 对单个旧任务做分两步的人工对账。**只有使用者本人能够逐项确认下列条件时才能释放；AI 不得自行代为声明：**其他任务已经自然结束；旧调度器、旧 MCP 连接及其自动启动均已停用；账本仅在这台机器本地使用、未被其他设备共享；对应客户端进程已结束；已经安装新版且之后只有新版服务会访问账本，旧版不能再访问。若有任何一项不确定，就保留占位并调查。

先用上面的 `reconcile` 查看具体任务编号。将下面的 `<账本路径>`、`<任务编号>` 和 `<私有对账单路径>` 替换为实际值，在本目录运行：

```text
python legacy_reconcile.py prepare claude <账本路径> <任务编号> <私有对账单路径>
```

Grok 将 `claude` 改为 `grok`；Claude 账本位于数据目录的 `claude-jobs/jobs.sqlite3`，Grok 账本是 `grok-jobs.sqlite3`。对账单只供本机对账，保存到受操作系统保护的私有目录，不要提交或分享；Windows 上程序不验证目录权限。此步骤只读原任务并写入对账单。然后在确认其他任务均已结束且旧服务及自动启动已经停用后，由使用者**完整重新启动计算机**；休眠或快速启动关机不等同于重新启动。重启后不要启动旧服务。

只有重新逐项确认上述条件后，使用者才运行：

```text
python legacy_reconcile.py release <账本路径> <私有对账单路径> --attest-same-machine-local --attest-dispatchers-stopped --attest-full-restart --attest-cli-exited --attest-new-version-only
```

程序会检查账本文件和任务记录与快照是否一致。新对账单还要求：Linux 的系统启动标识改变；Windows 出现新的 `Kernel-General` 启动事件，原事件仍在系统日志中且内容一致。它不再要求重启后的开机时长更短，也不通过“当前时间减去开机时长”推算，所以单纯调快或调慢时钟不会放行。无法读取启动证据或原事件已清除时会拒绝，不降级到时钟判断。[Windows 启动事件说明](https://learn.microsoft.com/en-us/troubleshoot/windows-server/performance/troubleshoot-unexpected-reboots-system-event-logs)、[Linux 启动标识说明](https://docs.kernel.org/admin-guide/sysctl/kernel.html#random)。

旧的第 1 版对账单仍按原来的“运行时间下降”规则处理，保留其较短的操作窗口；不能事后补造启动证据。新第 2 版对账单须由新版工具处理。无论哪一版，以上都是本机辅助证据，不证明其他机器或远端任务已停止。五项声明仍由使用者负责，程序不能验证这些事实。释放后原任务保留为 `operator_released`、提交状态仍不明，不重发；已经保存的部分结果保留，之后迟到的结果可能无法入账。记录破损、仍有进程身份、账本变化、不可核验的路径或不受支持的平台会被拒绝。Windows 上已有一次合成账本的真实跨重启释放实测，范围见[验证记录](EVIDENCE.md)文末；真实供应商任务的跨重启释放仍未验收。不应为对账中断正在运行的任务。

拒绝时会显示固定 `Reason`，不输出异常原文或私有路径：`no_corroborating_restart` 表示未取得新的启动证据；`boot_evidence_unavailable` 表示系统记录无法读取或不完整；`ticket_mismatch` 表示对账单不适用；`job_has_a_worker_identity` 应改用普通 `reconcile` 并检查进程；`ledger_unreadable` 表示账本检查失败。先查明原因，不自动重发供应商请求，也不要删除数据库。

启动事件不验证完全重启、快速启动或休眠恢复的区别，也不证明客户端进程已经退出；不能代替使用者的五项确认。若日志轮转清除了对账单对应的原事件，该票会被拒绝，须在核对原任务后重新准备，并等待其他工作安全结束后由本人再次完整重启。不要自行删除旧票、重新派发或为这项测试中断其他工作。

如果提示“操作未确认”，包括写入或提交发生异常时，不要自动重试；先检查指定任务的账本状态和对账单。准备阶段写入失败也可能留下不完整的对账单。请在核对原任务后再人工决定如何处理。

如果本机账本尚未创建、不可访问或未通过安全检查，对账会返回失败并说明未检查到原任务；这不代表一定没有任务。

任务标识和请求标识也可能被记录、显示或传给供应商，不应包含个人信息或密钥；对账输出属于本机敏感记录，不应上传到公开仓库。

某一家没有启动时，状态接口的 `setup_issue` 会给出固定原因码，包括 `cli_not_found`（找不到客户端）、`invalid_configuration`（模型、思考强度等参数不合法）、`unsafe_ledger_permissions`（账本所有者或权限不符合要求，或访问被拒绝）、`local_state_unavailable`（本地目录或数据库不可用）或 `session_evidence_model_invalid`。原因码不含路径和错误原文。

## 自动分工

### 协作信箱

短消息往来可在授权范围内用 [`collab_mailbox`](MAILBOX.md)。首封用 `send`，按原请求键用 `read` 查回复。回复首行的 `TO: grok` 或 `TO: claude` 只是收件人建议。Codex 逐次核对原回复、执行证据和收件权限后，才用 `forward` 转交获准的单行摘录和新问题。无需复制聊天记录或另外派单。

未指定首位时可用 `auto_select=true`，只从 `recipients` 里选。预先获准的下一问按顺序放在 `relay_messages`，每次只处理一项。Codex 核验后用 `handoff` 和原计划自动转交，无须为了记录再调用其他工具。查看 `progress` 和 `summary`，有缺口时保留有效结果，不能把上一轮当成最终回信。详见[示例和字段说明](MAILBOX.md)。

只允许一家接收时，首封只列这一家。指定了写作、全文阅读、独立复核或其他必经步骤时保留原流程。两步任务都已确定时可用下方的自动接力。需要两家先独立判断再交换意见时用第四级讨论。

### 两步自动接力

例如“先查找官方资料后整理摘要”。预览中出现 `chain` 说明可以考虑使用 `collab_chain`。先核对资料是否已具备、每家能否接收，工具本身不会为模型增加浏览或搜索权限。Codex 审核前项后，在授权范围内自动执行第二步。需要按原文写稿、逐条阅读或另有依赖时，沿用原分步流程。[使用示例](DISCUSSION.md#两步自动接力)

### 第四级多轮讨论

例如“评估大型项目架构方案的取舍”。若 `collab_plan` 返回顶层 `tier: 4` 和 `discussion`，Codex 先核对使用者意图及可分享的内容，再用 `collab_discuss` 组织讨论。此时 `assignment` 仍为 `team` 和 `parallel`，不要按它另派普通双家任务。明确指定 `tier="team"` 可保留普通三家分工。

Codex 先形成自己的判断，取回两家独立回答。确需交叉质疑且两份回答符合条件时，只转发获准的一行观点及可选的最多三条依据。遇到缺口可在第一轮停下。使用者无需自己搬运回答。参见[操作示例、回执与停止条件](DISCUSSION.md)。

### 专业角色与本机工具

按[可选资源指南](RESOURCES.md)把 Agency Agents、HyperFrames 和 GSAP 装到受信任的独立目录。注册时传 `--resources-dir`，现有连接只更新原参数。使用者直接说明交付物即可。先在 `subscription` 目录执行以下命令检查样例，不必登录。

```sh
python -B ai_team.py plan "制作带中文字幕的动画视频" --resources-dir "<资源目录的绝对路径>"
```

匹配时，`collab_plan` 在原分工旁增加 `resource_plan`。其中 `available` 表示找到了必要文件，`missing` 标出缺项，`executed=false` 表示尚未执行。完整角色组合可用时，`assignment.profile` 是固定类别，派单只传原样的 `assignment` 和各自获准的任务。中枢根据类别为每家生成简短职责提示。文件交付、严格格式和接近字节上限的任务优先保留原约定。

资料和角色文件的内容、工具目录、预览目标都不会因此自动转发。没有安装或没有命中时继续使用原分工。要关闭本次专业角色和工具建议，在预览时传 `resources="off"`，或在终端预览命令后加 `--resources off`。旧请求按原键和原分工查询。

### 领队、顺序和派单

0.3.0 增加本地规划工具 `collab_plan`。简单请求由 Codex 直接答。需要协作时，Codex 用一句脱敏的任务目标生成建议。规划工具不探测账号、不提交任务，也不把目标写入任务账本。客户端自身可能保留工具调用记录。

例如，调用 `collab_plan` 时传入以下参数。

```json
{"objective": "先查证两个来源，再写报告"}
```

返回结果中的 `assignment` 如下。另有各自的工作职责 `roles`、状态检查范围 `scope`、`rule_matched: true` 和 `dispatched: false`。

```json
{"tier": "team", "lead": "claude", "providers": ["grok", "claude"], "sequence": "grok_first"}
```

| 规划参数 | 用法 |
| --- | --- |
| `objective` | 必填。用不超过 2,000 个字符说明想得到的成果，别粘贴原始材料、账号或私人信息。 |
| `tier` | `direct` 直接答、`specialist` 只找一家、`team` 普通三家分工、`discussion` 第四级讨论。 |
| `lead` | `codex`、`claude` 或 `grok`。组长必须参与任务。 |
| `specialist` | 二级指定 `claude` 或 `grok`。例如由 Codex 领队，只让 Claude 校对。 |
| `sequence` | 三级可选 `parallel`、`grok_first`、`claude_first`。第四级要求 `parallel`。前一步的结果会影响后一步时按顺序执行。 |

可选项默认 `auto`。建议基于中英文任务描述，可能误判。Codex 根据用户指示、授权范围、实际风险和依赖核对建议，必要时在提交前调整参数。规划不会授予联网、文件访问或额外付费权限。普通文字客户端无法获取原始来源时，应由主控提供获准分享的资料或说明证据不足。

如果目标是“先检索资料，然后写报告，最后独立复核，并独立计算预算”，预览会建议 `grok_first`，另在 `follow_up` 中列出 `independent_review` 和 `independent_calculation`。普通验证用 `verification`，其他独立工作用 `independent_work`。这些提示只在预览中出现，不写入账本，也不会自动创建任务。Codex 要对照原要求保留后续工作，在前两步完成后另行规划。同阶段的独立任务仍须并行。

- **先看规则是否命中**。顶层 `rule_matched` 只反映原始文字。比如“算一下 12 × 8”命中直接回答规则，而“未说明”返回 `false`。未命中且没有指定分工时，`direct` 和 `scope=none` 仅用于防止误派。Codex 要重新判断，必要时用明确的参数重新预览。即使原文未命中，显式选择仍然有效。不要把这个标记放进 `assignment`。
- **直接答**。确认适合直接回答后，不再查状态或派单。
- **单家或普通并行**。把其余范围传给 `collab_status` 的 `scope`，可选 `claude`、`grok` 或 `team`。省略时仍检查两家。按 `roles` 分别编写任务，只将 `assignment` 对象原样随 `collab_submit` 、`collab_submit_pair` 或文件任务的 `collab_develop` 传入。服务给每个成员加上自己的职责说明，不转发规划目标和另一份任务。
- **按顺序**。上例先用 `collab_submit` 提交给 Grok。用 `collab_result` 取回第一步，核对内容、证据和本机退出状态。确认采纳后，第二次 `collab_submit` 给 Claude，使用新的请求键和相同的 `assignment`，并传入 `after_key`（第一步请求键）和 `after_ref`（第一步最新的 `review_ref`）。自行选择已获准分享的内容写入第二份任务。系统不会把上一份回答自动转给下一家。

第一步未完成、拒答、截断或未确认退出时，不能推进依赖它的第二步。Codex 按[受限时的分工](#协作者受限时如何继续)继续独立工作。重复读取可能换发或撤销旧回执。第二步一经登记即消耗回执，即使客户端没有成功启动也不自动重发。需要在成稿后独立复核的，等成稿完成后再规划该阶段。回执只能核对交接条件，判断内容是否正确仍由 Codex 负责。

分工预览会区分已有资料、明确排除的动作和真正的后续任务。例如，“用附件里的搜索结果整理摘要，再核实来源”建议先由 Claude 整理，再由 Grok 核实。若在核验后还要求修复代码，预览可在 `follow_up` 中列出 `implementation`，提醒主控另外安排。自然语言预览有局限，仍需核对每一步的资料范围、执行人和先后次序。

同一家客户端的作业编号只能归属一个任务。若派单回执与原请求或找回的作业冲突，`reason=receipt_conflict` 会阻止新的验收及交接，即使先前已经取得尚未使用的回执。已经完成的决定会保留，发现冲突前发出的任务不能撤回。保留原账本，用原请求键查证。不要删除记录、强制释放占位或另换请求键重复派单。

Grok 新任务在启动前核对原任务内容、作业编号、客户端路径、模型、强度、配置目录、超时和本地并发设置。0.3.2 及更早的预约记录仅有任务文本摘要，新版保留原来的核对方式。摘要用于检查意外变化，不能防止有写权限的程序同时修改请求和账本。启动前若无法保存进度，本次任务停止，已经启动的客户端仍按原流程跟踪。

后台进程启动前会核对任务归属和请求内容。重复启动、记录损坏或无法确认进程身份时，可能继续显示 `submission_uncertain` 并保留占位。旧记录仍可按原编号查询。旧版缺少的身份字段无法由新版补证，请参照[验证记录](EVIDENCE.md)和[恢复步骤](#释放卡住的并发位)处理。

从 0.3.1 起，多次查询同一任务时，只有最后登记的查询能更新回执。若较早的查询迟到，或适配器返回的任务编号与原编号不符，可能收到 `poll_error=provider_state_inconsistent`。请核对原请求键，再读取原任务。不要另建任务。最新查询确实失败时，原有的未使用回执仍会失效。

客户端回答中有损坏的 UTF-8 字节时，只有能辨认出正文的部分才会保留为 `partial`，不能用于交接。原文中合法的“�”可以正常保留。升级前请等旧任务结束并取回结果，再让连接加载新版。避免不同版本同时操作同一账本，旧版可能无法识别新版记录的 `incomplete` 状态。

新请求的分工随原请求保留，查询使用 `collab_check` 或 `collab_snapshot`。不要用同一请求键更换组长、顺序或任务。旧请求不自动加上新职责，老客户端省略 `assignment` 时仍按原方式提交，无法自动获得分工和交接检查。升级时同步更新[规则模板](CODEX_GLOBAL_RULES.md)。

## 并行开发和完成通知

### 两份独立文件

先预览分工、确认分享范围和两家就绪。两份文件不依赖彼此的输出、且已有公开接口约定时，用 `collab_develop` 一次派单。它和普通双派共用请求键、占位和验收机制。请勿为同一工作再发 `collab_submit_pair`。下面是调用参数，实际使用时给新工作一个唯一的批次键。

```json
{
  "request_key": "build-demo-001",
  "assignment": {"tier": "team", "lead": "codex", "providers": ["claude", "grok"], "sequence": "parallel"},
  "independent": true,
  "claude_path": "src/add.py",
  "grok_path": "src/subtract.py",
  "claude_task": "写一个 Python 函数 add(a, b)，返回两个数的和。",
  "grok_task": "写一个 Python 函数 subtract(a, b)，返回 a 减 b。"
}
```

1. `collab_develop` 要求两家各自编写并检查一个文件，只返回文件内容。每家只收到自己的职责、任务和文件要求。每份任务连同追加说明和职责前缀最多 100,000 个 UTF-8 字节。相对路径最多 240 个字符，以 `/` 分隔。每段最多 127 个字符且不超过 255 个 UTF-8 字节。Windows 暂存和合并预览支持长路径，外部编辑器可能仍有限制。绝对路径、隐藏文件、父目录、大小写冲突和文件与目录同名等都会被拦截。
2. 保存批次键和 `members` 下的两份子请求键。批次用 `collab_snapshot` 查询。两家各自交付一段以 `<<<COLLAB_FILE_BEGIN>>>` 和 `<<<COLLAB_FILE_END>>>` 单独成行包围的非空文本，含标记的完整回复最多 32,000 字符。服务会给模型附上格式要求。
3. 分别用子请求键和供应商名调用 `collab_result`。确认完整成功、正常退出、可生成回执后，才尝试将文件放进数据目录下的 `dev/<任务编号>/<供应商>/`。检查每份 `file.ok`、`location` 和 `sha256`。文件格式无效时仍保留原回答。不要把截断、拒答或缺失文件当作成功交付。
4. 两份文件均准备好后，用 `collab_workspace` 和 `{"request_key":"build-demo-001"}`。服务核对回执、文件清单和摘要，返回 `location` 与 `files`。打开数据目录下的 `dev/<批次编号>/preview/` 查阅。文件被改过、混入额外文件或回执失效时，先核对原结果，不覆盖文件、不重新派发。
5. 主控检查差异、来源和实际证据，按[双家流程](#双家协作流程)决定是否采纳。预览不执行代码、不写项目、不操作 Git。要应用、测试或发布改动，先检查生成内容并遵守项目授权。涉及同一个文件或必须依赖另一份实现时，改用分步工作。

### 断开后继续运行

在首次 `install` 或原服务的 `serve` 参数里选择 `--background`，参见[安装说明](CODEX_SETUP.md#选择后台和提醒)。同样适用于单家和普通双家派单。一次正常返回的批次可能还有成员在交接，按原键补查即可。

| 逐家回执 | 可以做什么 |
| --- | --- |
| `execution=independent` | 已交接独立工作进程。所有依赖原连接的任务都已安全交接或结束后，可断开连接。 |
| 字段缺失、`attached` 或 `unconfirmed` | 保持连接，查原请求。不要根据 `queued` 推断交接成功。 |
| `worker_unavailable` 或 `worker_start_unconfirmed` | 检查本机执行条件与原记录。未知状态不重发。 |

断开前保存请求键，重连时保持相同的数据目录和客户端配置。保持电脑开机并登录。系统强制清理进程、注销、休眠、重启或客户端自身失败都可能中断工作。Windows 计划任务的最长运行时间为两小时，独立后台不提供重启后续跑。不要在任务运行时移动或升级代码。

### 收到提醒或补查进度

- 正常保存结果后，工作进程尝试把完成事件写入 `completion.sqlite3`，按作业去重。尚未启动的任务、旧任务、意外终止或记录失败的任务可能没有事件。
- 新提交的当前连接最多同时跟踪 24 次提交，每次最多 20 分钟。通过 MCP 日志 `notifications/message` 发送 `notice` 级别的消息，含供应商、状态和与本次回执对应的临时 `notice_id`。客户端可能隐藏日志。重放请求不会订阅第二次。
- 选择 `--desktop-notify` 后，Windows 工作进程还会请求静默提醒，只有供应商和状态。无需在任务里发送邮箱、Webhook 或其他联系方式。
- 漏看提醒或更换聊天后，给 `collab_wait` 传原键，例如 `{"request_key":"build-demo-001","after":0,"seconds":20}`。首次从 0 开始，下一次把上次的 `cursor` 作为 `after`。不同请求键分别保存游标。`seconds` 为 0–45 的整数，默认立即返回。此操作只读本机记录，不会新开客户端。
- `events` 含序号、供应商与状态。若为 `receipt_pending`，可先查已有回执的那一家的子请求键。等待到时或通知不可用不代表任务失败，也不代表请求未发出。用 `collab_result` 查原结果并核对证据，通知不会自动验收。
- 后台交接失败时，用原键查结果。若本机记录确认任务在工作进程领取前就已封存，结果会显示 `not_submitted` 和具体原因。即使已分配作业编号，系统也会停止等待该项通知。双家任务继续跟踪另一家。仍显示 `submission_uncertain` 时不要重发。

## 自动选一家、并行收结果

当使用者已分别允许 Claude 和 Grok 看同一道低风险核对题，两家都能胜任，只需要一份答案时，可以让 Codex 自动选一家。示例请求如下。

```json
{"provider":"auto","eligible_providers":["claude","grok"],"task":"核对 17 × 6 是否等于 102","request_key":"example-check-01"}
```

这是 `collab_submit` 的**真实派单**参数。每道新题先选唯一请求键，恢复时只查原键。只接受这四项。任务以“核对、检查、核算、比对、计算、校验”或 check / verify / compare / calculate 开头。工具按当前占用、同类任务近期耗时排序，要求能确认本地空位。模型和强度由原适配器决定，登录和额度以客户端实际检查为准。找不到可用成员、派单失败或回执不明时，不自动改派。指定角色、敏感材料、联网、写作、依赖交接、独立双审仍按原分工。主控应先核实两家的分享权限，不能靠文字识别代替这一步。

双家同时报告完成时，`collect_seconds` 的结果读取改为并行。等到首批通知后，读取阶段另给约 0.5 秒。慢的一家可能稍后才写完，先核对 `early_results`，对 `follow_original_only` 只按原编号取回。提示缺项时不能当已完成。至少有三条近期同类成功样本时，本地等待可参考中位耗时调整检查间隔，双家需要两边都有样本，原等待上限不变。

## 只补有变化的材料

- 同一项目、同一接收人、分享范围和分段关系未变，基线确实已验收，且每段能独立核对时，单独调用 `collab_status(review_pack=...)`。提供原 `baseline` 和 `scope`，将 `self_contained`、`accepted_same_scope` 均设为真。每个未变的非必读段可传 `{"id":"part2","sha256":"原 manifest.units.part2 的值"}`，保留原来的 `requires` 与 `mandatory`。改动段、依赖和必读段提供完整 `text`。同一段不能既带正文又带摘要。
- 返回 `needs_originals` 时，先按 `missing_ids` 补齐原文并重新预览。预览不存正文、不发给供应商、不代表验收。短材料或大量变化时，直接附原文可能更省。
- 授权范围相同且本次已有独立时间线证据时，可单独传 `collab_status(post_diff=...)`。当前清单传 `scope`、`author`、`cutoff_ms`、`current` 和两个真值 `same_scope_authorized`、`timeline_verified`。上次清单 `prior` 传同范围、同作者、当时的截止毫秒与 `rows`。两组记录都按帖子编号降序，每项为 `["十进制编号","UTF-8 全文的 SHA-256 小写十六进制值"]`，缺少全文指纹用 `null`。当前清单 30 项，旧清单 1 到 30 项。只可复用本地仍持有且核对一致的完整正文。按 `detail_batches` 每批最多补取 10 项，补齐后仍要逐条重读全部并验收。只有编号、摘要或搜索命中时不能认定已读。没有独立证据时走原流程。

单独查询 `collab_status(performance_only=true, history_days=7)`，在 `history.providers` 按成员看各阶段中位数和第 95 百分位。派单、排队、观察到运行至返回、取得结果、等待验收的时间可能重叠，`fetch` 只计最后成功读取，不能把各项相加当作总时长。时间取自本机观察，缺少状态则显示未知。正文大小按 UTF-8 字节统计，材料已算在输入内。客户端回报的输入、输出、推理和缓存 Token 各有样本数，缺失不填零，各项也不能直接相加。

## 等待与统计

通常直接派出，Codex 同时处理本机能完成的计算、草稿或验证。没有可并行的工作，且已获准读取两家回答时，才给新的一次 `collab_submit_pair` 加上 `collect_seconds`，例如 `5`。默认 0 立即返回派单回执，可选 1 到 30 的整数。时限只约束等通知的环节，启动和取回原文另计。旧连接不传新字段。

- `members` 是派单时的记录。若 `collection=received`，查看 `early_results` 中已通知的成员。仍须逐项核对原文、执行证据、状态、退出和截断，不能仅凭收到通知认定成功。
- `timed_out` 或 `unavailable` 时保留原回执。按原子任务键取回未到的结果。相同派单键只读原登记，不再次等待、发送或生成新的验收凭据。
- 已核实且独立的部分可以先交付。未完成的成员仍按原编号跟踪。依赖和正式验收要求不变。合并操作能减少额外取结果的调用次数，客户端仍决定是否审批。

只传 `{"performance_only":true}` 给 `collab_status`，可看当前进程从启动以来的汇总，不读历史任务或探测账号。无数据的分组省略。正常检查可用性仍按原 `scope` 调用。

| 字段 | 怎样理解 |
| --- | --- |
| `groups` | 派单、收取、接力、验收各组调用次数，调用异常或返回错误的次数，累计、平均、最长耗时（毫秒）。一次调用可以含多项工作，次数包含查询和重放。 |
| `adapter_calls` | 每家实际进入提交方法的次数、平均提交耗时和传入的任务文本 UTF-8 字节数。失败尝试也计入。无法由此推断供应商是否收到、计费或何时生成完毕。 |
| `calls_with_inline_results`、`early_stops` | 带出原结果的派单调用次数，以及讨论返回提前停止的次数。 |
| `inline_wait_ms`、`wait_timeouts` | 合并派单等通知的累计毫秒数，以及合并等待和普通等待返回超时的次数。合并等待已包含在派单总耗时中。 |
| `provider_tokens` | 缺少两家可统一核实的用量时返回 `null`。空值不能当作零。 |

上表是当前进程内的计数。服务重启后这部分从零开始。多条聊天若共享一个服务进程，会看到同一份汇总。

### 看最近几天的表现

给 `collab_status` 传 `{"performance_only":true,"history_days":7}`。查询范围 1 至 30 天，只读原账本，不查账号。省略天数就只看当前进程。刚升级时没有旧任务的统计，`history.providers` 可以为空。若返回 `unavailable`，本次读取失败，不能当成没有任务。

- `reservations` 按新登记的成员任务计数。只查结果、重放和重启不会增加次数。按原登记时刻选取时间段，终态分为返回、受限、失败和确认未提交。没有观察到终态的放在 `unresolved`。
- `median_observed_ms` 和 `mean_observed_ms` 从登记到首次观察到成功结果。晚查结果会拉长这个时间。成对任务从返回到记录复核的中位间隔见 `median_to_review_ms`。指标不含发起调用前的审批时间。
- 成功回答只有在官方记录能与原任务对应、通过客户端检查时才附带 `token_usage`。按字段查看 `reported_tokens` 和 `reported_samples`。例如只有一份返回输入量，另一份没有，输入量就只计一份。缺项是 `null`，不用输入、输出、缓存或推理数字拼凑账单。重复读不重复计量。
- 统计附表只保存任务标识的单向摘要、成员与分类、时间、任务字节数、结果类别和可核实的数字。摘要用于去重，不用于恢复任务。同一账本共用汇总，登记新任务时清理超过 30 天的统计。原任务和原回执按原规则保留。

### 先做有空的独立检查

常规状态检查可附 `work_kind`，可选 `general`、`check`、`research`、`writing` 或 `discussion`。例如 `{"scope":"team","work_kind":"check"}`。只在已授权、两家均能胜任时参考 `schedule.check_order`。优先考虑可用性和在途数，两家最近 7 天各有至少 3 项同类成功记录时，再按各自最近最多 20 项的耗时中位数比较。指定成员、固定顺序及独立双审优先。没有可用性证明时先核实。

新双家派单附 `collect_seconds` 时，遇到明确未提交或提交不明，不再等满时限。没有现成回复时返回 `peer_unavailable`。用 `ready_for_review` 找到可先核对的回复，`follow_original_only` 提示仍应沿用原键的成员。独立部分先做，原有任务不取消、不重发。

### 同一项目只复核改动

这是本机预览。单独给 `collab_status` 传以下参数，不会派单、存正文或自动验收。

```json
{"review_pack":{"scope":"sample-v1","units":[
  {"id":"rule","text":"单位是件。","mandatory":true},
  {"id":"count","text":"每小时处理 40 件。"},
  {"id":"estimate","text":"两小时处理 80 件。","requires":["count"]},
  {"id":"other","text":"独立的排班说明。"}
]}}
```

初次保存返回的 `review.manifest`。修改后仍传全部当前单元。仅当主控确认原版本已通过验收、目标和分享范围不变、每项都可单独复核时，在 `review_pack` 中加 `baseline`（上次的清单）、`accepted_same_scope:true` 和 `self_contained:true`。由主控核实清单归属，这两个声明不授予发送权限。

改动 `count` 后，`review.units` 中还保留依赖它的 `estimate` 和必需的 `rule`，可略去独立的 `other`。内容相同的较长段落按 `same_text_as` 引用本次资料内的第一份，保留来源编号。单元增删、排序或依赖变化会回到全量。预览 `unchanged` 不代表新任务已完成。要求逐字阅读全文、证据不完整或授权改变时，仍按原流程核对必要全文。

## 双家协作流程

两项工作互不依赖、两家都可用时，主控可以用以下流程。若第二项要用第一项的结果，仍须分步提交。

1. 调用 `collab_submit_pair`。每家只收到自己对应的任务，每份含职责说明最多 100,000 个 UTF-8 字节。下面是示例参数，实际新任务请换用唯一、不含私人信息的批次标识。

   ```json
   {
     "request_key": "example-check-001",
     "assignment": {"tier": "team", "lead": "codex", "providers": ["claude", "grok"], "sequence": "parallel"},
     "independent": true,
     "claude_task": "计算 13、21、8、5 的中位数，给出排序过程。",
     "grok_task": "独立计算 13、21、8、5 的中位数，给出排序过程。"
   }
   ```

2. 用批次标识调用 `collab_snapshot`。它只读本机已存状态，不向供应商查询，可能滞后。`pair_registered` 只表示已登记，须分开看 `members.claude` 和 `members.grok`。若派单回执丢失，仍查原批次，不要拆开补发。
3. 分别用成员的 `provider` 和子请求 `request_key` 调用 `collab_result`。从实际回答核对结果，示例排序为 5、8、13、21，中位数为 10.5。成功取得完整非空回答且确认本机客户端退出时，尚未结项的成员会返回 `review_ref`。重新读取后只用最新回执，读取失败时先查清原因。
4. 两家状态均已确定且至少采纳一份回答后，调用 `collab_review_and_finish`，传入批次 `request_key`、`claude_decision` 和 `grok_decision`。采纳填 `accepted`，同时传入对应的 `claude_ref` 或 `grok_ref`。不采纳填 `rejected` 并省略对应回执。两项决定一起保存，不能用另一家的回执，也不能把未确认的任务结项。

一家失败时可以先核实并使用另一家的结果。按[受限时的分工](#协作者受限时如何继续)说明实际参与者和核验缺口。批次的 `completed` 仅表示内容取舍已记录，各家原状态仍保留。它不证明两家都成功、模型与强度已核验或费用已确认。合并操作不改变宿主的权限设置，不能保证只弹一次审批。

### 请求错误码

工具拒绝请求时，先看 `structuredContent.error`。错误提示只使用固定文案，不回显任务、标识、路径或异常原文。

| 错误码 | 处理方法 |
| --- | --- |
| `input_too_large` / `request_key_too_long` | 每份新任务最多 100,000 个 UTF-8 字节，标识最多 200 个字符。 |
| `request_key_conflict` / `provider_mismatch` | 核对原请求内容及供应商，保留原记录。 |
| `pair_not_found` / `pair_unsettled` | 检查原账本和批次，等两家状态明确，不补发。 |
| `invalid_assignment` | 检查分工、参与者与顺序是否匹配。不能对直接答复派单。 |
| `sharing_restricted`、`provider_excluded`、`discussion_restricted` | 检查保密、接收人和讨论限制。禁止外发的内容留在本机。 |
| `writing`、`ordered_work`、`other` | 保留写作、原文核验和顺序依赖。若仅询问功能，直接解释。 |
| `invalid_chain` | 检查首项、顺序、授权和回执。只查询原键。 |
| `invalid_discussion` | 核对讨论阶段、主题、单行观点和许可。不得通过删掉回执或换键继续。 |
| `review_ref_invalid` / `review_ref_stale` | 核对采纳或交接所用的最新回执。若已消耗，只查原任务，不另发新单。 |
| `review_ineligible` / `review_conflict` | 检查成员是否成功、是否已经结项，不覆盖既有决定。 |
| `no_accepted_content` | 两份都不采纳时不能结项，不为结项勉强采纳。 |
| `invalid_paths`、`not_development` | 检查两条独立相对路径，预览请使用文件批次的原键。 |
| `invalid_arguments` | 检查工具名、必填字段及类型。 |

`collab_plan`、`collab_wait`、`collab_check` 和 `collab_snapshot` 标注为只读。`collab_status` 可能补记启动前的失败，`collab_result` 会更新状态并可能更换或撤销验收回执。`collab_mailbox` 的 `read` 不派单，仍可能更新原任务记录。`collab_workspace` 会在数据目录生成预览。实际审批由宿主控制。

## 状态与结果

| 状态 | 含义 | 后续操作 |
| --- | --- | --- |
| `not_submitted` | 本次尝试没有提交；仍须检查返回的原因与已有任务标识 | 不要据此猜测其他请求的状态 |
| `queued` / `running` | 工作已进入本地队列或正在处理 | 查询同一任务，不重复提交 |
| `submission_uncertain` | 无法确认提交或结果状态；可能仍在运行 | 继续查询原任务；不要换标识重发 |
| `succeeded` | 工具记录完整成功结果 | 检查回答及实际可核验的模型证据 |
| `incomplete` | 正文为空、编码损坏、输出截断或客户端报告了未识别的停止原因 | 保留可见部分，不作为完整答案验收 |
| `refused` | 客户端明确报告拒答 | 保留说明，不自动重发 |
| `failed` | 本地记录明确失败 | 报告原因，不把失败或部分内容当成功 |

## 结果与隐私

请为 `--data-dir` 选择本人的私有目录。Linux 和 macOS 建议目录权限 `0700`。新版以 `0600` 创建 SQLite 账本，拒绝其他用户可写的直接父目录，以及链接或不安全的账本和 SQLite 辅助文件。旧版 `0644` 账本在 `0755` 目录中会被拒绝。Windows 请单独核对目录访问权限。

将整个数据目录放在仓库外。`dev/` 暂存生成的文件和合并预览。`completion.sqlite3` 记录作业标识摘要、状态与序号，不保存任务或回答正文。请把预览和原回答都当成未经验证的输入。不要将本地任务目录、输出或登录文件加入 Git。

升级后如见 `unsafe_ledger_permissions`，请检查账本、同名的 `-wal`、`-shm`、`-journal` 文件及其直接父目录。共享请求账本 `requests.sqlite3` 未通过权限检查时，服务启动失败并在标准错误中显示此码。只有某一家的账本未通过时，另一家仍可启动，受影响一家的 `setup_issue` 会显示此码。

等所有任务结束并安全备份后，核对这些文件和目录的所有者和权限。Windows 用户应检查当前账户的访问权限。Linux 和 macOS 用户可将专用目录权限收紧为 `0700`、账本及辅助文件收紧为 `0600`。程序不会自动改变旧权限。不要删除账本或辅助文件。文件占用、共享冲突或 SQLite 仅报告无法打开数据库时，程序无法据此确定权限有问题。

服务和 `reconcile` 都先解析 `--data-dir` 指向的实际目录。对账时使用同一目录，核实链接目标未变化，不要把账本文件本身设为链接。

任务文本会发送给所选供应商；只发送使用者允许分享的信息。运行产生的本机状态、客户端会话及供应商结果可能包含敏感内容，不要上传到公开仓库。Grok 的任务暂存在本机请求文件中；进程启动或删除失败时可能残留，不能保证自动清除。请确保本机数据目录仅对合适的账户开放；目录保护依赖操作系统权限。程序不内置作者的账号、登录状态、个人目录、历史任务、写作风格或个人模型偏好。

模型和思考强度只有在供应商返回可核验的证据时才可称为已验证；否则如实显示未验证。失败、退出和重启后可能存在未确认任务，不能凭空当作成功或自动重复提交。

新的完整成功 Grok 任务会尝试只读取本任务对应的官方客户端会话摘要和用量记录。记录安全、完整且与所请求的模型和强度一致时，结果显示 `client_record_verified: true`、观察到的模型和强度；这是**适配器报告的客户端本地记录核对结果**，协调器不独立认证记录来源，也不是服务端签名，`verified` 和 `server_effort_verified` 仍为 `false`。答案先保存，证据稍后可通过查询同一个任务获得；缺少记录、权限不安全、路径不受支持或记录不一致时，不会伪造验证结果，也不自动重发。该功能不主动删除会话：官方客户端可能保留提示词、回答、路径及其他文件，应使用私有专用配置。

`mismatch` 表示客户端记录中的模型或强度与请求不一致；一次会话可能包含其他内部调用，它本身不能证明最终回答使用了哪个模型。当前客户端记录检查支持安全条件满足的 Windows 和 Linux；macOS、同步目录中的链接、无法确认权限或过长工作路径可能显示未验证。会话、任务和结果可能保存在本机配置及状态目录中，不要上传这些目录。

Claude 的结果可能包含 `model_usage_matches_requested`：`true` 表示本次官方客户端成功结果中的模型用量汇总只有一个模型，且与请求的模型名称严格一致；`null` 或缺少该字段表示证据不足或无法判定，并不表示模型不匹配。模型使用别名、用量中包含多个模型，或官方记录里的规范模型名与请求名称不一致时，会保守地不判为匹配。这是客户端报告的用量记录，可能包含该次调用的内部模型调用，并非服务端签名，也不单独证明最终回答的实际模型或思考强度。缺少思考强度的可靠证据时，`effort_verified` 和总体 `verified` 保持为 `false`。旧结果不会补造证据。

登录状态和模型结果解析会拒绝有重复键的 JSON；无法判定的请求不会自动重发。结果保存在用户自己的私有状态目录，程序依赖该目录的访问权限，并未提供防篡改认证。客户端默认使用不持久化会话的模式，不能据此保证官方客户端或系统不产生其他本机记录。

Windows 使用者可明确选择 `--claude-session-evidence`，让新任务尝试核对该任务的官方客户端会话记录。**启用时官方客户端可能在本机暂存完整的任务、回答及路径，也可能创建其他记录。** 程序只尝试清理本次绑定的会话文件，不保证其他记录、备份或异常中断后的残留被清除；启用前请使用仅供本工具使用的私有配置和工作目录，确认其 Windows 权限合适。预检不能确认目录安全时，该任务会在启动模型前停止；旧任务不受开关变化影响。此功能不应通过共享配置绕过使用者的选择。

启用此模式时必须通过 `--claude-model` 明确指定客户端支持的完整 `claude-*` 模型 ID，不能使用 `sonnet` 等简写；程序不会根据别名猜测模型。ID 格式合格也不代表该模型可用于当前账号或实际执行已获验证。

例如，首次安装时可将 `--claude-session-evidence` 加到本节的 `install` 命令中。当前实现要求 Claude 配置中已经存在该工作目录对应的私有会话目录；如果返回 `session_evidence_unavailable`，表示本机预检未通过，并不表示任务已经发送或供应商发生错误。不要为解除限制修改其他任务的目录或权限；可先在不启用该选项的情况下使用本工具。安装标记仍会阻止重复安装，现有连接需按前文谨慎处理。

会话结果只表示客户端记录是否与请求的模型和强度一致，并非服务端签名或对服务端实际推理强度的独立证明。字段缺失、记录不完整或无法核对时显示未知，不会根据启动参数或回答内容补造证据。不同客户端版本可能改变其记录格式；清理只表示对绑定文件发起删除请求，不保证擦除所有副本。

答案已保存但会话证据仍在处理时，结果可直接读取，证据状态显示 `pending`。可继续查询同一个任务；不要再次发送。若后台进程中断，`pending` 可能长期无法确认，主控仍可继续其他工作。

## 开发验证

运行 `python run_offline_tests.py` 可执行本机模拟测试，不会向供应商提交任务。Windows 的一次真实双家测试不覆盖跨平台运行、任务中断恢复或全部隐私清理场景。客户端版本与可用订阅可能变化，请参照 [Claude Code](https://code.claude.com/docs/en/overview) 和 [Grok Build](https://docs.grok.com/build/overview) 官方说明。

可在当前用户的 Windows 测试环境里单独验证调度权限。以下 PowerShell 命令只在本次启动的 Python 进程中开启一次性调度测试，会创建临时计划任务，使用临时目录和模拟客户端，不需要真实登录。

```powershell
python -B -c "import os,unittest; os.environ['AI_TEAM_TEST_WINDOWS_SCHEDULER']='1'; unittest.main(module='test_background_e2e', verbosity=2)"
```
