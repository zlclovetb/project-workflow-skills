# 架构与入口

本页依据 2026-12-04 导入的三个技能目录核对，对应 Git 标签 `baseline-before-generalization`。

| 入口 | 职责与调用路径 |
| --- | --- |
| [project-workflow](../../project-workflow/SKILL.md) | 读取目标项目规则，通过[任务适配](../../project-develop/references/skill-dispatch.md)完成需求复述与分流。 |
| [project-develop](../../project-develop/SKILL.md) | 兼容开发入口，复用同一份任务适配。开发侧维护[角色配置](../../project-develop/agents/roles.json)和按需接入的[产品共享规则](../../project-develop/product-dev-rules/README.md)。 |
| [project-deploy](../../project-deploy/SKILL.md) | 读取目标项目的运行规程和已授权范围，使用[交接约定](../../project-workflow/references/handoff.md)核对交接材料；Tomcat 部署工具在[部署脚本](../../project-deploy/scripts/tomcat_deploy.py)。 |

开发与验收使用目标项目自己的入口。任务有规格时，交付沿用既有验收编号和证据；[验收记录工具](../../project-workflow/scripts/acceptance_records.py)供交接使用。发布、回退和访问目标环境分别遵循项目授权。

技能依照宿主目录发现执行插件。建立基线时，本机插件清单为 ponytail 5.3.3 和 pstack 0.9.175；这是环境快照。按任务调用的其他技能（如 team-code-review）也由宿主提供。此仓库可独立检出三个技能和它们自带的离线测试；目标项目、宿主插件和凭据分别维护。
