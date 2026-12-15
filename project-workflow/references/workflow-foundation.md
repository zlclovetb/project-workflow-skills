# 工作流基线

来源：Damian Galarza，[My Agentic Coding Workflow: Claude Code, Codex, and Pi](https://www.damiangalarza.com/posts/2026-10-21-agentic-coding-workflow/)，2026-10-21；参考核对日期 2026-11-26。本文件保存摘要及本项目的执行约定，不是原文镜像。

文章要点：问题与范围清楚、实施与验证有证据、评审发现经核实、交付有边界。通用开发执行按任务选择 ponytail full、pstack 专项或完整 poteto-mode；F1–F6 仅保留用户约束，不再要求自有 Shape/Build/Review/Ship 步骤或额外流程台账。

## 必须保留的执行约束

以下是结合用户已确认约定落实的流程基线：

- **F1 — Shape**：新交付需求先走[需求复述与确认](../../project-develop/references/skill-dispatch.md#requirement-readback)。查明影响行为、范围和验收的未决决定，等待必要回答，复用已有确认。
- **F2 — 可追溯产物**：使用当前任务选定或项目已有的记录承接决定、依赖和验收证据；已有规格/规则编号保持稳定。用户或项目明确要求的规格/工单仍须交付；不为适配器额外强制一套模板，也不跳过项目检查。
- **F3 — Build**：只推进依赖已满足的工作，沿用项目实现与约定。验证真实可观察结果、失败路径及写入读回，不以编译、HTTP 成功或代理自述替代业务证据。
- **F4 — Review**：需要独立评审的工作由独立审查者检查，主代理核实发现；阻断问题修复后复验，按[统一完成条件](../../project-develop/references/skill-dispatch.md#acceptance-and-closure)确定本地验证或独立复评。必验失败或所需评审缺失时不得关闭工单或报告完成。
- **F5 — Ship**：按实际授权完成本地交付、提交或 PR/MR；不自动远程发布。服务器部署是额外阶段，不能替代代码交付，也不能因有配置而获得授权。
- **F6 — 连续性**：阶段交接保留规则、决定、依赖、证据及下游仍需要的产物；收尾不能删除仍在使用的材料，不能把阶段完成或清理完成当作整个任务完成。

所有实施路径共用[验收与完成条件](../../project-develop/references/skill-dispatch.md#acceptance-and-closure)。按影响范围选择必要检查，复用同一份验收记录。复杂度变化只调整组织方式，不放宽验收条件，也不重复已有效的验证。

## 维护要求

修改入口、子技能、模板或测试前，读取本文件并检查影响到 F1–F6 的哪些行为。流程定义、工具实现和项目规程分别维护，引用同一权威来源。可以替换工具、模型、跟踪平台或合并重复说明，但保留以上约束；改变已确认流程必须明确交由用户决定，不能静默削弱。

修改后按实际影响选择下表中的行为验收，记录选择依据、结果及未覆盖项。回归命令的 `--output` 指向本次运行的新目录；从检查点续跑时将旧目录作为输入，输出另存。既有证据仍适用时复用；加载或格式检查不等于流程验收。脚本路径从 `project-develop/scripts/` 解析。

| 本次变化 | 必要验证 |
| --- | --- |
| 开发与部署交接、必验清单或版本兼容 | 在 `project-deploy/scripts` 运行 `python -B -m unittest test_tomcat_deploy test_handoff_legacy_cli test_acceptance_ids_cli`，覆盖旧交接和按编号读取原证据的两端校验、执行前复验。验收定义、工单分配或原始结果读取改变时，在 `project-workflow/scripts` 同时运行 `python -B -m unittest test_acceptance_records`。 |
| 仅措辞、链接或既有规则的入口路由，行为不变 | 技能格式、引用/锚点及实际 CLI 加载；复用未失效的行为证据，不重复完整回放。 |
| 角色配置或角色加载、映射、传参、优先级调度规则 | 按[角色按需回归](../../project-develop/product-dev-rules/docs/agents/roles.md#按需回归)默认选择 `test_workflow_roles.py --case integration`，以 `--role <受影响角色>` 和 `--output <新证据目录>` 限定范围；direct 仅用于独立诊断或其分支变更，不作为例行追加。纯解析/断言修改复用适用原始记录重验；触发/选择逻辑用本地测试，未变不跑，不纳入普通开发或每次验收。 |
| 委派、文件隔离、附加审查或记录方式（角色选模和传参见上行） | 用 `test_workflow_dispatch.py --case <场景> --output <新证据目录>` 选择受影响的场景。委派决策用 `delegation` 核对真实子任务的交付，并用 `implementation` 验证明确定界的小改可由一人完成。验收中追加权限修复用 `acceptance-review` 验证缺少最终复评时保持待验。验证评审恢复时，用 `--case acceptance-review-ready --from-acceptance <已通过的 acceptance-review 案例目录>` 接续同一补丁，复用编译与业务回执。静态审查、证据复用和必验失败分别用 `review`、`trace`、`gates`。涉及完成判断时包含 `gates`。 |
| ponytail/pstack 模式选择、设计、并行集成和精简评审 | 见技能仓库 `Playwright-tests/README.md` 的复杂任务回归。用 `test_workflow_complex.py` 按影响选 C01–C08，核实实际加载、测量、委派和集成结果。变更完成条件同时运行 `test_workflow_dispatch.py --case gates`。 |
| 架构文档初始化、读取和按变更维护 | `test_workflow_architecture.py` 显式选择受影响的 `--case init`、`--case update` 或 `--case no-impact`，并指定 `--output <新证据目录>`；验证实际内容、来源引用和无关文档保护，普通开发不自动跑此回归。纯引用/断言变化复用有效记录。 |
| 首次初始化的测试目录创建与已有测试工程保护 | 复用 `test_workflow_architecture.py --case init --case init-existing --output <新证据目录>`，同时验证架构/测试工作区初始化、共享产物归属与已有工程保护；只改其中一分支时选择对应case，不与上行重复回放init。普通开发、用例增改和收尾不自动触发。 |
| 需求复述、澄清、轻量分流或拆票 | 选择 `test_workflow_shaping.py` 的受影响场景。`windows` 检查项目分级和时长优先级，`simple`、`hold` 检查单次输入宿主的复述、等待与确认续做；`confirmed` 检查已确认范围。活动回合的计时或中途回复行为改变时，用可发送中途输入的会话分别实测到期写入和回复后的实际结果。修改判定时运行 `test_workflow_outcome_contracts.py`。 |
| 验证资产复用、归属分层、去重与归档规则 | 复用 `test_workflow_cleanup.py --case assets --output <新证据目录>` 验证稳定入口、业务/子功能归属、迁移后的模块引用和索引更新、重复副本处理；只读边界变化时加 `--case read-only`。仅这些技能规则或回归脚本改变时选此场景，普通开发、业务测试增改及目录整理不触发技能回归，按项目入口发现和受影响用例验证；纯索引变化只查引用及必要既有脚本。 |
| 实施时功能测试选择、复用及覆盖缺口处理规则 | `test_workflow_verification.py` 显式选择受影响的 `--case covered`（已有覆盖原样复用）、`--case gap`（扩充原脚本）、`--case no-entry`（新增所属功能入口）或 `--case blocked`（前提缺失保留未验收），指定 `--runtime <已有node_modules>`、`--output <新证据目录>`；脚本不安装依赖、不访问应用、不代表真实页面验收。仅相关规则或该测试实现改变时按需运行，普通开发不触发；可复用有效原始事件和未失效结果，禁止与 cleanup 场景重复验证同一行为。 |
| 开发或部署资料收尾、增量复评 | `test_workflow_reuse_contracts.py` 离线核对清理前后部署端能否使用原交接，以及复评能否保留有效独立证据、刷新受影响结论。实际收尾行为变化选 `test_workflow_cleanup.py` 对应场景。 |
| 自主恢复、工具缺口及最小人工交接 | 在 `test_workflow_autonomy.py --output <新证据目录>` 选受影响的 `--case`。普通用户请求下，`samples` 验证旧样本失效后的自主准备和清理，`reuse-running` 验证复用同版本证据及现有实例、只补缺失验收。样本管线的离线检查用 `--check-samples-local`，读写授权和规则刷新分别用 `sample-readonly`、`sample-refresh`。启停顺序、未决启动和残留恢复分别用 `idea-managed`、`ambiguous`、`stuck-local`；工具缺失和本地恢复用 `capability-gap`、`recoverable`；确需人工以及高代价新环境用 `blocked`、`costly`。CLI 回放使用隔离服务；项目运行控制变更另用对应脚本测试及真实只读入口核对。 |
| 规格、依赖、状态关闭、交付的跨阶段契约变更，重大改版或无法隔离影响 | `test_workflow_loop.py` 完整回放，并补充受影响的澄清或收尾场景；重大发布前保留全链路回归。 |

场景选择不能绕过必验失败、独立评审缺失或授权边界。定向结果不足时扩大覆盖，不用限制运行次数宣称通过。脚本按实际文件、编译/业务结果和交付状态断言，不以匹配规则原文或技能哈希代替行为验证。仅检查器、解析或断言修复时优先重放已有原始事件和产物；证据不足或实际行为改变才重跑受影响的CLI场景，不因回归脚本变化默认再发起模型调用。
