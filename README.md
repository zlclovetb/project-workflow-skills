# 项目开发流程技能

本仓库保存 `project-workflow`、`project-develop` 和 `project-deploy` 的可恢复版本。[工作流设计原则](project-workflow/references/workflow-foundation.md#设计原则) · [架构与入口](docs/architecture/README.md) · [测试与产物](Playwright-tests/README.md)

## 项目选项

默认用 `$project-workflow` 进入，`$project-develop` 兼容已有调用。主会话沿用原任务和有效证据，按[角色分工](project-develop/product-dev-rules/docs/agents/roles.md#角色与模型配置)委派，按[统一完成条件](project-develop/references/skill-dispatch.md#acceptance-and-closure)交付。

已有项目无需迁移。用户或项目 AGENTS.md 明确指定无人值守时，目标明确、已获授权的任务复述后直接推进。暂停、必答事项、明确要求的人工放行和宿主审批仍然有效。已确认的方案直接沿用原决定。其他适用确认窗口的新需求默认等待 5 分钟。在项目 AGENTS.md 写入 `需求确认窗口：分级` 可启用按任务风险选择时长，也可以指定固定正时长，例如 `需求确认窗口：2 分钟`。只有能保持活动回合、接收纠正的宿主才自动计时。暂停、必答项及外部操作授权沿用[需求确认规则](project-develop/references/skill-dispatch.md#requirement-readback)。

项目可指定 Git 工具优先级及允许的回退方式。需要严格核对 Codex 模型参数时按[角色与宿主适配](project-develop/product-dev-rules/docs/agents/roles.md#codex-用户级派发检查)登记；初始化不默认改变全局配置。

## 首次基线

`baseline-before-generalization` 保存 2026-12-04 从用户级安装目录导入的三个技能，包含角色配置、产品共享规则、脚本和测试夹具。生成的 Python 缓存不随版本保存。仓库工作区和用户级安装目录分别维护，在仓库中切换版本不会改变当前安装。

从仓库根目录运行以下命令，在旁边的全新目录检出基线供核对。命令只读原仓库。

```powershell
git clone --no-local --branch baseline-before-generalization . ../project-workflow-baseline
```

后续改动在独立分支完成。按[交付规则](project-develop/references/skill-dispatch.md#delivery)，待审期间可按授权提交并推送已验证的开发进度。正式发布仍须通过验收。安装时三个技能使用同一个提交；项目仓库中接入的共享规则副本按各项目约定审核、同步。
