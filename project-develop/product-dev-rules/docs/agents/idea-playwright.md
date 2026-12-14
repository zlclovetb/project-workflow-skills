# IDEA MCP 启动与 Playwright MCP 验收

从当前任务、项目运行说明或已确认的规格取得工作区、验收入口、预期页面或操作结果。应用需要多个进程时，取得各服务的运行配置及启动顺序。运行配置名称、端口、路径和数据来源以本次项目为准。

## 用 IDEA 更新运行实例

先读取项目的测试、运行或验收文档，按其中的实例核对、更新顺序、停止与重启及收尾约定执行。本文解释通用工具语义，不替代项目操作规程。

`get_run_configurations` 只列出运行配置，不提供实例已停止的证明。`execute_run_configuration` 是启动接口，不能代替热更新、增量更新或重部署。`fullOutputPath` 只指向输出日志；空日志、超时或不完整返回不能证明实例未运行。

目标已运行时优先复用并按需更新。根据变更类型和实际工具能力选择更新方式，在已有授权内执行，并从实际入口确认版本、就绪状态和业务结果。项目限定仅通过 IDEA MCP 操作时遵守该限制；缺少所需能力时报告具体缺口，不以再次启动代替。

## 用 IDEA 启动

1. 调用 IDEA MCP 的 `get_run_configurations`，传入当前项目的绝对 `projectPath`。从实际返回值选取运行配置。若多个配置都能启动目标且无法从任务确认，询问具体配置。避免输出配置的环境变量或凭据。
2. 先按上节确认目标状态。已运行时复用并按需更新；状态未知时继续核对，不调用启动接口。仅在目标未运行且启动已获授权，或已确认旧实例停止的重启场景，调用 `execute_run_configuration`，传入同一个 `projectPath`、返回的准确 `configurationName`，并设置 `waitForExit: false`。有依赖的配置按顺序启动并确认就绪。一次性参数仅在任务需要且配置支持动态覆盖时传入。用户限定仅通过 IDEA MCP 操作时，停止和重启也走该连接器的可用能力；缺少所需能力时说明具体缺口。
3. 区分本次启动和复用的实例。记录项目、配置名、启动时间、监听端口及可核实的进程或运行会话标识。IDEA 只返回 `fullOutputPath` 时，用该日志与实际进程或端口归属交叉核对。启动请求返回后，仍须从实际入口或项目定义的健康检查确认就绪；等待期间不重复启动。实例收尾按项目约定处理。

## 用 Playwright MCP 验收

1. 调用 `browser_navigate` 访问已确认的 URL。应用尚未就绪时，在项目启动时限内结合日志复查；避免重复启动。核对最终 URL、状态及预期页面标志。如果重定向到登录页，按正常登录流程处理。需用户登录时，用 `browser_tabs` 记录 Playwright MCP 的标签页并保留该会话。用户完成登录后，在同一标签页用 `browser_snapshot` 核对认证后的目标页面再继续。
2. 用 `browser_snapshot` 读取页面、定位操作控件。通过 Playwright MCP 的点击、填充、选择等工具执行验收步骤，用快照或 `browser_wait_for` 核对实际变化。涉及异步结果时按验收条件等待业务状态。根据失败情况检查控制台和相关网络请求。
3. 记录实际入口、执行的操作、期望与观察结果、IDEA 运行会话和未完成项。仅请求页面或看到登录页时，报告相应的就绪验证结果。停止动作按任务约定处理。停止前重新核对实例与启动记录，复用的进程按用户指示处理。停止后验证目标端口或进程状态。

若指定的 MCP 工具不可用、IDEA 未打开目标项目、缺少运行配置或浏览器无法到达应用，记录具体缺口。其他启动方式或浏览器只能按用户允许的方式采用，验收记录注明实际使用的工具。

## Playwright 本地登录状态

独立 Playwright 验收优先复用同一项目、地址和角色的有效会话。会话状态保存浏览器 Cookie 等数据，应用重启后的认证取决于服务端会话是否仍有效。项目采用凭据自动登录时，按下节配置恢复登录后继续原验收。

从安装了 Playwright 的项目目录执行下面的命令，将脚本路径、地址和登录后可见的唯一选择器替换为实际值。使用支持 `storageState` 的 Playwright 版本。可用 `--channel msedge` 选择本机 Edge，两次命令使用相同参数。

```powershell
node '<技能安装目录>/scripts/playwright-auth.cjs' seed --url 'http://localhost:3000/admin' --ready '[data-testid="admin-home"]' --role test-admin
node '<技能安装目录>/scripts/playwright-auth.cjs' check --url 'http://localhost:3000/admin' --ready '[data-testid="admin-home"]' --role test-admin
```

