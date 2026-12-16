# 产品开发规则

本目录保存可选共享开发规则。通用流程由当前安装的 `project-workflow/SKILL.md` 提供，项目按需引用本目录。模块、源码参照、检索工具、运行配置和测试夹具等项目专有约定由各仓库维护。

- [AGENTS.md](AGENTS.md) 定义编码、模块、数据库、页面和验证约定。
- [旧工作流导航](docs/agents/workflow.md) 保留历史锚点。当前分流、独立评审与验收统一见已安装的 `project-develop/references/skill-dispatch.md`。
- [规则维护](docs/agents/rule-maintenance.md) 用于规则审计和按证据增删，按需执行。
- [角色与模型配置](docs/agents/roles.md) 说明主会话、按需委派、独立评审和原负责人续做的边界。
- [工单规范](docs/agents/issue-tracker.md) 和[领域文档约定](docs/agents/domain.md) 指导各项目维护自己的记录。
- [验收记录模板](templates/acceptance.md) 记录实际入口、业务断言、退出码、证据覆盖和环境恢复。
- [接入模板](templates/AGENTS.md) 用于产品项目根目录。
- [IDEA 与 Playwright 验收](docs/agents/idea-playwright.md)和 [Windows 沙盒排障](docs/agents/windows-sandbox.md)供选用相应工具时查阅。

## 接入产品项目

只用通用流程时直接调用 `$project-workflow`。已有 `$project-develop` 入口沿用同一规则。通用流程从技能安装目录加载，项目继续使用已有的 `AGENTS.md` 以及它引用的开发、检索、测试和运行约定。

采用同一产品的共享规则时，按以下步骤接入。共享文档中的 Markdown 链接相对文档解析。标为 `project-develop/…` 或 `project-workflow/…` 的资源，先从当前技能目录按名称找到对应的 `SKILL.md`，再从该技能根目录读取路径；submodule 和 Junction 使用同一方式。

1. 在项目根目录准备 `.product-dev-rules`。团队通过 Git submodule 分发时，将示例 URL 替换为团队仓库地址后执行：

   ```powershell
   git submodule add https://git.example.com/team/product-dev-rules.git .product-dev-rules
   ```

   已有 submodule 引用的工作区执行 `git submodule update --init .product-dev-rules`，检出项目锁定的版本。

2. 先阅读项目根目录已有的 `AGENTS.md` 及其相关文档，再与共享规则对照。项目已写明所需约定时，保留原文。确需采用共享规则时，从[接入模板](templates/AGENTS.md)仅取共享引用段落，合并到现有文件合适的位置。已有同一引用时直接沿用。禁止用模板覆盖已有 `AGENTS.md`。
3. 核对项目根目录中的共享引用和原有开发、检索、测试、运行文档链接，都能解析到预期文件。查看差异，确认原有规则仍在，只增加了所需的引用和已确认的例外。

## 共享规则冲突

- 内容一致时沿用项目已有描述，避免再粘贴一份。模块结构、检索顺序、构建命令和测试入口等项目专有事项继续由项目文档维护。
- 同一事项有不同要求时，明确适用范围。可由项目决定的差异，在现有 `AGENTS.md` 的「项目例外」中记录对应共享条款、适用范围、实际执行规则和原因，或链接到已有的同类说明。引用共享规则时一并指向这些例外。
- 涉及共享强制要求，或无法确定差异是否允许时，先与规则维护者确认，按确认结果调整共享条款或记录获准的例外。

规格、工单、源码和验证记录都放在当前产品项目中。共享规则中的代码和运行路径以该项目根目录为准，Markdown 文档链接相对于所在文档。

变更规则时，先在共享仓库提交，再在各产品项目中审核和更新 submodule 引用。
