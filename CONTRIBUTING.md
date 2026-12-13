# 贡献指南

## 首次提交前

从当前 main 新建分支。历史署名已迁移到 GitHub 隐私邮箱，旧克隆请先备份本地变更，再重新克隆并移植自己的修改。不要合并或推送旧历史。

在 GitHub Settings → Emails 查看账号对应的 noreply 邮箱。将下面两处占位符替换为公开署名和隐私邮箱。仓库已有 Git hooks 时请先检查并合并原有逻辑。

```sh
git config --local user.name '公开署名'
git config --local user.email 'GitHub 隐私邮箱'
python3 -m venv .venv
. .venv/bin/activate
python -m pip install detect-secrets==1.5.0
git config --local core.hooksPath .githooks
python scripts/check_commit.py
```

提交时保持虚拟环境激活。钩子会检查 Git 身份和暂存快照，拒绝常见个人邮箱、本机路径、运行数据和疑似密钥。CI 还会检查历史提交邮箱。请自行复核提交说明、公开署名和图片内容，特别是账号、密钥及会话正文。

## 提交前验证

使用 Python 3.11 或更新版本。在仓库根目录执行以下检查，测试默认使用隔离数据和 Mock 模型。新增模块和函数需遵循现有中文注释规范。

```sh
python -m pip install -e '.[dev,observability]' ruff==0.17.7
ruff check .
ruff format --check .
python -m pytest -q
```

提交前运行 `git diff --cached --check`，PR 中说明变更目的、验证结果及未覆盖项。安全问题请参阅 [安全说明](SECURITY.md)。
