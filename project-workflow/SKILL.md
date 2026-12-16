---
name: project-workflow
description: "Task router and rule adapter: default to ponytail full, use focused pstack skills as needed, and reserve full poteto-mode for complex work; preserve project constraints, authorization and acceptance."
---

# Project workflow

本技能负责[任务分流和规则适配](../project-develop/references/skill-dispatch.md#select-and-execute)。默认由 ponytail full 实施，需要专项能力时局部调用 pstack。需要持续协调的复杂工作由完整 poteto-mode 主导。依据新证据调整分工，沿用已有决定与授权，所有路径使用[同一套完成条件](../project-develop/references/skill-dispatch.md#acceptance-and-closure)。

先读项目 AGENTS.md 和当前步骤对应的小节。主会话贯穿全程，按[进度与复用](../project-develop/references/skill-dispatch.md#progress-and-reuse)优先沿用原负责人和有效结果。换阶段、换技能或恢复会话不自动换人。新的交付需求先按[需求复述与确认](../project-develop/references/skill-dispatch.md#requirement-readback)给用户纠正的机会，再进入相应阶段。已有确认、记录、证据和授权继续沿用。

项目或用户已指定无人值守时，清楚且已授权的任务复述后直接推进。将必需的独立评审安排在实现和验证过程中。按[交付规则](../project-develop/references/skill-dispatch.md#delivery)分开判断开发保存和正式发布。提交或推送请求本身不触发新评审，不弹出例行的选模型、加次数或豁免问题。缺少外发权限、用户暂停模型或宿主受限时继续可做的本地工作，留下待审项和恢复条件。

能用已有证据或本地命令解决的工作直接完成。用户指定和必需的独立评审优先，其余只在独立产出值得交接时按[角色契约](../project-develop/product-dev-rules/docs/agents/roles.md#配置和调用)匹配职责、宿主能力与独立性，重大未决设计交给 architect，独立评审交给 reviewer。两者使用[同一个受控入口及任务账本](../project-develop/product-dev-rules/docs/agents/roles.md#设计与评审单次入口)。宿主限制不能免除必需的评审。

| 目标 | 执行入口 |
| --- | --- |
| 首次初始化项目工作流 | 按[架构知识维护](../project-develop/references/architecture-docs.md#first-initialization)生成有源码依据的系统概览和导航，同时按[测试工作区初始化](../project-develop/references/verification-assets.md#first-initialization)创建或补齐项目测试目录、共享产物目录和运行说明；已有内容只补缺失，不覆盖用例或配置。 仅对已授权启用严格检查的 Codex 项目，按[用户级钩子](../project-develop/product-dev-rules/docs/agents/roles.md#codex-用户级派发检查)登记项目，首次注册时完成信任。 |
| 问答、只读调查或审计 | 按需完成，只读范围不进入实施或发布。 |
| 明确、局部、可逆的小改动 | 复述后依适用的确认规则修改并做必要验证，无须另外生成规格或拆票。 |
| 范围清楚的功能、修复、重构、评审或验收 | ponytail full 直接推进；存在专项需求时只加载相应 pstack 技能，不顺带启用完整模式。 |
| 跨子系统设计未定、复杂状态/并发协调或多阶段迁移等复杂任务 | 读取[项目适配](../project-develop/references/skill-dispatch.md)，切换为完整 poteto-mode 主导；保留用户所选阶段。 |
| 已有产物的目标环境部署或回退 | 使用 [project-deploy](../project-deploy/SKILL.md)，按既有授权核对目标及操作范围。 |
| 开发后发布 | 确定范围时记录本次变更触发的必验项，完成开发验收、必要评审及[本地交接校验](references/handoff.md)后交付产物；部署另循上行入口。 |

必要编译、真实业务结果、独立评审和授权边界以[项目适配](../project-develop/references/skill-dispatch.md)为准；不能因入口简化而省略。主会话按[风险与完成条件](../project-develop/references/skill-dispatch.md#acceptance-and-closure)判断是否初审。初审后由原实施者修复，主会话核实证据。仅符合[本地验证条件](../project-develop/product-dev-rules/docs/agents/roles.md#普通修复的本地验证)的普通修复可在本地关闭，其他情况按统一完成条件补证或独立复评。本地必验和已知阻断问题的修复验证通过后，按各自授权执行本地提交和开发分支推送，保留待审项。项目或用户明确要求先评审的操作仍须满足该条件。所有模型沿用原任务账本，以实质进展决定是否继续。工作流不设次数、累计 Token 或累计时间上限。保留单次超时，遵守宿主限制和用户授权。满足完成条件后直接交付，保留未完成及下游仍需的材料。

已有授权内按[自主执行与最小人工交接](../project-develop/references/skill-dispatch.md#autonomous-execution-and-minimal-handoff)恢复问题。验证前、复验和收尾按[验证资产规则](../project-develop/references/verification-assets.md)复用证据、准备样本和保护共享输出。

[project-develop](../project-develop/SKILL.md) 作为兼容开发入口使用同一适配。维护本技能时按[保留约束与回归选择](references/workflow-foundation.md)验证，项目具体约定继续归项目文档。
