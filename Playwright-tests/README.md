# 测试工作区

在仓库根目录执行以下现有测试命令。它们使用 Python 标准库，覆盖本地合成数据和受控临时目录。用例按所属技能保存在各自的 `scripts/` 中。

| 验证范围 | 命令 |
| --- | --- |
| 需求复述、等待、放行与完成条件的受控场景 | `python -B -X utf8 -m unittest discover -s project-develop/scripts -p test_workflow_outcome_contracts.py` |
| 规格验收编号和记录读取 | `python -B -X utf8 -m unittest discover -s project-workflow/scripts -p test_acceptance_records.py` |
| 旧版部署交接兼容性 | `python -B -X utf8 -m unittest discover -s project-deploy/scripts -p test_handoff_legacy_cli.py` |

从本仓库检查规则导航，使用 [Read-WorkflowLoad.ps1](../project-develop/scripts/Read-WorkflowLoad.ps1)。下面的命令在 PowerShell 中运行，读取当前检出的技能和项目文档。

```powershell
$root = (Get-Location).Path
& ./project-develop/scripts/Read-WorkflowLoad.ps1 -Workspace $root -WorkflowEntry "$root/project-workflow/SKILL.md" -SkillEntry "$root/project-develop/SKILL.md" -SkillDocument 'references/skill-dispatch.md','product-dev-rules/docs/agents/workflow.md' -ProjectDocument 'docs/architecture/README.md','Playwright-tests/README.md'
```

[共享测试目录](tests/README.md)记录跨技能场景的归属。临时检出、报告及证据写入被 Git 忽略的 `artifacts/<运行名>/`。宿主原生按钮、真实模型以及真实部署需要各自的环境和授权，离线测试只覆盖表中列出的行为。
