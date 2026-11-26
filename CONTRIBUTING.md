# 贡献指南

慧瞳净界 Demo 主链路代码。5 人协作，所有改动走 PR，**禁止直接 push 到 main / sd_main**。

## 1. 分支

**开发主干是 `sd_main`（影子 main），`main` 只是发布快照。** 一律从最新 `origin/sd_main` 拉分支，命名 `类型/简短描述-工号`：

| 类型 | 用途 |
| --- | --- |
| `feature/` | 新功能 |
| `fix/` | bug 修复 |
| `hotfix/` | 线上紧急 bug |
| `refactor/` | 重构，无功能变更 |
| `docs/` | 文档、注释 |
| `ci/` | 流水线、脚本 |

禁止：多人共用同一分支、直推 main / sd_main、一个分支堆无关改动。合并后删除分支。
本阶段不设 develop 分支，feature 直接合入 `sd_main`；`main` 只在发版时从 `sd_main` 快照更新。

> **注意**：`main` 是 squash 快照，与 `sd_main` 没有共同 git 祖先。禁止从 `main` 切分支——合回 `sd_main` 时会报 unrelated histories，强行 `--allow-unrelated-histories` 或 `merge -X ours/theirs` 会让所有共有文件冲突或静默丢改动。若分支已基于 `main`，先嫁接再合：
> ```bash
> git fetch origin sd_main
> git rebase --onto origin/sd_main main <你的分支>
> ```

## 2. Commit

格式 `类型(模块): 描述`，类型 `feat/fix/refactor/docs/style/test/ci/chore`：

```
feat(pipeline): 新增满溢度融合策略
fix(auth): 修复空 token 导致 500
docs(api): 补充推送接口字段说明
```

一条 commit 一件事；描述简洁、团队统一用中文；不写 `update`、`fix bug` 这类无意义信息。

## 3. PR 与评审

- 至少 **1 人 approve** 才能合并；核心模块（auth/pipeline/db）建议 2 人
- 单次改动尽量 **≤400 行**，大需求拆成多个小 PR
- PR 描述写清：改了什么、为什么、怎么验证
- `approve`=同意合并；`request changes`=必须修改重审；`comment`=仅建议不阻塞
- 评审只看代码不吵架；建议项可讨论，阻塞项必须改
- **CI 红了不能合并**

## 4. 提交前自检（CI 会自动跑，本地也过一遍）

```bash
python -m compileall -q app tools
python tools/check_requirements.py
```

新增依赖必须写进 `requirements.txt` 并归入正确的组；改代码前先看 `check_requirements.py` 会不会拦。

## 5. 代码约定

- 公共导出函数写注释（功能、参数、返回、异常）；私有函数复杂逻辑才加
- 命名风格统一，不混用驼峰和下划线
- **禁止硬编码配置/密钥**；配置走环境变量，示例在 `.env.example`
- 关键链路打日志、字段统一、敏感信息不打印
- 内部接口改入参/出参/必填字段：同步更新 `docs/` 并在 PR 里通知调用方，优先兼容旧参数
- 新增逻辑尽量补 UT；CI 当前只跑静态检查（UT 待 tests 纳入仓库后接入）

## 6. 路径与范围

- 本仓库只放**主链路代码**；`data/`（SQLite）、`shots/`、`samples/` 不入库
- README 放根目录，说明启动方式、环境依赖
