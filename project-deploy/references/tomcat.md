# Tomcat Manager WAR 部署

本参考维护接口协议与命令，不定义项目环境或发布权限。先读取项目部署规程。使用 Python 3.11 或更新版本，无额外依赖。脚本从本技能目录的 `scripts/tomcat_deploy.py` 执行；命令中的路径和环境名均替换为项目实际值。

## 配置初始化

```powershell
python '<本技能目录>/scripts/tomcat_deploy.py' init --project-root '<项目根目录>'
```

只生成 `docs/deployment.json` 草稿，不覆盖已有文件、不连接服务器。读取项目现有构建配置后填写实际应用和产物。目标地址、凭据引用及检查条件必须明确提供，不从当前浏览器或正在运行的其它项目推断。

配置格式示例：

```json
{
  "schemaVersion": 1,
  "projectRoot": "..",
  "environments": {
    "test": {
      "managerUrl": "https://test.example.invalid/manager/text",
      "usernameEnv": "TOMCAT_TEST_USERNAME",
      "passwordEnv": "TOMCAT_TEST_PASSWORD",
      "timeoutSeconds": 10,
      "applications": {
        "application": {
          "contextPath": "/application",
          "artifact": "web/target/application.war",
          "buildCommand": ["mvn", "-pl", "web", "-am", "package", "-DskipTests"],
          "readinessTimeoutSeconds": 60,
          "checks": [
            {"kind": "readiness", "url": "https://test.example.invalid/application/health", "status": 200, "contains": "ready"},
            {"kind": "version", "url": "https://test.example.invalid/application/version", "status": 200, "equals": "build-actual-revision"}
          ],
          "previousArtifact": "releases/application-previous.war",
          "previousChecks": [
            {"kind": "readiness", "url": "https://test.example.invalid/application/health", "status": 200, "contains": "ready"},
            {"kind": "version", "url": "https://test.example.invalid/application/version", "status": 200, "equals": "build-previous-revision"}
          ]
        }
      }
    }
  }
}
```

`projectRoot` 相对配置文件目录解析；artifact 路径相对该项目根目录。配置只保存环境变量名称，不保存账号密码值。`buildCommand` 是项目构建元数据，不由部署脚本执行；开发或发布准备阶段按项目授权执行构建。示例的 skipTests 只表示已完成必要检查后的打包，不能代替测试。

应用每次开发交接都需要的额外检查在此配置，例如 `"requiredHandoffChecks": ["business-acceptance"]`，名称须非空且唯一。本次变更触发的检查随[开发交接范围](../../project-workflow/references/handoff.md)保存。开发端 `check-handoff`、部署端 `plan --handoff` 及执行前复验都使用同一套校验。外部已有产物与显式回退仍按各自的发布规程执行。

检查需包含 readiness 与 version，两者均需明确状态码与非空预期值。readiness 的 `contains` 继续匹配正文子串；version 使用 `equals`，仅当整个纯文本响应去除首尾空白后与预期构建标识完全相等才通过，`build-1234` 不能验证 `build-123`。预期版本本身不得含首尾空白。

JSON 版本入口使用 `{"kind":"version","url":"https://test.example.invalid/application/version","status":200,"jsonField":"build","equals":"build-actual-revision"}`。`jsonField` 指定一个顶层字段的名称，按字面名称取值，不解析点路径；该字段必须是非空字符串，与 `equals` 完全相等，不转换数字、不裁剪字段字符串。正文无效、字段缺失或类型不符均不通过。同一个真实版本入口可同时提供两类证据，但各自使用上述匹配规则。不能将登录页成功或统一错误页当就绪，也不能仅用版本接口 HTTP 200 证明发布了指定版本。若项目没有可验证版本入口，先按项目规程补充证据，不伪造检查条件。

兼容已有配置及无交接旧计划中的 version `contains` 字段，但该字段现在也按整体精确版本匹配，不再使用子串语义；同一版本检查不得同时配置 `contains` 和 `equals`。原来依赖包裹正文或 JSON 子串的配置应迁移为 `equals` 或 `jsonField` 后重新生成计划；改变配置仍使旧计划失效。旧计划中不含新增 `versionKnown` 元数据时，仍核对原 HTTP/正文指纹及新的精确版本规则，不因元数据缺失放宽验证。带交接旧计划仍须满足下文的证据哈希契约。

检查地址必须对应计划中的应用和目标节点。经过反向代理或负载均衡时，由项目明确如何固定到本次节点，不能用其它节点的成功掩盖目标失败。版本响应使用稳定、唯一的构建标识，不包含每次请求变化的时间戳；脚本按版本响应指纹检测计划后的变化，动态响应会使计划失效。

`previousArtifact` 与 `previousChecks` 可省略，但此时不具备本脚本的产物回退条件。部署前由项目保留已知旧 WAR；Manager 不为本工具提供旧 WAR 下载备份。回退版本需使用旧版本对应的检查标志，不能沿用新版本标志。

## 状态与计划

