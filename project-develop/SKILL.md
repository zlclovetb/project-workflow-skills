---
name: project-develop
description: "Compatibility entry for project-workflow's ponytail/pstack task router; preserve project rules, execution preferences, authorization and required acceptance."
---

# Project develop

本入口直接使用[项目适配](references/skill-dispatch.md)分流任务，不另行运行自有开发流程。默认 ponytail full，按需调用 pstack 专项技能，复杂任务才切换为完整 poteto-mode 主导。先读取项目 AGENTS.md 及当前任务需要的规范。

问答和只读任务保持原范围。新的交付需求先执行[需求复述与确认](references/skill-dispatch.md#requirement-readback)，明确的小改动随后直接实施并验证。其余任务按适配选择必要专项或复杂模式，保留已确认决定、工具优先级、授权和完成条件。开发、本机验收及目标环境发布分别处理；发布使用 [project-deploy](../project-deploy/SKILL.md)。

首次初始化、架构调查/设计及可能改变架构的修改，读取[架构知识维护](references/architecture-docs.md)：先用现有文档定位，再定向核验源码；实现和验收阶段按本次变更更新受影响章节，不默认全仓扫描或另启评审。

首次初始化项目工作流时，同时按[测试工作区初始化](references/verification-assets.md#first-initialization)创建或补齐测试与共享产物目录；已有测试工程沿用其位置和配置，不重复搭建。

验证前与任务收尾按[验证资产复用与整理](references/verification-assets.md)先查项目的功能/页面验证入口，优先扩充已有场景；有复用价值的脚本、夹具与辅助器归稳定目录，按影响选验，不另建每任务脚本或全量回放。

仅按当前需要读取支持材料：Git 操作使用 [Git 交付适配](references/git-delivery.md)；本地验收使用[项目驱动适配](product-dev-rules/docs/agents/idea-playwright.md)；派发前按[角色契约](product-dev-rules/docs/agents/roles.md)选择职责，用 `scripts/role_spawn.py <role>` 从[角色配置](agents/roles.json)生成独立上下文、模型与推理强度参数，三项均显式传给子 agent 工具；已有本地规格/工单使用[记录契约](product-dev-rules/docs/agents/issue-tracker.md)。用户要求规格、拆票或术语整理时可复用现有独立技能，不将这些材料当作每项工作的必经阶段。

旧版[流程路径](product-dev-rules/docs/agents/workflow.md)只保留锚点导航。维护入口和适配时按[规则维护](product-dev-rules/docs/agents/rule-maintenance.md)验证；无需修改上游 pstack 或全局客户端配置。
