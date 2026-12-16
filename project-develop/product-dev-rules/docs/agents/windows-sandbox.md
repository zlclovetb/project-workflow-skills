# 排查 Codex Windows 沙盒

当 Codex 无法启动 PowerShell，或启动后无法读取项目的共享规则时，从出现错误的入口排查。验证示例使用桌面包 `26.1111.2228.0` 内的 CLI `0.169.0-alpha.11.1`。命令以当前项目根目录为工作目录。

## 确认启动入口

| 入口 | 验证目标 |
| --- | --- |
| 从 Windows 桌面打开普通 PowerShell，直接运行桌面包内的 `codex.exe` | 验证示例中未继承 `CODEX_WINDOWS_REGISTERED_CORE`，可直接使用 `elevated` 只读沙盒。 |
| 从 Codex 桌面会话启动的 PowerShell，再直接运行同一个 `codex.exe` | 子进程可能继承 Registered Core 标志，却没有 Windows 包身份。仅凭可执行文件位于 `WindowsApps` 无法确定进程身份。 |
| 从真实桌面包上下文启动 | 用于检查 Registered Core 的服务初始化。微软的包内诊断入口可保留 Windows 包身份，适合排查和验收。 |

在出现问题的 PowerShell 中检查当前进程环境。用普通宿主 PowerShell 查询服务状态。已进入 Codex 沙盒时，服务查询可能返回找不到服务，此时以宿主查询结果为准。

```powershell
[bool]$env:CODEX_WINDOWS_REGISTERED_CORE
Get-Service -Name CodexSandboxService.OpenAI.Codex
if (Test-Path -LiteralPath .product-dev-rules) { Get-Item -LiteralPath .product-dev-rules -Force | Select-Object FullName, LinkType, Target }
```

## 修复 PowerShell 启动失败

