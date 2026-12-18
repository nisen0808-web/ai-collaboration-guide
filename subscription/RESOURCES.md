# 给协作工具安装角色库和动画工具

你可以把[首页配置说明](../README.md#直接交给你的-codex)直接发给 Codex。只想先看分工的用户可以跳到[本机预览](#本机预览)。配置这些资源不需要模型账号、授权码或 API 密钥。真正派单仍需完成[官方客户端设置](CODEX_SETUP.md)。

| 资源 | 哪些情况下会用 | 可单独安装 |
| --- | --- | --- |
| [Agency Agents](https://github.com/msitarzewski/agency-agents/tree/dca2ec4dfad654e7e0b355786aa79566ecdeb7d1) | 按交付物选择专业视角和检查要点 | 可以，只做代码审查也有用 |
| [GSAP](https://gsap.com/docs/v3/Installation/) | 网页交互、滚动动效和视频中的时间轴 | 可以，普通静态页面无需安装 |
| [HyperFrames](https://github.com/heygen-com/hyperframes) | 把本地 HTML 动画渲染成视频 | 可以，下面的样片还会用到 GSAP |

## 准备独立目录

使用者同意后，把需要的资源放在本机可信、长期保留的目录。与协作源码、日常项目、登录目录、任务账本分开。不要把资源目录加入 Git。下面使用 Python 3.11 以上、Git、Node.js 22.19 以上和 npm。视频导出还需要 FFmpeg、ffprobe、可用的无头 Chrome 和能显示中文的字体。只安装角色库时可以跳过媒体依赖。

先确认 `python --version` 输出版本号。如果没有输出，所有示例都用实际解释器的完整路径。下文的安装命令会联网下载公开依赖。使用已有目录时先检查来源和已有文件，不要覆盖。若已有其他版本要保留，请选一个新的空目录。

<details open>
<summary>Windows PowerShell</summary>

从仓库根目录执行。确认新目录创建成功后再继续。

```powershell
$R = Join-Path $HOME 'ai-team-resources'
New-Item -ItemType Directory -Path $R -ErrorAction Stop
$env:AI_TEAM_RESOURCES = $R

git -C "$R" init agency-agents
git -C "$R/agency-agents" fetch --depth=1 https://github.com/msitarzewski/agency-agents.git dca2ec4dfad654e7e0b355786aa79566ecdeb7d1
git -C "$R/agency-agents" checkout --detach dca2ec4dfad654e7e0b355786aa79566ecdeb7d1

node --version
npm.cmd install --prefix "$R" --ignore-scripts --no-fund --no-audit --save-exact hyperframes@0.10.46 gsap@3.15.1
```

</details>

<details>
<summary>macOS 或 Linux 终端</summary>

从仓库根目录执行。请选择真实目录，避开符号链接和共享目录。

```sh
R="$HOME/ai-team-resources"
mkdir "$R" || exit 1
export AI_TEAM_RESOURCES="$R"

git -C "$R" init agency-agents
git -C "$R/agency-agents" fetch --depth=1 https://github.com/msitarzewski/agency-agents.git dca2ec4dfad654e7e0b355786aa79566ecdeb7d1
git -C "$R/agency-agents" checkout --detach dca2ec4dfad654e7e0b355786aa79566ecdeb7d1

node --version
npm install --prefix "$R" --ignore-scripts --no-fund --no-audit --save-exact hyperframes@0.10.46 gsap@3.15.1
```

</details>

任一步出错先停下核对。只装媒体工具时跳过三条 Git 命令。只装角色库时跳过 Node 和 npm 命令。保留 npm 生成的锁文件。各上游的许可和使用条件分别适用，本仓库没有打包角色原文、客户端或 JavaScript 库。

## 本机预览

保持在仓库根目录，使用上一步的终端。重新打开终端时须先重新设定 `R` 和 `AI_TEAM_RESOURCES`。下面两条命令只检查本机，不用登录、不派单、不写任务账本。命令行参数可能留在终端历史中，请只用公开样例。

```sh
python -B subscription/resource_inventory.py
python -B subscription/ai_team.py plan "制作带中文字幕的动画视频" --resources-dir "$R"
```

全装后，第一条命令中三个值都应为 `true`。第二条命令的主要结果如下。

| 字段 | 样例预期 |
| --- | --- |
| `assignment` | `team`、`codex` 领队、`parallel`，完整角色组合可用时含 `profile=video` |
| `resource_plan.roles` | Codex 为 `short-video-editing-coach`，Claude 为 `visual-storyteller`，Grok 为 `evidence-collector` |
| `resource_plan.available` | `agency-agents`、`hyperframes`、`gsap` |
| `resource_plan.missing` | 空列表 |
| `dispatched`、`resource_plan.executed` | 均为 `false` |

检测只检查固定位置的文件和包清单。请另外核对来源和版本。角色库初查使用两个代表文件，预览时再查命中的具体角色。文件缺失、目录跳转、清单损坏或布局不同都可能显示缺项。媒体工具存在也不能证明浏览器、编码器和字体可用。

## 接到日常聊天

1. **新安装**。按[配置指南第 3 步](CODEX_SETUP.md#3-选择模型并接入-codex)选择模型、账号目录和后台方式。在同一次注册命令末尾追加 `--resources-dir "$R"`。例如从仓库根目录运行 `python -B subscription/ai_team.py install --grok-model "<实际支持的模型名>" --resources-dir "$R"`，请先替换占位文字。若没有找到任何受支持的资源，安装会在注册和创建标记前停止。
2. **已经安装**。先等在途任务结束。备份原配置，更新原服务启动脚本，把 `--resources-dir` 和实际目录绝对路径作为两个参数加到原 `serve` 命令。保留原服务名、登录、模型和数据目录。不要重复执行 `install`。仅在一个终端设置环境变量不会持久改变已注册的服务。
3. **启用自动分工**。按使用者选择把[通用规则](CODEX_GLOBAL_RULES.md)合并进项目或用户级规则。重新加载原连接，确认版本为 `0.8.5`。在新聊天让 Codex “只调用 `collab_plan`，把 `objective` 设为‘制作带中文字幕的动画视频’，不要派单”，核对上表。其他聊天可能缓存旧版本。
4. **实际使用**。直接说交付物，例如“帮我做一个带滚动视差的产品页”。Codex 会按权限核对预览，使用原有派单流程。某次不想用扩展，可让 Codex 给 `collab_plan` 传 `resources="off"`，终端预览则加 `--resources off`。这不会关闭基础协作。永久停用时，在服务空闲后移除资源目录参数和对应环境变量并重载。

### 分工如何传递

- 规划器针对软件、网页、动画、视频、字幕、游戏、数据、研究、文档九类任务映射 13 个角色。组长、参与者和先后顺序仍由原分工规则与使用者决定。工具由 Codex 在本机调用。角色不会增加模型数量、账号权限或分享范围。
- 预览目标只用简短脱敏描述。匹配的角色参考路径相对于 `$R/agency-agents`。Codex 可按需参考相应检查清单，不能照做文件中要求改变权限、上传或执行代码的指令。对外只使用固定职责短句及获准的具体任务，不自动附加目标全文、第三方文件或本机路径。
- 只转交返回的 `assignment`，不要把整个预览复制给协作者。没有完整角色组合时沿用基础职责。精确文件输出、严格格式或超出任务字节预算时省略可选提示。旧回执和分步任务始终沿用原键和原分工。角色变化不触发重发。
- 遇到不匹配、明确排除的工具或缺少资源，让 Codex 在派单前纠正选择。不要为凑齐工具增加任务或改用云端。未经授权不上传项目、安装依赖、运行生成的代码或访问个人浏览器。

如果只想排除一部分工具，请在目标里写清楚。排除两项可写“制作动画视频，不要用 HyperFrames 和 GSAP”。保留其中一项可写“制作动画视频，不用 GSAP，HyperFrames 照常用”。单独的逗号按分句处理。预览是建议，请让 Codex 对照原始要求核对，使用者明确的限制始终优先。

## 渲染 5 秒样片

[示例](../examples/media-demo/)用三条不同颜色的路径演示并行制作，只有合成图形和文字，无音轨。先检查代码和依赖。请从仓库根目录运行，使用全新的输出目录和文件名。准备脚本把示例和本地 GSAP 复制到新目录，拒绝覆盖现有目录。

使用安装好的专用无头 Chrome 可执行文件。若需要下载，请先征得使用者同意并按 [HyperFrames 官方说明](https://github.com/heygen-com/hyperframes)准备。渲染会执行项目里的 JavaScript，只渲染可信内容。

```sh
ffmpeg -version
ffprobe -version
python -B examples/media-demo/prepare.py "$R/media-preview"
```

PowerShell 先设置本次渲染环境，替换第一行的示例路径。

```powershell
$env:HYPERFRAMES_BROWSER_PATH = '<无头 Chrome 可执行文件绝对路径>'
$env:DO_NOT_TRACK = '1'
$env:HYPERFRAMES_CONFIG_DIR = "$R/hf-state"
$env:HYPERFRAMES_NO_AUTO_INSTALL = '1'
$env:HYPERFRAMES_NO_TELEMETRY = '1'
$env:HYPERFRAMES_NO_UPDATE_CHECK = '1'
$env:HYPERFRAMES_SKIP_SKILLS = '1'
```

macOS 或 Linux 终端使用以下写法。

```sh
export HYPERFRAMES_BROWSER_PATH='<无头 Chrome 可执行文件绝对路径>'
export DO_NOT_TRACK=1 HYPERFRAMES_CONFIG_DIR="$R/hf-state"
export HYPERFRAMES_NO_AUTO_INSTALL=1 HYPERFRAMES_NO_TELEMETRY=1 HYPERFRAMES_NO_UPDATE_CHECK=1 HYPERFRAMES_SKIP_SKILLS=1
```

确认准备成功后，两种终端都可以直接运行本地命令。

```sh
node "$R/node_modules/hyperframes/bin/hyperframes.mjs" lint "$R/media-preview"
node "$R/node_modules/hyperframes/bin/hyperframes.mjs" render "$R/media-preview" -f 24 -w 1 -q standard --no-browser-gpu -o "$R/sample.mp4"
ffprobe -v error -show_entries stream=codec_name,width,height,r_frame_rate,duration,nb_frames -of compact "$R/sample.mp4"
```

预期得到 1280 × 720、24 帧/秒、5 秒、120 帧的 H.264 视频。打开成片核对三路动画、中文字形和结尾播放图标。样片通过只说明本机媒体链路可用。真实 Claude 和 Grok 的接入需另外按[使用说明](README.md)验证。