```powershell
python '<本技能目录>/scripts/tomcat_deploy.py' status --config docs/deployment.json --environment test --application application
python '<本技能目录>/scripts/tomcat_deploy.py' plan --config docs/deployment.json --environment test --application application --handoff .project-workflow/handoff.json --output .project-workflow/plans/release.json
```

部署已有外部构建产物时可省略 `--handoff`，但需按项目发布规程核对发布证据。开发与部署串联时必须提供[开发交接](../../project-workflow/references/handoff.md)。计划会验证所选产物及开发交接，并将 WAR 固定为计划旁的 `artifacts/<sha256>.war`；记录配置、环境、上下文、检查项、运行基线和校验值。按验收编号交接时，执行前还会复验规格、原始结果记录及其证据。计划输出文件不覆盖，配置/交接/计划或快照变化须重新生成计划并重新审阅。

交接证据必须是可读取且内容非空的本地文件，路径相对配置中的项目根目录，也接受本机绝对路径；不读取 URL 或网络共享。计划绑定证据哈希，执行前重新校验，修改或删除证据会阻止 PUT。旧的带交接计划须重新生成以记录证据哈希；未使用交接且配置未变的已有计划仍按原契约校验。

规划及状态查询使用 Manager `list`，对正在运行的目标另采集版本响应指纹，发现并行版本或重复目标时拒绝执行。部署前再次比对，检测计划后发生的目标变化。没有 Manager 凭据、地址或项目通道授权时，完成草稿和本地准备即可，不能偷偷改走另一个运行配置。

运行中目标的计划与 `status` 同时输出 `baseline.versionKnown`：只有所有版本入口均返回所配状态码且能读取非空版本字符串时才为 `true`。HTTP 错误、非预期的成功状态、断连、空正文或无效 JSON 字段会标记为 `false`，明确当前版本未知；这不是目标版本匹配结果，也不证明就绪。保留可获得的状态/正文指纹用于执行前漂移检查。未知版本仍允许生成普通部署计划或已明确配置旧 WAR 的显式回退计划，不能据此声称已备份或识别当前旧版；写入后仍须通过全部就绪及精确版本检查。响应超限等协议错误仍会阻断命令，不静默当作成功。

## 执行与回退

```powershell
python '<本技能目录>/scripts/tomcat_deploy.py' deploy --plan .project-workflow/plans/release.json
python '<本技能目录>/scripts/tomcat_deploy.py' plan --config docs/deployment.json --environment test --application application --rollback --output .project-workflow/plans/rollback.json
python '<本技能目录>/scripts/tomcat_deploy.py' rollback --plan .project-workflow/plans/rollback.json
```

发布或回退前确认已有授权覆盖计划中的目标与操作；不存在授权时先交付可审阅计划，再请求执行授权。回退计划必须在当前实际状态下单独生成，绑定已配置的上一产物及其检查项。

更新使用单次 HTTP PUT `/manager/text/deploy?path=...&update=true`。它会先卸载已有应用再部署，不承诺无中断；不会启动新的 Tomcat JVM，也不调用单独的 undeploy 清理其它资源。本脚本不提供 reload，因为展开目录更新和完整 WAR 上传是不同策略。

校验 HTTP 状态和 Manager 首行 `OK -`，再进行有界的就绪、版本轮询并核对应用 running。只读检查可轮询，写请求不自动重试。PUT 超时、断连、FAIL 或检查失败均返回非零，记录失败或结果不确定，不自动再次部署或回退。先核对实际状态和日志，再根据项目授权生成新的恢复计划。同一计划只允许尝试一次。

本机用户目录 `~/.project-deploy-next/locks` 保存目标级互斥锁，`journals` 保存计划执行记录。正式替换后保留这一状态目录，延续试用阶段的锁和单次执行记录，避免同一旧计划被重放或并发锁被绕过。锁基于 Manager 目标和上下文，同一用户的不同项目也不能并发更新同一应用。残留锁须核对进程和记录后人工处理；本工具不静默清除。不能阻止不同操作系统用户、机器或外部发布工具同时操作，项目仍须协调发布窗口；Manager 不支持本脚本的原子比较并交换。

产物快照和执行记录按项目约定保留，不能删除回退仍需使用的产物。共享产物归档前检查是否包含环境敏感配置；日志不输出凭据、Authorization或原始服务器错误正文。

## 连接与权限

使用 `manager-script` 专用身份，和 HTML 控制台身份分离。脚本只访问 text 接口，不驱动浏览器点击控制台。默认验证 TLS，不跟随 HTTP 重定向；Manager 凭据不传给应用检查。远程地址要求 HTTPS，只有 loopback 测试允许 HTTP。环境变量由项目批准的凭据机制提供，不写入配置或调用示例。

本技能不会开启 Manager、放宽网络访问、创建账号、修改 Tomcat 配置或设置自动数据库回退。JVM 参数或容器版本变更不属于 WAR 更新，按项目运行规程另行处理。

协议来源：[Tomcat Manager 官方文档](https://tomcat.apache.org/tomcat-11.0-doc/manager-howto.html)。实际使用时核对目标 Tomcat 版本；部署回退不恢复数据库或外部系统状态。
