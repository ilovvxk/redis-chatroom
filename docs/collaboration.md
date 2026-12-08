# 协作开发记录

本文件由协作者 `xuk-xenia` 在 `feature/test` 分支提交，用于记录本仓库的双人协作流程。

## 账号与分工

| 账号 | 角色 | 职责 |
| --- | --- | --- |
| `ilovvxk` | 仓库主人 | 邀请协作者、审核并合并 PR、维护 main |
| `xuk-xenia` | 协作者 | 接受邀请、克隆仓库、在 feature 分支开发并发起 PR |

## 协作流程

1. 仓库主人在 Settings → Collaborators 邀请 `xuk-xenia`（push 权限），对方接受邀请。
2. 双方各自配置 Git 署名：主号使用全局配置，协作者在本克隆内使用局部 `user.name` / `user.email`，同一台电脑互不干扰。
3. 协作者克隆仓库并新建 `feature/test` 分支，不直接在 main 上开发。
4. 协作者提交本文件并推送 `feature/test`，推送使用协作者账号的 SSH 密钥授权。
5. 在 GitHub 新建 Pull Request：base 为 `main`，compare 为 `feature/test`。
6. 仓库主人审核后 Merge pull request。
7. 合并完成后双方各自 `git switch main && git pull origin main` 同步主分支。
8. 使用 `git log --oneline --graph --all` 查看分支与合并记录。
