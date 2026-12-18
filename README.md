# Codex + Claude + Grok 本机协作 · 0.9.0 测试版

[![客户端离线测试](https://github.com/nisen0808-web/ai-collaboration-guide/actions/workflows/subscription-offline.yml/badge.svg?branch=main&event=push)](https://github.com/nisen0808-web/ai-collaboration-guide/actions/workflows/subscription-offline.yml)
[![API 示例离线测试](https://github.com/nisen0808-web/ai-collaboration-guide/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/nisen0808-web/ai-collaboration-guide/actions/workflows/ci.yml)

**[下载 0.9.0 测试版源码 ZIP](https://github.com/nisen0808-web/ai-collaboration-guide/archive/refs/tags/v0.9.0.zip)** · [同版安装指南](https://github.com/nisen0808-web/ai-collaboration-guide/blob/v0.9.0/subscription/CODEX_SETUP.md) · [版本源码](https://github.com/nisen0808-web/ai-collaboration-guide/tree/v0.9.0) · [验证范围](https://github.com/nisen0808-web/ai-collaboration-guide/blob/v0.9.0/subscription/EVIDENCE.md)

**0.9.0 测试版支持按实际负载安排独立工作，只复核有变化的资料。** 一家受阻时，Codex 可以先核对另一家已返回的内容。有分歧仍讨论两轮。观点措辞不同、论据完全相同时，主控核实结论和条件等价后可以省下第二轮。完整双审和必读原文仍按原要求执行。

**直接对 Codex 说**

> 把下面两组公开测试数据分别交给 Claude 和 Grok 独立核算。第一组是 12 × 8，第二组是 17 × 6。你先独立计算，哪组先返回就先对照，最后列明差异。允许读取这两份回复，不要重复派单。

> 只看这次连接的协作性能统计，不派任务。告诉我两家各尝试派了几次、平均派单耗时，以及有几次顺带拿到了结果。

> 查看最近 7 天两家各完成了多少项、通常等多久、多少份结果有官方用量。不要发新任务。

> 对这次改动，先按上次已验收的版本列出需要复核的部分，包含依赖和必要原文。先预览，不发送。

在[等待与统计](subscription/README.md#等待与统计)查看用法。新版保留最近 30 天的本机统计，可按字段查看实际回报的 Token 和样本数。缺项显示未知。升级先做[空闲检查](subscription/CODEX_SETUP.md#升级前检查)。

**忘了点批准，回原聊天说“继续”。** 例如，Grok 已交回核对结果，转给 Claude 的批准过期了。Codex 会[先按原编号查进度](subscription/RESUME.md)，保留已核实的结果，跳过受阻的转交，继续完成能独立做的部分。即使查不到记录，也不会自动重派。

需要加载同版服务和协作规则。审批由聊天客户端控制。“继续”只恢复进度，不能代替批准、消除弹窗或唤醒已停止的聊天。

**[三方信箱](subscription/MAILBOX.md)能自动选人、按授权接力并汇总回复。** 你可以直接在 Codex 里说

> 用信箱核对 5 盒、每盒 12 支一共多少支。Claude 和 Grok 都能看这道题，谁先答由你选。如果需要另一家接着算，允许转交数量原句，问平分给 4 组每组几支。最多两封，最后给我每家结论和总结果。

Codex 先问一家，核对回信和执行记录。确有必要且原授权允许时，自动把核准的一句和预定的下一问交给另一家。进度、各轮摘录和缺失项随回信返回。沿用原连接，无需再装服务。**不为汇总另派任务，客户端仍可能对实际发送要求审批。**

**完成通知暂时收不到时**，可以按原编号补查。原连接监听通知时，某个成员的账本暂时被占用，服务会在原有时限内再查，并继续接收另一家的通知。只重查回执，不重发任务。断开连接后不会在后台代为派单。

**[一家受限时继续工作](subscription/README.md#协作者受限时如何继续)。** Claude 或 Grok 忙碌、超时或回答不完整时，Codex 跳过受影响的步骤，继续核对另一家的结果。两家都不可用时，Codex 根据已有授权和能独立核实的资料完成可做的部分。无需仅因协作者缺席再次确认。

**[普通断线续接](subscription/RESUME.md)**。如果原任务安排 Grok 先读、Claude 后写，连接恢复后先查原单。只有原授权仍有效、内容已核实且没有第二步记录时，才可继续交接。Claude 已有回执就只跟踪原单。审批过期时按上面的规则处理。

**支持[自动接力和论据交换](subscription/DISCUSSION.md)。** 说“先核对这些数字，再让另一家检查结论”，Codex 可以把已核实的观点和最多三条获准的依据交给下一家，不用你复制回答。说“重大决策，要不要迁到云上，权衡利弊”，会建议第四级讨论，两家先独立判断，必要时再互相质疑一次。

**接收范围优先。** “只用公开数据”限制资料来源。“只交给 Claude”限制接收人。明确禁止外发时请保留原指令并在本机处理。工具会在派单前再检查实际文字，无法理解所有自然语言，Codex 仍须核对权限。客户端可能要求批准。

**可选核对最近 30 条公开帖。** 让 Codex 在 `collab_plan` 中启用 `recent_posts=true`，用你授权的来源按时间倒序每次最多取 10 条，满 30 条停止。公开版提供分页核对和先读后写的分工预览，默认不访问 X。见[操作示例和核验边界](subscription/RECENT_POSTS.md)。

**0.5.1 增加了模型版本检查，改进了两家的登录诊断。** Claude 在安装和派单前检查已知的模型版本要求，在部分出错场景复查登录状态。Grok 未登录却返回默认模型时，查询会拦下已知的未登录提示。遇到结果不明的请求请保留原任务，不自动重发。

从 0.5.0 起可以按任务选择专业角色和制作工具。例如说“做一段带字幕的动画短片”，Codex 会先检查本机资源。配置齐全时，Codex 负责剪辑与导出，Claude 关注画面和节奏，Grok 核对证据。实际制作由 Codex 在本机使用 GSAP 和 HyperFrames 完成。你可以随时指定角色、禁用工具或只要预览。

[三套可选资源的安装与实测](subscription/RESOURCES.md) · [5 秒动画示例](examples/media-demo/) · [并行开发、独立后台与通知](subscription/README.md#并行开发和完成通知)

**Windows 离线实测**共 995 项，969 项通过、26 项按环境跳过。8 封接力的中位耗时从 341.45 降至 326.11 毫秒。三方意见等价且完成核对的合成题，从 4 次派单降至 2 次，发送正文按 `o200k_base` 计数从 555 降至 257 个 Token。有分歧的题保持 4 次。采用模拟客户端，未测真实账号扣量、模型耗时或审批弹窗。[测试条件和完整结果](subscription/EVIDENCE.md)

自动分工预览不派单。真实发送会使用对应账号的额度。信箱默认最多发两次，完整两轮讨论最多四次。

复现本版请使用上面的 ZIP 或检出 `v0.9.0`。上方徽章跟踪 `main`，后续提交可能与测试版不同。

把仓库链接和下面的[配置说明](#直接交给你的-codex)发给你电脑上的 Codex。配置完成后，你只需说明想拿到什么结果。**按任务选组长、自动分工。** 小事直接答，需要一项专长就找一家，复杂项目再让三家配合。

例如，“翻译安装说明”可以由 Claude 领队，“开发一个翻译软件”由 Codex 领队，“比对多个公开来源”由 Grok 领队。组长提出方案、分工和验收标准。Codex 始终负责在本机操作、实际派单、核对结果和最终交付。

**推荐从官方客户端登录开始。** 使用你自己的 Claude Code 和 Grok Build，无需为本工具生成 API 密钥。三家账号的额度相互独立，实际费用以各家账单为准。此前使用模拟客户端在 Windows 上测试了断线、重连、取回两份文件和防重复派单。真实账号和桌面审批体验需在自己的环境中验证。见[验证记录](subscription/EVIDENCE.md)。

**Windows 默认仍需等结果取回再退出 Codex。** 启用 `--background` 后，先确认每个在途成员都返回 `execution=independent`，再断开连接。重开后只查原请求。出现 `provider_busy` 时先[核对占位](subscription/README.md#释放卡住的并发位)，不要重发或删账本。

## 直接交给你的 Codex

把下面整段复制到能访问本机终端的 Codex。你只需按提示完成官方登录、选择模型和规则范围，并决定是否发送测试题。已经装过的用户请先看[升级与停用](#升级与停用)。

```text
请在这台电脑上帮我配置 Codex、Claude 和 Grok 协作。
仓库 https://github.com/nisen0808-web/ai-collaboration-guide

请使用固定标签 v0.9.0 的完整源码和同版指南，先读仓库的 AGENTS.md 和 subscription/CODEX_SETUP.md，按官方客户端路线操作。
先检查已有协作服务、在途任务和规则。如已有服务，先核对版本，不要重复注册。
将完整源码放在我同意长期保留的目录，不要覆盖正在使用的版本。
缺少软件时，请从官方渠道指导我安装。
如果这台电脑依赖代理，请检查 Codex 启动的服务能否收到所需变量。配置里只列变量名，不显示变量值。
请指导我在自己的终端登录，别向我索要密钥、验证码或登录截图，不要切换到付费 API。
让我选择模型和思考强度。默认只在当前项目配置自动分工，只有我明确要求时才改全局规则。
按 subscription/RESOURCES.md 检查并配置 Agency Agents、HyperFrames 和 GSAP。先说明下载内容，在我同意的独立目录安装，在同一次注册中传入 --resources-dir。已有连接按升级流程处理。
用“制作带中文字幕的动画视频”预览自动分工。告诉我识别到的职责、工具和缺项。先用仓库样例验证本机渲染，不把我的文件或账号资料发给别人。
让我分别选择是否启用独立后台、Windows 静默提醒。并行开发只生成预览，未经许可不要应用或运行生成的代码。
派单前分别核对允许 Claude 和 Grok 看到的内容。高风险任务不扩大授权，范围不清的资料先留在本机。
保留原设置。经我确认后配置连接，合并新版通用规则，启用动态领队、四级分工和受限时继续工作。
确认原连接里有 collab_mailbox 和 auto_select、relay_messages 两个参数。信箱只用于获准的短消息往来，未指名时在获准成员中选人。按授权预设下一问，核对回信和证据后再自动转交，汇总各轮结果和缺口。不额外注册服务，不改审批设置，不为检查安装而发信。
若一家受限，继续其他已授权且能独立完成的部分。保留前置核验要求，交付时说明实际参与者和缺口。
先用“评估大型项目架构方案的取舍”预览第四级。实际讨论时只接力获准分享的观点，最多两轮。
先只预览几种任务的分工，不发送给供应商。我同意真实测试后，再在新聊天里用同一道合成题各测一次。
告诉我两家各自返回了什么、哪些证据可核对、哪些没完成。遇到超时或提交不明不要重发。
```

**给收到链接的 Codex**　先读[仓库指引](AGENTS.md)和[首次配置指南](subscription/CODEX_SETUP.md)。用户只发了链接、没说明用途时，先确认是否要安装。链接本身不会改变电脑设置。

[首次配置](#首次配置) · [验证是否跑通](#验证是否跑通) · [日常用法](#日常用法) · [常见问题](#常见问题) · [可选的 API 示例](docs/API.md)

## 首次配置

下面的步骤也可以手动完成。Codex 已经做过的部分不用重复。

### 第一步：检查已有服务

让 Codex 在本机检查 `codex mcp list`、服务启动命令、在途任务和生效的 `AGENTS.md` 或 `AGENTS.override.md`。无需把完整配置贴到聊天。

安装器只按名称识别 `ai_team` 和 `ai_team_` 开头的服务。其他名字的旧协作服务可能仍在接单。先决定保留、停用还是替换，确保同一任务只有一个派单入口。旧任务运行期间不要停服务、覆盖源码或改用另一本账本。

### 第二步：准备环境

| 需要什么 | 如何检查 |
| --- | --- |
| Windows 或 Linux | 目前在这两个平台做开发验证。macOS 尚无受支持的卡槽恢复流程，暂不建议安装为长期服务。 |
| [Python 3.11 或更高版本](https://devguide.python.org/versions/) | 先执行 `python --version`，确认有版本号输出。只用标准库，Python 3.10 已结束维护。 |
| [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) | 用 `codex --version` 确认命令可用。安装器会调用它注册本机协作服务（MCP）。 |
| [Claude Code](https://code.claude.com/docs/en/quickstart) 和 [Grok Build](https://docs.grok.com/build/overview) | 需要本人可用的两个账号和官方命令行客户端。先用 `claude --version` 确认 Claude Code 至少为 **2.1.285**。 |

Windows 上如果 `python` 没有输出或打开了应用商店，请用真实解释器的完整路径。在 PowerShell 中先试 `& "实际路径\python.exe" --version`，后面的 `python` 也换成同一个启动器。Linux 上可用 `python3`，同样先核对版本。

将完整仓库放到能长期保留的目录。打开仓库根目录的终端，执行下面的命令。此后安装和排查命令都在 `subscription` 目录运行。

```sh
cd subscription
python -B ai_team.py setup-check
python -B ai_team.py check-claude
```

`setup-check` 只做本机初查。确认 `python_supported` 和 `clients_found` 下的 `codex`、`claude`、`grok` 都为 `true`。

`check-claude` 在临时目录检查版本和启动选项，`issue` 为 `null` 才通过。选好模型后，带上与安装时一致的 `--claude-model` 和客户端路径再检查。部分模型要求更高版本，请看输出中的 `minimum` 和[排查说明](subscription/README.md#claude-启动检查)。两条检查都不登录、不发题，也不验证账号额度。

### 第三步：本人登录并选模型

**先核对登录来源。** 常规 Claude Code 会依次优先考虑已启用的云平台凭据、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`apiKeyHelper`、`CLAUDE_CODE_OAUTH_TOKEN`、显式 `ANTHROPIC_PROFILE` 或联合身份凭据，之后才是 `/login` 的订阅登录。未显式指定的本地 `ant` 配置优先级更低。适配器限制子进程环境并在每次发题前核对订阅状态，托管设置仍可能影响实际计费。只在本机核对，别粘贴配置或凭据。详见 [Claude Code 认证顺序](https://code.claude.com/docs/en/authentication#authentication-precedence)。

请自己打开一个不会把输入和输出回传到聊天的终端，在仓库的 `subscription` 目录逐条执行。完成一家再进行下一家。**验证码只在官方页面和对应客户端之间传递，不要发给 Codex。**

```sh
python ai_team.py login claude
python ai_team.py login grok
python ai_team.py models grok
```

默认使用独立配置，日常客户端已经登录也可能需要再验证一次。最后一条命令用相同配置查询 Grok 模型，不发送任务。正常时每行只显示一个识别出的模型 ID。若看到 `No usable model list`，先核对专用配置的登录和客户端版本。确认列表里有你要用的模型后再安装。Claude 的模型也由你根据账号选择。

### 第四步：注册连接并设置使用范围

**想用三套资源，先完成[资源安装](subscription/RESOURCES.md)，再注册一次。** 基础协作可跳过此步骤。资源放在源码和账号目录之外。注册时，在下面同一条命令中追加 `--resources-dir "<资源目录的绝对路径>"`。已经注册过请看[升级与停用](#升级与停用)。

**首次安装需要两个客户端。** 找不到任一家时，安装会在写标记和注册服务之前停止。请安装缺少的客户端或指定可执行文件路径，再用同一组客户端路径做 `setup-check`。请看 `clients_found` 的各项值，命令正常退出也可能有缺项。如果之前尝试过安装，先看[安装失败后如何恢复](subscription/CODEX_SETUP.md#安装失败后如何恢复)。安装后仍可按任务只派给一家。

首次安装前，将下面引号内的占位文字（包括尖括号）换成账号实际支持的 Grok 模型名。示例使用默认路径，Claude 默认别名为 `sonnet`，两家的默认思考强度均为 `medium`。

```sh
python ai_team.py install --grok-model "<Grok 模型 ID>"
```

<details>
<summary>想自选模型、思考强度、后台、提醒、等待时间或配置目录？</summary>

在上面同一条安装命令中追加所需选项。不要为调整参数重复运行安装命令。

同时开启独立后台和 Windows 桌面提醒可追加 `--background --desktop-notify`。两项可分别选择。已安装请按[升级与停用](#升级与停用)调整原连接。详见[启用方式和系统要求](subscription/CODEX_SETUP.md#选择后台和提醒)。

| 选项 | 用法 |
| --- | --- |
| `--claude-model`、`--grok-model` | Claude 可选模型名或别名。新安装必须指定 Grok 模型。 |
| `--claude-effort`、`--grok-effort` | 默认均为 `medium`。Claude 可填 `low`、`medium`、`high`、`xhigh`、`max`。Grok 还可填 `none`、`minimal`。以账号和模型支持的档位为准，例如 [Grok 4.7](https://docs.grok.com/build/agents-window/models/grok-4-7) 只列 `low` 到 `xhigh` 四档。 |
| `--background` | 新任务请求独立运行。Windows 使用当前用户的一次性计划任务。 |
| `--desktop-notify` | 在 Windows 请求静默提醒，只显示协作者和状态。 |
| `--timeout` | 默认 600 秒，可设 30–900 秒。达到等待阈值后，原任务仍可能在运行。 |
| `--data-dir`、`--claude-profile`、`--grok-profile` | 选择私有数据目录或明确指定的客户端配置。不要复制登录文件。 |
| `--claude-cli`、`--grok-cli`、`--codex-cli`、`--python-cli` | 找不到命令或默认解释器路径不稳定时，指定相应的可执行文件。 |

使用自定义路径时，从登录、查询到安装和排查，相关参数都应指向同一组绝对路径。登录终端与 Codex 应使用同一个系统账号。详见[配置参数与安装保护](subscription/CODEX_SETUP.md#3-选择模型并接入-codex)。

</details>

安装完成后，按 Codex 提示加载名称以 `ai_team_` 开头的连接。**注册连接和设置默认协作是两步。** `install` 不会自动改写你的指令文件。让 Codex 根据你的选择合并[通用规则模板](subscription/CODEX_GLOBAL_RULES.md)，保留已有内容。

- **推荐先在当前项目启用。** 只合并到项目实际生效的指令文件。连接注册在当前 Codex 配置下，其他项目也可能看到工具。项目级规则只限定默认分工范围。
- 只有你明确选择在**本机后续项目和聊天中默认协作**时，先检查 Codex 用户目录中的 `AGENTS.override.md` 和 `AGENTS.md`，再合并到生效的文件。项目规则仍可能改变行为。[Codex 指令加载顺序](https://learn.chatgpt.com/docs/agent-configuration/agents-md)

## 验证是否跑通

**先只看分工。** 在已加载新连接的聊天里说“请只用 collab_plan 分别预览翻译安装说明、核对官网版本号、开发翻译软件、先查证再写报告。不要派单。”应依次看到 Claude 单家、Grok 单家、Codex 领队并行协作、Claude 领队且 Grok 先做。预览不会调用两家客户端，`dispatched: false` 表示还没发送。

在选定范围内开一个新的本机 Codex 聊天。若配置时已经测过，请直接查看那次结果。以下是真实测试，会使用两个账号的额度。

> 请先检查协作工具和登录状态，再自己计算，并让 Claude 和 Grok 分别独立算出 13、21、8、5 的中位数。每家只发一次，不提供参考答案。分别取回原回答，核对后告诉我三方结果、能验证的模型信息和未完成项。

请核对两份原回答后再合并验收。分开记录派单、取回结果和验收时实际看到的审批卡，没观察到界面就写“未验证审批体验”。

排序后是 5、8、13、21，中位数为 **10.5**。还要看 Codex 能否提供以下记录。

1. 新聊天能列出**协作工具**，并能查看两家的配置状态。
2. Claude 和 Grok **各有一条原任务记录和一份完整回答**。只返回一家，就说明另一家缺席的原因。仅显示已登录、排队或运行中都不算完成。
3. Codex 能分别说明**模型和思考强度的证据**。客户端记录匹配不代表服务端独立认证，缺少证据时标为未验证。见[结果与隐私](subscription/README.md#结果与隐私)。

## 日常用法

### 让两家通过信箱接着聊

> 用协作信箱问 Claude，5 盒铅笔，每盒 12 支，一共多少支？允许你核对后把数量原句转给 Grok，请它算平分给 4 组，每组能分几支。最多发两次，最后在这里告诉我结果。

如果 Claude 在回复首行写了 `TO: grok`，Codex 会先核对答复、执行记录和分享范围。符合条件才把数量原句和新问题交给 Grok。没有有效的收件人建议就停止转发，Codex 仍可自行算完并说明谁实际参与。例题的结果是 60 支，每组 15 支。

信箱适合短消息往来。需要独立复核、按原文写稿或两轮讨论时，仍用相应流程。[查看信箱示例、次数上限和中断恢复](subscription/MAILBOX.md)

### 直接说明你想要的结果

| 你可以这样说 | 预期分工与工具 |
| --- | --- |
| “审查这个 PR 的并发问题” | 从 Agency Agents 中选择架构、代码审查和验收角色，不启动媒体工具 |
| “给网页加滚动视差，照顾减少动态效果的用户” | 前端实现、视觉叙事、无障碍检查，选用 GSAP |
| “做一个 5 秒动画短片，配中文字幕” | 剪辑、视觉叙事、证据核对，GSAP 编排动画，HyperFrames 导出视频 |
| “只给现有视频加字幕” | 检查断行、时点和可读性，不默认重做动画 |
| “解释一下 GSAP 是什么” | Codex 直接回答 |

以上是资源齐全时的建议。当前覆盖 9 类任务和 13 个专业角色。角色来自固定映射，工具只由本机 Codex 在权限范围内使用。想先看建议，可以对 Codex 说“只调用 `collab_plan`，把 `objective` 设为‘制作带中文字幕的动画视频’，不要派单”。预览不会启动客户端或发送资料。要排除工具，把“不要用 HyperFrames 和 GSAP”等限制写进目标。

### 让两家各写一个文件

可以把下面这句话直接发给配置好的 Codex。

> 为一个小型 Python 库并行生成两个独立文件。请 Claude 写 `src/add.py` 实现 add(a, b)，请 Grok 写 `src/subtract.py` 实现 subtract(a, b)。使用 collab_develop，只派一次。完成后取回两份原回答，合并预览，给我看差异和建议测试。先别改项目，也别运行生成的代码。

- **并行开发**适合两个互不依赖的文本文件。文件保存在专用数据目录，工具不会替你改仓库、建分支或提交代码。需要先看第一份结果才能做第二份时，仍按顺序分工。
- **独立后台**启用后，先保存批次请求键。确认两家都已独立接手，再关闭原连接。重开后告诉 Codex “按原批次键查进度，取回原结果，不要重新派单”。关机、注销或系统结束进程后不保证继续。
- **完成通知**默认写入本机记录，并尝试告知当前 MCP 客户端。部分客户端不展示日志通知。Windows 可另开静默提醒。错过提醒可按原请求键补查。

[完整参数、回执和恢复例子](subscription/README.md#并行开发和完成通知)

### 四级协作和动态领队

设置完成后，直接说要做什么。Codex 根据你的要求、风险和前后依赖安排工作。你也可以指定“这次让 Claude 领队”“只让 Grok 核对”或“只在本机完成”。

| 层级 | 适用任务 | 自动分工 |
| --- | --- | --- |
| 一级 · 直接完成 | 简单问题、计算、短句翻译 | Codex 直接答，不查询协作者状态，不派单。 |
| 二级 · 一家协助 | 整理或翻译已有材料、核对单个公开来源 | 材料整理优先 Claude，来源比对优先 Grok。只查所选一家，Codex 核对结果。 |
| 三级 · 三家协作 | 编程与代码审查、文章和周报写作、多源研究、复杂交付、独立复核 | 按主要成果选组长。两项互不依赖就并行，需要前一份结果就分步执行。 |
| 四级 · 多轮讨论 | 有明显取舍的重大决策、结论冲突的复杂研究，或明确要求三方辩论 | 第一轮独立分析。第二轮核对对方观点与 Codex 的判断，最后由 Codex 说明分歧、证据和建议。 |

想先看分工，可以说“仅调用 `collab_plan`，把 `objective` 设为‘评估大型项目架构方案的取舍’”。返回顶层 `tier: 4` 和 `discussion` 表示建议讨论，预览不会发题。希望各自独立回答时，直接说“这次只做独立分析，不转发观点”。[查看两轮接力流程和限制](subscription/DISCUSSION.md)

例如，“先核实来源，再写报告，最后独立复核”由 Claude 领队。Grok 先核对获准分享的材料，Codex 确认结果后再交给 Claude 起草。预览把成稿后的独立复核列在 `follow_up`，由 Codex 在成稿后单独安排。常规分步任务由 Codex 筛选材料。有序文本接力只传通过核验的结构化摘录。四级讨论还会给两家原题和 Codex 的判断。写作、原文阅读、指定顺序和独立复核仍按原流程执行。

| 你说的话 | 默认分工建议 |
| --- | --- |
| “帮我写这周的周报”“写一篇关于开源软件的长推” | Claude 领队，三家协作。若需先查资料，请说清先后顺序。 |
| “review this PR”“这个 PR 帮我审查一下”“看看仓库有什么要更新” | Codex 领队，三家协作。 |
| “翻译 PR 描述”“整理已有周报” | 由 Claude 协助。 |
| “怎么写周报” | Codex 直接答。 |

**没识别出任务时**，`collab_plan` 会返回 `rule_matched: false`。自动预览此时不会派单。Codex 需结合上下文重新判断，必要时明确指定分工再预览。这个标记只表示原始文字是否命中规则，不改变你明确指定的分工。

分工建议来自本地中英文规则，Codex 负责结合上下文纠正。选为组长不会增加账号权限或开放联网功能。公开版客户端接收文字任务，资料获取、执行代码和实际验证由 Codex 在授权范围内负责。只把允许分享的内容分别交给对应成员，不能把分工建议当成已经执行。详见[分工与分步派单](subscription/README.md#自动分工)。

| 场景 | 可以这样交代 Codex |
| --- | --- |
| 代码复核 | “先跑项目测试。把允许分享的改动分别给 Claude 查边界条件、给 Grok 找反例。你复现问题后再改。” |
| 核对计算 | “你和另外两家独立计算这组数，列出分歧，检查分母和单位，最后给出可复算的步骤。” |
| 有先后顺序 | “先让 Claude 根据这段材料列出假设，你核对后再让 Grok 检查假设是否成立。” |
| 只查进度 | “查看刚才那批任务，告诉我哪家已完成，只查原记录，不重新发送。” |

### 一家受限时怎么继续

例如，两家分别检查同一份计算，Claude 忙碌而 Grok 已返回。Codex 可以立即复算、核对 Grok 的依据并交付，说明还缺 Claude 的独立检查。不会把 Claude 的任务转给 Grok。

| 发生了什么 | 后续处理 |
| --- | --- |
| 派单前已知一家不可用 | 普通并行工作尚未提交、且允许单独完成时，只派另一家原本负责的部分。 |
| 派单后超时或一方没回执 | 用原任务编号取回另一家的结果。状态不明的只查原单，不换编号重发。 |
| 下一步依赖缺失的结果 | 保留前置核验，不转发未通过的内容。Codex 继续处理不依赖该结果的部分。 |
| 要求两家都通过才交付 | 保留这个条件，明确说明哪一项还没通过。 |

已有用户需在原先选定的范围内更新[协作规则](subscription/CODEX_GLOBAL_RULES.md)，并在空闲时加载新版连接。服务返回各成员状态，由当前聊天里的 Codex 继续执行。工具审批、材料分享范围和账号设置保持不变。详情见[分工与查单方法](subscription/README.md#协作者受限时如何继续)。根目录的付费 API 示例仍要求两家配置都通过检查。

### 新版如何减少重复操作

**分工示例**　“修复无法再搜索的工具”由 Codex 牵头处理代码。“翻译文档，但不需要搜索”会建议只请 Claude 翻译。分工预览不发送任务，派单前仍需核对你的实际要求。

如果派单回执和找回的作业编号互相矛盾，中枢会标记 `receipt_conflict`，停止用这份回答做新的验收或交接。保留原请求键，用 `collab_check` 查看记录，核对原客户端的作业。不要另建请求重复发送。

Claude 保存答案前会核对进程归属。Grok 启动前会核对新任务的模型、强度及其他启动设置，无法保存派单状态时停止。升级前先等旧任务结束并取回结果。[验证记录](subscription/EVIDENCE.md)说明了离线测试和旧任务兼容性。

本仓库的 MCP 服务从 0.2.0 版起，能用一次调用给两家分别派单，也能用一次调用记录两家的验收决定并结项。**审批次数由客户端决定**，无法保证点一次“始终允许”就覆盖所有工具或新聊天。

| 工具 | 主控何时用 |
| --- | --- |
| `collab_plan` | 只在本地生成组长、参与者、职责和顺序。 |
| `collab_status` | 按范围检查本机占用与分工顺序。单传 `review_pack` 预览复核范围。传 `performance_only=true` 查看当前进程，另加 `history_days=7` 查看近 7 天记录。 |
| `collab_mailbox` | 按任务选择首位收件人，核对后按计划接力，随回信查看进度、原句摘录和最终回复。每次最多联系一家。 |
| `collab_chain` | 两步文字任务已确定顺序和问题时，先发第一项，核对后再按原计划交接。 |
| `collab_discuss` | 第四级用同一请求键开启讨论，再按需核验接力。每轮各派两家一次，不叠加普通双家派单。 |
| `collab_submit_pair` | 两项独立任务带上同一份分工并行提交。可选 `collect_seconds` 等首份结果。各自只收到自己的职责和任务，每份含职责最多 100,000 个 UTF-8 字节。 |
| `collab_develop` | 并行生成两个独立文本文件。该调用已经派单，同批不用再调 `collab_submit_pair`。 |
| `collab_wait` | 只读本机完成记录，单次最多等 45 秒。批次缺回执时，先看 `partial_events`，批次游标保持不变。 |
| `collab_resume` | 在原聊天按原键恢复先读后写任务，核实前序结果和授权后才继续。 |
| `collab_workspace` | 取回两份完整原结果后，校验文件并合并预览。 |
| `collab_submit` | 单家工作或按顺序分步提交。带分工的第二步需要上一步核对后的回执。 |
| `collab_snapshot`、`collab_check` | 前者默认查看批次，审批过期时也可按原键找回单家或接力进度。后者查看单个请求的已存状态。两者都可能滞后。 |
| `collab_result` | 按供应商和子请求标识取回原任务的最新结果，不重新派单。 |
| `collab_review_and_finish` | 两项任务都有明确的最终状态，且核对后至少采纳一份回答时，凭最新回执合并记录两项决定。原失败状态仍保留。 |

在同一本账本中，重复提交同一标识和相同内容只返回已有记录。提交情况不明时，只查原批次，不要换标识重投，也不要拆成单家补发。参数示例和回执用法见[双家协作流程](subscription/README.md#双家协作流程)。

## 常见问题

| 现象 | 怎么处理 |
| --- | --- |
| 新聊天没调用两家 | 先看任务层级。一级直接答、二级只用一家。若三级或四级协作未生效，检查连接版本、已加载的规则、项目覆盖文件和可用状态。其他设备不会仅靠链接获得本机权限。 |
| 终端能登录，Codex 中连不上 | 若网络依赖代理，按[代理设置](subscription/CODEX_SETUP.md#代理设置)检查服务的 `env_vars`。登录成功不能证明后台进程也收到了代理变量。 |
| 查进度也弹审批 | 查已存状态用 `collab_check` 或 `collab_snapshot`。取最新回答用 `collab_result`，它会更新本机记录。宿主决定是否提示。 |
| 提示 “That approval request is no longer active” | 回到原聊天说“继续”。让 Codex [只查原记录](subscription/RESUME.md)，不要把任务粘到新聊天重发。 |
| 一家卡住、限流或登录失败 | 继续完成能做的部分，保留另一家的结果，标出缺席方。`submission_uncertain` 表示仍无法确认，不代表请求没发出去。 |
| 客户端已退出，但回答为空、被截断或拒答 | 查看原请求的 `collab_result`。保留能读到的内容，`incomplete` 和 `refused` 都不能作为完整答案验收。不要自动重发。 |
| 升级后出现 `unsafe_ledger_permissions` | 先等任务结束，备份并检查[旧账本及目录权限](subscription/README.md#结果与隐私)。保留原账本和辅助文件。 |
| 持续显示 `provider_busy` | 在 `subscription` 运行 `python ai_team.py reconcile claude` 或 `python ai_team.py reconcile grok` 查看本地占位。按[恢复说明](subscription/README.md#释放卡住的并发位)核对，不要删账本或强行释放。 |
| Grok 因技能或扩展停下 | 先看 `inspection_reason`。仅在确认配置独占并获得授权后处理相关技能，不改日常共享配置。 |
| 安装提示已经尝试过 | 按[恢复流程](subscription/CODEX_SETUP.md#安装失败后如何恢复)核对注册和两处标记。不要自动删除或反复执行 `install`。 |

## 升级与停用

- **从 0.4.x 或 0.5.x 升级**。等任务结束，保留原服务名和数据目录，把原启动命令指向新版 `subscription/ai_team.py`。如需新增资源，在原 `serve` 参数中增加 `--resources-dir` 和目录绝对路径，合并[通用规则](subscription/CODEX_GLOBAL_RULES.md)并重新加载。用 `collab_plan` 查看 `resource_plan`。不要重新派发旧任务，也不要为此再注册一套服务。

- **确认版本**。连接初始化回执中的 `serverInfo.version` 应显示 `0.9.0`。本服务列出 15 个工具，包括 `collab_mailbox`、`collab_resume`、`collab_chain` 和 `collab_discuss`。在原先选择的范围内合并[新版规则](subscription/CODEX_GLOBAL_RULES.md)，保留自己的设置。旧请求继续按原标识查询，不必重新注册或重发。
- **升级前**，先在独立目录检查新版。等在途任务安全结束，备份现有配置，核对服务指向的代码、模型参数、数据目录与规则，再更新原连接并重载。保留原账本，避免两套服务同时派单。
- **停用前**，等在途任务结束。只移除自己选择添加的协作规则，再在 Codex 中停用对应的 MCP 连接。保留其他服务和指令。注册仍指向源码目录时不要直接删除目录。[Codex MCP 管理](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

## 隐私与本机记录

请将数据目录放在代码库外、只允许本人访问的位置。`dev/` 下的文件预览含生成内容，`completion.sqlite3` 保存作业标识的摘要、状态和序号。不要把这些文件提交到 Git。

只发送必要且获准分享的内容。不要把密码、密钥、验证码、完整聊天记录、客户端配置或账本上传到仓库。主账本不保存任务和回答正文，但供应商适配器和官方客户端可能在本机留存这些内容。Windows 下的 Claude 会话核验为可选项，启用前请看[记录范围与清理限制](subscription/README.md#结果与隐私)。

## 可选的 API 示例

只想用脚本并行询问两家时，根目录的 [collaborate.py](collaborate.py) 提供独立示例。它需要两家 API 凭据，可能产生按量费用，没有美元硬上限。使用官方客户端协作时无需运行它。详见[密钥、输入、计费和输出示例](docs/API.md)。

长任务请用 `--task-file task.txt` 读取 UTF-8 原文。终端可能在脚本读到之前就截断一行，脚本会拒绝疑似截断的交互输入。文件或管道中含空字符（NUL）时，两家均不发送。请核对原文并重新保存为 UTF-8。返回的文本块损坏或消息明确来自非助手角色时，即使接口报告完成，也不会算作完整回答。保留下来的有效片段仍需人工核对。

**旧脚本用户请留意费用变化。** Claude 的 API 默认输出上限由 512 提高到 **4096**，思考也占用这部分额度，可能产生更高费用。Grok 默认仍为 512 个可见输出 token，推理另计。可分别用 `--claude-max-tokens` 和 `--grok-max-tokens` 设置，或用 `--max-tokens 512` 保留两家原来的上限。这些选项仅影响 API 示例。

## 离线验证与许可

在仓库根目录运行以下命令。它们不向供应商派单。

```sh
python subscription/run_offline_tests.py
python -m unittest -v test_collaborate test_preflight test_api test_errors test_interrupt test_windows_keyboard_interrupt
```

首页徽章反映离线测试。两套工作流都覆盖 Ubuntu 的 Python 3.11–3.15 和 Windows 的 3.11、3.12、3.15。早期版本在 Windows 上分别完成过真实的 Claude 和 Grok 简短任务。新版双家批次流程目前有模拟测试覆盖，未完成真实账号下的全流程与审批次数验证。详见[验证记录](subscription/EVIDENCE.md)和 [Windows 键盘中断测试](docs/WINDOWS_KEYBOARD_TEST.md)。

代码按 [MIT 许可证](LICENSE) 发布。
