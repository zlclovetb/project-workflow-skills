# 项目开发流程技能

本仓库保存 `project-workflow`、`project-develop` 和 `project-deploy` 的可恢复版本。[架构与入口](docs/architecture/README.md) · [测试与产物](Playwright-tests/README.md)

## 首次基线

`baseline-before-generalization` 保存 2026-12-04 从用户级安装目录导入的三个技能，包含角色配置、产品共享规则、脚本和测试夹具。生成的 Python 缓存不随版本保存。仓库工作区和用户级安装目录分别维护，在仓库中切换版本不会改变当前安装。

从仓库根目录运行以下命令，在旁边的全新目录检出基线供核对。命令只读原仓库。

```powershell
git clone --no-local --branch baseline-before-generalization . ../project-workflow-baseline
```

后续改动在独立分支完成，验证对应范围后再发布标记的版本。安装时三个技能使用同一个提交；项目仓库中接入的共享规则副本按各项目约定审核、同步。
