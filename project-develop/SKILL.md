---
name: project-develop
description: "Compatibility entry for project-workflow's ponytail/pstack task router; preserve project rules, execution preferences, authorization and required acceptance."
---

# Project develop

兼容入口。读取项目 AGENTS.md，进入 [project-workflow](../project-workflow/SKILL.md)，共用[需求复述与确认](references/skill-dispatch.md#requirement-readback)、任务分流、首次初始化及[交付规则](references/skill-dispatch.md#delivery)，按[进度与复用](references/skill-dispatch.md#progress-and-reuse)沿用已有负责人、验收项与证据。明确批准的方案沿用原授权。

需要委派时查[角色契约](product-dev-rules/docs/agents/roles.md#配置和调用)，仅读取相应[角色配置](agents/roles.json)。其他任务按需查[记录契约](product-dev-rules/docs/agents/issue-tracker.md)、[验证资产](references/verification-assets.md)或 [Git 交付适配](references/git-delivery.md)。用户要求规格、拆票或术语整理时可复用宿主的独立技能。

旧版[流程路径](product-dev-rules/docs/agents/workflow.md)只保留锚点导航。维护入口和适配时按[规则维护](product-dev-rules/docs/agents/rule-maintenance.md)验证；无需修改上游 pstack 或全局客户端配置。
