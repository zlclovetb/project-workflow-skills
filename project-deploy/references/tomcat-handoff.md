# Tomcat WAR 开发交接

遵循[通用交接条件](../../project-workflow/references/handoff.md)。

每次开发交接都要求 `module-tests` 和 `independent-review`。某应用每次交付都要做的额外检查在其部署配置的 `requiredHandoffChecks` 声明一次。本次变更触发的检查在范围确定时写入交接旁的 `<交接文件名>.scope.json`。如果已有带验收编号的规格，在此将检查名称关联到规格编号。例如，共享状态变更的 `handoff.json.scope.json` 如下。

```json
{
  "schemaVersion": 2,
  "applications": {
    "business": {
      "spec": "spec.md",
      "results": "acceptance.md",
      "checks": {"single-node": ["A1"], "cluster": ["A2"]}
    }
  }
}
```

每个应用的 `spec` 和 `results` 都从范围文件所在目录解析。若结果已登记在各工单中，`results` 可直接填写文件列表，例如 `["issues/01.md","issues/02.md"]`。每个编号在一份原记录中登记状态和证据。每个检查可以关联多个编号，所有编号均须通过。交接还会核对所选规格中未映射到检查名称的编号。结果格式见[验收记录模板](../../project-develop/product-dev-rules/templates/acceptance.md#机器核对按需)。

在现有工单或规格中引用该范围文件及其 SHA-256。PowerShell 可用 `(Get-FileHash .project-workflow/handoff.json.scope.json -Algorithm SHA256).Hash.ToLowerInvariant()` 获取哈希。适用性由项目规程和实际变更决定，并在独立评审时核对。范围变化时同步原决定并复验受影响部分。一次交接覆盖多个应用时，为每个待交付应用列出自己的规格、结果和映射。

按[通用交接条件](../../project-workflow/references/handoff.md#通用交接条件)核对已有测试和独立评审后填写交接。不得将本地复验结果填成 `independent-review` 通过。上述示例中的 `single-node` 和 `cluster` 从 A1 和 A2 的原始结果读取。交接的 `checks` 只填写其余检查，`scopeSha256` 使用范围确定时记录的哈希。

```json
{
  "schemaVersion": 2,
  "scopeSha256": "sha256-of-approved-scope-file",
  "sourceRevision": "actual-git-revision-or-project-version",
  "checks": [
    {"name": "module-tests", "status": "passed", "evidence": ".project-workflow/tests.log"},
    {"name": "independent-review", "status": "passed", "evidence": ".project-workflow/review.md"}
  ],
  "artifacts": [
    {"application": "business", "path": "Business-WebApp/target/Business.war", "sha256": "actual-64-character-sha256"}
  ]
}
```

示例不是可直接发布的证据。用实际版本、命令退出码、评审和验收结果填充；未运行的检查不得标记 passed。artifact path 相对项目根目录，sha256 对应已检查且不再变更的 WAR。工作区有未提交变更时同时在证据中记录范围，不把 Git revision 误当作完整产物身份。

在将开发交接标为完成前，从本次项目运行下面的本地校验。它与部署端 `plan --handoff` 使用同一函数，合并固定、应用和本次范围的检查，核对已构建 WAR 及证据。失败时按点名的检查补齐或保留待办。成功仅表示交接可用，命令不会读取 Manager 凭据、访问目标或创建计划。

```powershell
python '<project-deploy 技能目录>/scripts/tomcat_deploy.py' check-handoff --config docs/deployment.json --environment test --application business --handoff .project-workflow/handoff.json
```

已有项目可继续使用 v1 范围文件，例如 `{"schemaVersion":1,"applications":{"business":["single-node","cluster"]}}`。此格式的检查结果都在交接的 `checks` 填写。v1 交接可省略范围文件，旁边若已有 v1 范围文件则按其中要求检查。v2 交接须提供哈希匹配的范围文件，按编号映射时范围与交接均使用 v2。项目新增必验项后，旧交接若缺少结果会提示缺项。

`evidence` 必须指向可读取且内容非空的本地文件，相对路径从部署配置的项目根目录解析，也支持本机绝对路径；不接受 URL、网络共享、目录或仅有命令描述的字符串。外部 CI/评审证据先按项目约定保存为本地记录，保留原始来源与结果。脚本只验证文件存在、内容和哈希，实际通过结果与评审独立性仍须核对，不能用占位文本冒充。计划记录各证据文件的路径和 SHA-256，执行前重新读取；证据修改、丢失或不可读时必须重新核验并生成计划。旧的带交接计划没有证据哈希，需重新生成。

交接材料放在稳定位置再记录路径和哈希。使用验收编号时，计划同时记录规格、原始结果文件及每项证据的 SHA-256；执行前重新读取，任何一项变化都需要重新生成计划。清理时一起保留仍被计划引用的文件和产物。

交接前构建完成并校验产物。若后续重建改变了字节，更新检查证据和交接记录，再重新生成部署计划；不得仅替换计划中的哈希。失败或阻塞检查保留其状态，入口不得继续发布。
