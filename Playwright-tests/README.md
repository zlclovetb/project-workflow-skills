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
