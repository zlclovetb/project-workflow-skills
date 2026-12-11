---
name: project-workflow
description: "Task router and rule adapter: default to ponytail full, use focused pstack skills as needed, and reserve full poteto-mode for complex work; preserve project constraints, authorization and acceptance."
---

# Project workflow

本技能只做任务分流和规则适配，不维护自有开发生命周期。默认 ponytail full；具体问题按需使用 pstack 专项技能，复杂任务才由完整 poteto-mode 主导。每个任务只有一个流程主导，选择与切换按[项目适配](../project-develop/references/skill-dispatch.md#select-and-execute)执行。

先读项目 AGENTS.md 及本次需要的规程。新的交付需求先按[需求复述与确认](../project-develop/references/skill-dispatch.md#requirement-readback)给用户纠正的机会，再进入相应阶段。已有确认、记录、证据和授权继续沿用。

准备派发子 agent 时，先按职责从[角色配置](../project-develop/agents/roles.json)取值。运行 `python <project-develop>/scripts/role_spawn.py <role>` 生成 `spawn_agent` 调用模板。将模板的 `fork_turns`、`model`、`reasoning_effort` 作为工具顶层参数，保留模板中任务名的 `workflow_<role>__` 前缀，并在消息的角色行之后追加任务说明。独立评审使用 `architect`，用户明确指定的设置在其授权范围内优先。

| 目标 | 执行入口 |
| --- | --- |
| 首次初始化项目工作流 | 按[架构知识维护](../project-develop/references/architecture-docs.md#first-initialization)生成有源码依据的系统概览和导航，同时按[测试工作区初始化](../project-develop/references/verification-assets.md#first-initialization)创建或补齐项目测试目录、共享产物目录和运行说明；已有内容只补缺失，不覆盖用例或配置。 Codex 的派发检查按[用户级钩子](../project-develop/product-dev-rules/docs/agents/roles.md#codex-用户级派发检查)登记项目，首次注册时完成信任。 |
| 问答、只读调查或审计 | 按需完成，只读范围不进入实施或发布。 |
| 明确、局部、可逆的小改动 | 复述后依确认窗口结果修改并做必要验证，无须另外生成规格或拆票。 |
| 范围清楚的功能、修复、重构、评审或验收 | ponytail full 直接推进；存在专项需求时只加载相应 pstack 技能，不顺带启用完整模式。 |
| 跨子系统设计未定、复杂状态/并发协调或多阶段迁移等复杂任务 | 读取[项目适配](../project-develop/references/skill-dispatch.md)，切换为完整 poteto-mode 主导；保留用户所选阶段。 |
| 已有产物的目标环境部署或回退 | 使用 [project-deploy](../project-deploy/SKILL.md)，按既有授权核对目标及操作范围。 |
| 开发后发布 | 确定范围时记录本次变更触发的必验项，完成开发验收、必要评审及[本地交接校验](references/handoff.md)后交付产物；部署另循上行入口。 |

必要编译、真实业务结果、独立评审和授权边界以[项目适配](../project-develop/references/skill-dispatch.md)为准；不能因入口简化而省略。满足完成条件后直接交付，保留未完成及下游仍需的材料。

已有授权内自主推进，发现环境或工具问题先按[自主执行与最小人工交接](../project-develop/references/skill-dispatch.md#autonomous-execution-and-minimal-handoff)调查并执行可行恢复；缺少工具接口时先复用或维护脚本、补充适配并验证，不把常规技术工作交给用户。高代价、扩大范围或破坏性操作先说明影响并取得确认，保留既有授权及工具强制审批边界。请求人工处理前重新核对当前入口及相关规程，按最新规则排除可自行修复的前提；验收样本准备见[验证资产规则](../project-develop/references/verification-assets.md#prepare-acceptance-prerequisites)。确有能力或授权阻塞时保留待办，只请求最小人工动作；人工完成后先读回状态，再继续原任务。

本机服务操作从项目验收文档进入其运行手册。实例归属、操作命令和失败恢复以该手册为准；沿用[既有授权与人工交接边界](../project-develop/references/skill-dispatch.md#autonomous-execution-and-minimal-handoff)。

按[验证资产规则](../project-develop/references/verification-assets.md#select-before-writing-or-running)选择和复用验证。首次或重跑昂贵验收前先验证运行版本、配置、依赖及代表性样本；复验前说明原证据为何不能复用。同一工作区共享输出的测试、编译、打包串行执行。验证资产和收尾按该规则归档。

[project-develop](../project-develop/SKILL.md) 作为兼容开发入口使用同一适配。维护本技能时按[保留约束与回归选择](references/workflow-foundation.md)验证，项目具体约定继续归项目文档。
