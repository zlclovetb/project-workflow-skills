# 架构与入口

维护流程时先读[设计原则与执行约束](../../project-workflow/references/workflow-foundation.md#设计原则)，再按[维护要求](../../project-workflow/references/workflow-foundation.md#维护要求)选择回归场景。三个技能的初始版本见 Git 标签 `baseline-before-generalization`。

| 入口 | 职责与调用路径 |
| --- | --- |
| [project-workflow](../../project-workflow/SKILL.md) | 读取目标项目规则，通过[任务适配](../../project-develop/references/skill-dispatch.md)完成需求复述与分流。 |
| [project-develop](../../project-develop/SKILL.md) | 兼容开发入口，复用同一份任务适配。开发侧维护[角色配置](../../project-develop/agents/roles.json)和按需接入的[产品共享规则](../../project-develop/product-dev-rules/README.md)。 |
| [project-deploy](../../project-deploy/SKILL.md) | 读取目标项目的运行规程和已授权范围，使用[交接约定](../../project-workflow/references/handoff.md)核对交接材料；Tomcat 部署工具在[部署脚本](../../project-deploy/scripts/tomcat_deploy.py)。 |

## 通用规则和工具适配

- [任务适配](../../project-develop/references/skill-dispatch.md)负责需求复述、授权、角色职责、验收与交付。[选择执行方式](../../project-develop/references/skill-dispatch.md#select-and-execute)时按依赖与协调需求调整分工。普通任务默认 ponytail full，需要专项时局部使用 pstack，持续协调的复杂任务由完整 poteto-mode 主导。[各阶段的负责人和证据复用](../../project-develop/references/skill-dispatch.md#progress-and-reuse)沿用同一任务记录。指定无人值守时按授权范围直接推进，其余确认窗口默认保持 5 分钟，项目可显式选用[分级等待](../../project-develop/references/skill-dispatch.md#requirement-readback)。
- [角色契约](../../project-develop/product-dev-rules/docs/agents/roles.md)约束独立性与必需配置，[设计与评审单次 CLI](../../project-develop/scripts/architect_run.py)为 architect 和 reviewer 按项目和稳定任务编号登记设计、初审及复评用量，独立线程只读核对输入快照。[评审校验](../../project-develop/scripts/review_gate.py)按已验证的验收项、调用方和证据判断复用范围。[普通修复的本地验证](../../project-develop/product-dev-rules/docs/agents/roles.md#普通修复的本地验证)单独记录主会话复验结果，保留原独立结论。[候选材料](../../project-develop/scripts/review_material.py)仅在本地选取差异和调用位置。入口用 status 和 preview 规划下一步。status 分开给出评审进度和[开发保存](../../project-develop/references/skill-dispatch.md#delivery)建议，[本地回归执行器](../../project-develop/scripts/workflow_checks.py)生成可核对的验证记录。最终本地检查核对复用记录和完整交付快照。主会话负责整合交付，设计建议由 architect 提供，独立结论由 reviewer 给出。explorer、researcher、worker 按需使用[原生委派](../../project-develop/scripts/role_spawn.py)，有新增问题时优先由原负责人续做。Codex 原生派发钩子仅用于已授权登记的项目。[Git 操作](../../project-develop/references/git-delivery.md)服从项目工具选择。
- [测试初始化](../../project-develop/references/verification-assets.md#first-initialization)优先沿用既有测试工作区。本仓库继续使用 [Playwright-tests](../../Playwright-tests/README.md)。
- [通用交接](../../project-workflow/references/handoff.md)定义产物、证据和操作边界。[Tomcat 交接](../../project-deploy/references/tomcat-handoff.md)负责 WAR 校验。其他部署平台由目标项目提供对应规程和工具。

开发与验收使用目标项目自己的入口。[并行实施与集成](../../project-develop/product-dev-rules/docs/agents/roles.md#并行实施与集成)由主会话核对合并后的真实业务结果。各执行方式复用[同一套完成条件](../../project-develop/references/skill-dispatch.md#acceptance-and-closure)。任务有规格时，交付沿用既有验收编号和证据；[验收记录工具](../../project-workflow/scripts/acceptance_records.py)供交接使用。发布、回退和访问目标环境分别遵循项目授权。

技能依照宿主目录发现执行插件。建立基线时，本机插件清单为 ponytail 5.3.3 和 pstack 0.9.175；这是环境快照。按任务调用的其他技能（如 team-code-review）也由宿主提供。此仓库可独立检出三个技能和它们自带的离线测试；目标项目、宿主插件和凭据分别维护。
