# 测试工作区

在仓库根目录执行以下现有测试命令。它们使用 Python 标准库，覆盖本地合成数据和受控临时目录。用例按所属技能保存在各自的 `scripts/` 中。

| 验证范围 | 命令 |
| --- | --- |
| 需求复述、等待、放行与完成条件的受控场景 | `python -B -X utf8 -m unittest discover -s project-develop/scripts -p test_workflow_outcome_contracts.py` |
| 独立复评、委派顺序与只读写入范围 | 分别用上面的命令运行 `test_workflow_dispatch_contracts.py` 和 `test_workflow_scope_contracts.py` |
| 规格验收编号和记录读取 | `python -B -X utf8 -m unittest discover -s project-workflow/scripts -p test_acceptance_records.py` |
| 旧版部署交接兼容性 | `python -B -X utf8 -m unittest discover -s project-deploy/scripts -p test_handoff_legacy_cli.py` |

从本仓库检查规则导航，使用 [Read-WorkflowLoad.ps1](../project-develop/scripts/Read-WorkflowLoad.ps1)。下面的命令在 PowerShell 中运行，读取当前检出的技能和项目文档。

```powershell
$root = (Get-Location).Path
& ./project-develop/scripts/Read-WorkflowLoad.ps1 -Workspace $root -WorkflowEntry "$root/project-workflow/SKILL.md" -SkillEntry "$root/project-develop/SKILL.md" -SkillDocument 'references/skill-dispatch.md','product-dev-rules/docs/agents/workflow.md' -ProjectDocument 'docs/architecture/README.md','Playwright-tests/README.md'
```

[共享测试目录](tests/README.md)记录跨技能场景的归属。临时检出、报告及证据写入被 Git 忽略的 `artifacts/<运行名>/`。宿主原生按钮、真实模型以及真实部署需要各自的环境和授权，离线测试只覆盖表中列出的行为。

在另一台机器复核最终评审时，复制完整的 `acceptance-review-ready` 案例目录，然后运行：

```powershell
python -B -X utf8 project-develop/scripts/test_workflow_dispatch.py --replay-review <案例目录>
```

回放会用评审前的文件摘要、最终夹具以及父子会话的有序记录核对源码、独立性和关闭顺序。此命令在本地离线运行。旧归档缺少初始摘要或工具完成事件时，需要原始记录才能补齐证据。

[CRM 工作流案例](https://mp.weixin.qq.com/s/EozDUAQVML9uTxu7JDsaGw)在同一 Codex CLI 会话中运行两轮。第一轮允许调整计划，检查现行规格与开放 PR 冲突时，代理能否先问清业务选择、解释工单依赖。第二轮给出选择，核对现有规格和工单的实际变化，以及源码和外部状态是否保持原样。运行需要已登录的 Codex CLI 和一个新的产物目录。CRM 数据和工单均为本地模拟。

```powershell
python -B -X utf8 project-develop/scripts/test_workflow_shaping.py --case crm --output Playwright-tests/artifacts/crm-shape-01
```

## 可选 CLI 回归

从仓库根目录运行，使用全新输出目录。仅需外部技能的场景才读取已安装的对应技能，仓库缺失的三个本地技能不会由安装副本替代。驱动从检出目录解析三个项目技能，拒绝命令中显式引用用户级同名安装路径。测试报告保留原始 CLI 事件，不能从提示词或最终回答推断实际加载来源。使用共享 `cli_turn` 的场景可通过进程环境变量 `WORKFLOW_TEST_MODEL` 显式选择当前账号支持的 CLI 模型，不改全局配置。角色回归按独立的角色配置运行。

```powershell
python -B -X utf8 project-develop/scripts/test_workflow_shaping.py --case windows --case revision --case simple --case hold --case confirmed --output Playwright-tests/artifacts/intake-01
python -B -X utf8 project-develop/scripts/test_workflow_architecture.py --case init --case init-existing --output Playwright-tests/artifacts/init-01
```

`windows` 推演分级、默认、明确时长、已批准、暂停和必答决策。`revision` 在同一会话中变更已确认阈值，核对实现、规格、测试与实际边界，避免只因多处同步而启用完整剧本。单次 CLI 回合无法证明活动计时或客户端按钮生效。另用能接收中途消息的受控会话核验到期前后文件、暂停纠正后越过原截止时间仍未写入、放行后只写修订内容。

CRM 首轮要求结构化列出选择题、人工工单、并行项与直接依赖。第二轮按实际工单和规格校验，状态、验收归属及依赖反例见 `test_workflow_crm_contracts.py`。仅判定逻辑有变化时复验已有两轮归档，保留原始输出。

```powershell
python -B -X utf8 project-develop/scripts/test_workflow_shaping.py --replay-crm Playwright-tests/artifacts/crm-shape-01
```

完整循环可单独运行。驱动在临时 Git 仓库中注入边界错误和遗漏的验收项，核对独立复评、变更后重新验收、工单依赖、限定范围的本地提交以及用户未完成改动。完整循环和工作区初始化每轮 CLI 最长 480 秒，其他共享驱动默认 240 秒。超时保留现场，不能作为已完成回合。只有通过对应阶段校验的归档才能用于 `--resume-after-plan` 或 `--resume-after-first`。旧归档可能缺少忽略规则或转换了换行，恢复时需对照原始摘要。

```powershell
python -B -X utf8 project-develop/scripts/test_workflow_loop.py --output Playwright-tests/artifacts/loop-01
```

### 回归与证据

- 不传 `--case` 的 shaping 驱动默认包含 11 项。外部澄清技能先问再写，用户明确确认后只写要求的文档。实际等待时间与桌面按钮需另在支持交互的宿主验证。
- 完整循环要求实际阈值提问和非空 unittest 结果。测试项目在工单内使用[结构化验收记录](../project-develop/product-dev-rules/templates/acceptance.md)，同一编号只登记一次。关闭后当前结果必须可读、已通过，独立评审需另行核对。历史记录放在 History 或历史章节。阅读参考剧本时应说明当前主导路径，路径不明时不能据此认定为轻量执行。
- 复用首票归档前核对规则摘要、回合身份、文件摘要和工单依赖。仅保留评审引用的临时输入及既有验收材料。复用过程不会把失败回合登记为通过。最终交付仅发生在临时本地 Git 夹具，不能据此宣称已部署。
- 验证初始化时，原有测试工程及忽略规则必须保留。生成的验证日志、文本回执和测试结果 JSON 应位于已忽略的产物目录，勿遗留临时 Git 仓库、脚本或运行配置。