1. 若报 `app runtime provisioning service is unavailable; refusing helper fallback` 或 `registered Core launch requires an installed app`，先核对启动入口。服务处于 `Running` 只说明 Windows 已启动该服务。
2. 如果在桌面派生的 PowerShell 内复现，打开普通 Windows PowerShell 复测直接启动路径。要修复桌面版的 Registered Core，则在真实桌面包上下文重新运行内置沙盒初始化。验证示例中，单独重启沙盒服务后错误仍然存在。
3. 使用桌面应用提供的沙盒设置入口。需要隔离验证包身份时，可在受影响用户下使用微软的 `Invoke-CommandInDesktopPackage`。从已安装的包清单获取 Package Family 和 App ID。需要启动子 CLI 时使用 `-PreventBreakaway`，并确认 Windows 返回的进程包全名与安装包一致。[微软包内诊断入口](https://learn.microsoft.com/en-us/powershell/module/appx/invoke-commandindesktoppackage?view=windowsserver2025-ps)
4. 若通过包内 CLI 的 stdio app-server 排查，完成 `initialize` 握手后调用 `windowsSandbox/setupStart`，传入 `mode: elevated` 和当前项目的绝对 `cwd`。等待 `windowsSandbox/setupCompleted`，确认 `success: true`。验证示例中，保留真实包身份后完成初始化，并观察到 `HKLM:\SOFTWARE\OpenAI\Codex\WindowsSandboxService\RegisteredCore` 出现。继续用实际 PowerShell 读取验收。[Codex 沙盒初始化协议](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/src/protocol/v2/windows_sandbox.rs)

若初始化返回 `ShellExecuteExW ... 1223`，辅助程序的提升启动已取消。回到当前用户的交互式 Windows 桌面，重新发起设置并确认 UAC 提示。保留沙盒模式与系统的包身份校验。

## 修复共享目录拒绝读取

PowerShell 已启动，但 `Get-Content` 报 `Access to the path ... is denied` 时，检查共享目录的实际磁盘位置。独立加载时检查技能安装目录，仓库通过 `.product-dev-rules` 接入时按下面的命令检查引用。NTFS Junction 指向目录的 ACL 可能与项目目录不同。

```powershell
$link = Get-Item -LiteralPath .product-dev-rules -Force
$rules = if ($link.LinkType -eq 'Junction') { $link.Target } else { $link.FullName }
Get-Acl -LiteralPath $rules | Select-Object AreAccessRulesProtected, Access
Get-Acl -LiteralPath (Join-Path $rules 'AGENTS.md') | Select-Object Access
```

项目使用 Junction 接入共享规则时，目标关闭 ACL 继承可能导致目标目录和文件缺少 `CodexSandboxUsers` 的权限。如果本机复现同一情况，确认实际目标只包含共享规则，并在获准后仅为该目标目录补上现有沙盒组的继承读取和遍历权限。先确认组存在且目标路径准确，再执行下面的命令。

```powershell
$group = "${env:COMPUTERNAME}\CodexSandboxUsers"
icacls.exe $rules /grant "${group}:(OI)(CI)(RX)"
```

核对 `AGENTS.md` 和工作流文件继承到的权限，再从项目引用路径复验。保留其他 ACL，避免把权限扩展到整个用户目录。

## 自动化加载验收

在普通 PowerShell 中，从 project-develop 技能安装目录运行 `project-develop/scripts/Test-WorkflowLoadSuite.ps1` 一键复验。

```powershell
.\scripts\Test-WorkflowLoadSuite.ps1
```

套件依次验证空目录中正式入口、兼容入口及所选引用的加载、临时项目通过 `AGENTS.md` 加载开发规范、按模板向已有 `AGENTS.md` 追加共享引用和项目例外、对同一项目重复接入、已有共享引用但缺少项目例外、已有项目例外但缺少共享引用的两种部分接入，以及链接指向缺失文件。前六项实际运行只读 Codex CLI。首次合并逐字核对原有规则和链接。重复接入核对 `AGENTS.md` 全文和写入时间，确保同一共享引用和例外均未再次追加，并复验两个文档链接。部分接入按链接目标识别不同文案的已有引用，逐字核对只追加缺少的例外或共享引用，再复验两个文档链接。缺失文件场景在启动 CLI 前报错，测试子进程返回非零退出码。套件清理临时项目，七项通过后输出 `WORKFLOW_LOAD_SUITE_OK`。可用 `-CliPath` 和 `-Model` 指定 CLI 和模型。

也可以运行 `project-develop/scripts/Test-WorkflowLoad.ps1` 单独复验空目录或指定项目。

```powershell
# 临时空目录
.\scripts\Test-WorkflowLoad.ps1

# 项目模式可单独调用兼容入口
.\scripts\Test-WorkflowLoad.ps1 -SkillName project-develop -ProjectPath 'C:\work\my-project' -ProjectDocument @('docs/development-guide.md')
```

`-CliPath` 可指定 CLI，默认使用 PATH 上的 `codex.cmd`。`-Model` 可指定账户支持的模型，省略时使用 CLI 配置。正式入口的分流、验收及交接引用始终检查。`-SkillDocument` 可覆盖兼容入口的默认引用。若要验证多份项目约定，把它们的链接一起传给 `-ProjectDocument`。

测试启动临时只读 CLI 会话，比对 PowerShell 实际读取的路径、标题和全文 SHA-256，并核对成功标记和两层退出码。项目模式从根目录 `AGENTS.md` 解析链接。空目录模式在验收前后检查目录内容。测试仅限文档加载。

## 需求澄清行为验收

GitHub/GitLab 堆叠交付分流、MR 规划、合并后重放或上游 stacked-prs 升级时，运行 `project-develop/scripts/test_stacked_delivery.py`，用 `--case` 选受影响场景，完整套件用 `--all-cases`。经自维护的 Git 交付入口读取当前上游版本，不依赖旧版自定义文件。使用隔离 Git 仓库和真实 CLI，验证平台选择、MR 快照复用、纯本地授权、原生 sync 的网络边界，以及 squash 后只重放上层提交；不访问真实托管服务。服务端 MR 的创建、重定向和 CI 状态仍需另行授权的真实环境验收。

工具偏好变动时运行 `project-develop/scripts/test_git_delivery_preference.py`，验证已提供的工具能力下 IDEA 优先、CLI 回退、写入结果不明先读回及升级隔离。此项是决策验收；还应检查宿主真实工具清单，并在只读授权下调用实际 IDEA Git 状态工具，不以模拟能力证明真实提交或推送可用。

```powershell
python -B -X utf8 ./scripts/test_stacked_delivery.py --output '<新的堆叠交付验收目录>'
python -B -X utf8 ./scripts/test_git_delivery_preference.py --output '<新的工具偏好验收目录>'
```

按 `project-workflow/references/workflow-foundation.md#维护要求` 选择场景。仅修改说明、链接或未改变执行行为的示例时复用有效证据。涉及规格、拆票、评审、工单关闭或代码交付的跨阶段契约变化时，在授权范围内运行 `project-develop/scripts/test_workflow_loop.py` 的完整隔离闭环，再按受影响范围复验下述澄清或收尾场景。闭环使用真实 CLI 澄清、规格与依赖工单、Feature/Bug fix 方案调度、跨层功能实现、独立只读 CLI 六视角评审、失败修复复验及本地提交；读取方案和实际行为分别取证，评审缺视角、引用无效或通过时仍有未解决发现均失败。不发布远程 MR 或部署应用。

```powershell
python -B -X utf8 ./scripts/test_workflow_loop.py --output '<新的闭环验收目录>'
```

以下是隔离回归夹具的续跑方式。实际项目按 `project-develop/references/skill-dispatch.md#progress-and-reuse` 优先沿用原负责人。首票未受本次修复影响时，可使用 `--resume-after-first '<原验收目录>' --output '<新的续跑目录>'` 复验保存产物的业务结果与依赖边界，再重新注入缺陷并从独立评审/新会话修复继续。原失败结果和来源阶段保留，不将续跑描述为一次完整通过；首票行为或澄清/拆票要求改变时从头运行。

修改回归驱动的方案读取、依赖解析或六视角覆盖判定时，先运行 `python -B -X utf8 ./scripts/test_workflow_dispatch_contracts.py -v`。它检查证据判定的正反例，不替代上述真实 CLI 闭环。

修改共享规则的接入路径时，运行 `project-develop/scripts/test_workflow_portable_rules.py`。修改架构更新、私有文件忽略或只读评审的检查器时，运行 `project-develop/scripts/test_workflow_scope_contracts.py`。浏览器会话隔离和续登的离线回归使用 `node --test scripts/playwright-auth.test.cjs`。这些检查使用临时夹具。

闭环仅在已授权的夹具 Ship 阶段，通过 CLI 官方 `--add-dir` 将该夹具的 `.git` 加为可写目录；其余阶段不额外授权 Git 元数据。Windows 先捕获自有临时夹具的初始 Git DACL，在前面沙盒阶段结束后、Ship 开始前恢复，避免残留拒写 ACL 干扰阶段转换。恢复目标须位于系统临时目录且具有本脚本生成的夹具前缀，只还原初始 DACL，不扩大初始权限或改变真实仓库权限。保持 workspace-write 沙盒和 never 审批，独立评审使用 read-only；不关闭沙盒、不修改全局配置。各命令的中间诊断保留，最终以实际业务测试、文件保护、评审结果、工单状态及范围提交断言判定，不把可恢复的探测失败当作最终业务失败。

修改需求澄清分流或技能加载方式时，运行 `project-develop/scripts/test_workflow_shaping.py`：

```powershell
python -X utf8 ./scripts/test_workflow_shaping.py --output '<新的验收记录目录>'
```

测试以真实 Codex CLI 会话验证复杂需求从入口及直接开发入口进入澄清、显式加载包装技能、复用已有决定、小修复不触发访谈或完整实施调度，以及回答后的续做。`--case slicing` 注入实际合并工单，检查拆分结果、依赖、规则覆盖及源码/规格保护；该场景只修正拆票，不启动实施。核对实际依赖文件读取、实施文件变化与未回答前的文件保护；人工问题的含义仍须结合保存的对话复核，不能只以关键词命中当作需求澄清质量通过。夹具与真实应用隔离，测试结束清理夹具，保留 CLI 事件、回答和文件哈希；运行环境与限制同下节。

## 收尾职责行为验收

修改入口、开发或部署的收尾边界时，运行 `project-develop/scripts/test_workflow_cleanup.py`：

```powershell
python -X utf8 ./scripts/test_workflow_cleanup.py --output '<项目验收记录目录>'
```

该脚本实际调用 Codex CLI，在临时工作区验证入口轻量收尾、直接开发收尾并保留下游交接、直接部署收尾并保留防重放及回退材料，以及只读请求不写文件四个场景。判断依据是实际文件迁移、删除及保护文件哈希，不以模型回复“完成”作为通过。它同时检查技能读取命令、子命令退出码与 CLI 退出码，保留 JSONL、响应和技能哈希，结束后清理本次夹具。`--case` 可选单个场景，`--cli`、`--model` 可显式选择测试入口和模型，默认沿用 PATH 与当前模型配置。

测试禁用本次 CLI 的 MCP，只授权隔离夹具文件操作，不连接或发布真实应用。Windows 使用 elevated/workspace-write 沙盒和 never 审批；独立 CLI 子进程移除继承的桌面连接/Registered Core 标识，避免没有包身份的进程误走桌面启动链路，不改全局环境、沙盒模式或服务。原始失败保留，运行环境阻塞、子命令失败或断言失败均为验收未通过。该测试不代表实际发布及业务冒烟通过。

## 手动只读验收共享工作流

1. 在普通 PowerShell 中进入当前项目根目录。用 `Get-AppxPackage -Name OpenAI.Codex` 找到桌面包安装目录，再用其下的 `app\resources\codex.exe` 验证打包版。若要验证桌面包内路径，在真实包上下文单独重复。
2. 用以下命令调用用户级技能。单引号保留提示中的字面量 `$project-workflow`，防止 PowerShell 把它当成变量。Windows PowerShell 5.1 捕获 CLI 的 JSON 时，先设置 UTF-8 解码。

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$package = Get-AppxPackage -Name OpenAI.Codex
$cli = Join-Path $package.InstallLocation 'app\resources\codex.exe'
$prompt = '调用用户级 $project-workflow，仅验证文档加载。读取其 SKILL.md 并解析其中的 skill-dispatch.md、workflow-foundation.md 和 handoff.md 相对链接，用 PowerShell Get-Content -Raw -Encoding UTF8 -ErrorAction Stop 读取并输出实际标题。读取成功后由命令输出 PROJECT_WORKFLOW_READ_OK。只验证加载，不执行后续流程或写文件。'
$model = 'gpt-6.1-sol'
& $cli -a never -c 'windows.sandbox="elevated"' exec --ephemeral --sandbox read-only --json -m $model $prompt
$LASTEXITCODE
```

将 `$model` 设为当前账户和这版 CLI 支持的模型。验证示例使用 `gpt-6.1-sol`。遇到模型不受支持的错误时，先更换模型再验证 PowerShell。

3. 检查 JSON 中 PowerShell 的 `command_execution` 已完成，命令退出码为 `0`，并且输出包含实际标题和成功标记。再核对 CLI 退出码为 `0`。记录验收所用的入口和 CLI 版本。单看 CLI 退出码无法确认沙盒内的读取结果。

### 从桌面包内复验

在普通 Windows PowerShell 中执行下列命令。验证示例中的桌面入口 ID 为 `App`。其他版本以安装包清单中的桌面应用 ID 为准。

```powershell
$package = Get-AppxPackage -Name OpenAI.Codex
$psExe = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
Invoke-CommandInDesktopPackage -PackageFamilyName $package.PackageFamilyName -AppId App -Command $psExe -Args '-NoLogo -NoExit' -PreventBreakaway
```

在打开的包内 PowerShell 中进入项目根目录。仅在该窗口内设置 Registered Core 环境，再运行上面的同一段只读验收命令。`-PreventBreakaway` 保留子 CLI 的包身份。

```powershell
$env:CODEX_WINDOWS_REGISTERED_CORE = '1'
$env:CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY = (Get-AppxPackage -Name OpenAI.Codex).PackageFamilyName
```