- 状态工具 `project-develop/scripts/playwright-auth.cjs` 从已安装技能目录解析位置。未配置 `stateDirectory` 时，使用当前账号的本地应用数据目录，先按项目目录隔离，再按地址、选择器、角色和浏览器渠道区分状态。项目目录取配置文件所在目录；未传配置时取当前工作目录，并解析为实际路径。在 Windows 上目录为 `%LOCALAPPDATA%/project-workflow/auth/<项目目录哈希>/`。旧版未按项目隔离的全局状态不自动复用，需要重新 seed。工具只输出状态和文件路径。状态文件可能含可复用的会话 Cookie，按凭据保护。
- `check` 返回 `0` 时，可用输出的 `STATE_PATH` 初始化后续 Playwright 测试上下文。返回 `2` 表示仍需首次登录或人工续登，按项目约定完成后再检查。返回 `1` 表示工具或环境失败。状态的验收证据以新上下文实际进入受保护页面为准。
- 项目可以记录测试角色、地址和验收标志。账号密码按项目批准的存储方案维护。只有用户明确要求保存测试凭据时才启用项目登录模块。指定其他浏览器时用该浏览器自己的会话及认证流程，按指定入口完成验收。

### 按项目配置自动复用

项目提供验收配置时，从项目文档取得配置路径。JSON 可包含 `url`、`ready`、`role`、`channel` 与同源登录页的 `loginPath`，以及相对配置文件的项目登录模块 `loginModule`。`loginPath` 可为带查询参数的相对路径或同源绝对 URL；识别登录页时比较规范化后的同源路径，不比较查询参数。项目可用 `stateDirectory` 指定相对配置文件的状态目录，已有目录及会话文件名保持不变。使用 Git 忽略的项目目录时，`seed`、`check`、`run` 共用该目录，与调用时的工作目录和操作系统用户目录无关。完成部署和就绪检查后，直接用 `run --config <配置> --test <验收模块.cjs>` 开始验收。模块导出一个接收 Playwright `page` 的函数，继续在已验证登录的上下文中操作。只核对登录时用 `check --config <配置>`。

- 返回 `2` 时先按下条核对原因。确认需要首次登录或人工续登后，用同一份配置启动 `seed`。浏览器打开登录页后提示操作者。保存成功后重跑原来的 `run`，继续同一个验收任务。
- 返回 `2` 后先核对最终 URL、登录响应和服务日志。当前工具会将仍停留在配置登录页时发生的验证失败归为 `2`，登录页服务错误也可能进入此分支；应先修复已确认的环境故障，再决定是否重新 seed。页面离开登录页后的断言错误、登录模块读取密钥或解密错误返回 `1`。本地会话文件按凭据保护。
- 配置适用于独立 Playwright。项目指定其他浏览器时，沿用该浏览器自己的会话。

### 项目自动登录模块

- 项目维护登录页、表单步骤、测试角色、密钥位置和权限。共享工具负责调用模块及保存会话，项目账号和选择器通过项目配置加载。
- 可选模块实现 prepareSeed(page, loginUrl, seedPath)，返回登录确认后写入加密凭据的异步函数；login(page, loginUrl, seedPath) 执行正常登录并返回是否已提交。seed 在受保护页面就绪后保存；check 和 run 在命中登录页或收到 401 时尝试自动登录，确认受保护页面就绪后更新会话并继续。
- 项目相对状态目录隔离不同项目的账号。加密 seed 和密钥按项目约定分别保管，加入 Git 忽略规则并验证未被跟踪。便携密钥的持有者可以解密，文件访问权限需要实际核对。
- 收到 401 后，工具先打开配置的登录入口，并核对最终页面的源和路径。若被重定向到其他页面，返回 1，项目登录模块不会执行。项目登录模块在缺少凭据或需人工认证时返回 false。密钥读取或解密错误抛出异常，使工具返回 1。验证码、多因素认证和登录失败按正常流程处理，避免重复提交导致锁定账号。

### 编写验收模块

run 只知道模块是否正常返回，业务断言由验收模块负责。模块应断言 HTTP、业务状态和所需证据，失败时抛错。下面的形状需替换成项目实际请求和字段。

~~~javascript
const assert = require('node:assert/strict');
module.exports = async page => {
  const response = await submitThroughNormalEntry(page);
  assert.equal(response.status(), 200);
  const result = await response.json();
  assert.equal(result.status, 'successful');
  assert.ok(result.data?.evidence?.length > 0);
};
~~~

先等待页面控件及关联脚本就绪，再点击真实入口。参数测试在 finally 中恢复约定值并读回。采集日志时保留步骤和错误类别，隐藏凭据及无关业务内容。测试失败后先核对请求和控件定位，再决定是否修复产品代码。

## 运行与桌面操作边界

Use the maintained non-desktop interface for service lifecycle operations. A missing tool action calls for the recovery process under the installed `project-develop/references/skill-dispatch.md#autonomous-execution-and-minimal-handoff`.

For other explicitly authorized desktop tasks, a mismatched window/screenshot permits at most one fresh target discovery per task. If still inconsistent, stop desktop input and continue non-desktop investigation; resetting the session or reconstructing a controller does not reset the budget. User Escape/cancellation stops desktop control immediately. Prefer structured APIs and project scripts for repeatable development operations; do not broaden saved app permissions to suppress prompts.
