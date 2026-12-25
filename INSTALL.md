# 安装 Personal Memory V3

首次安装用 `install.py setup`。脚本负责核对账号、创建私库、上传模板、初始化空库和生成客户端配置。不要在调用前手动建库、克隆私人资料或向这个公开项目推送。已有私库的使用者见下方「已有私库或安装中断」。

## 本人运行

准备 Git、Python 3.12 和 GitHub CLI。使用干净的公开项目副本，在项目根目录创建并激活虚拟环境。若尚未登录，使用 `gh auth login --hostname github.com` 完成本人登录。不要在对话中提供令牌。

```sh
python -m pip install -r v3/requirements.txt
python install.py
```

输入一个还不存在的目录，放在所有 Git 工作区外。脚本会展示实际登录的 GitHub 个人账号、账号 ID 和拟建仓库。核实是自己后输入登录名，回车留空则取消。默认库名为 `personal-memory-store`。同名时依次尝试 `-2` 到 `-10`，绝不复用同名旧库。如需指定新名字，可用 `python install.py setup --name my-memory`。

## 让 Agent 安装

只有用户明确授权在自己当前的 GitHub 个人账号下建私库、上传干净模板并初始化时，才运行以下流程。复制 [首页的安装口令](README.md#发给-agent-一句话) 即可表达上述范围。安装本身不授予素材采集、管理端或外发权限。

1. 使用已核实的公开版本。检查 `gh auth status --hostname github.com` 与 `gh api --hostname github.com user --jq .login`，确认登录账号正是用户授权的本人账号。多人共用机器、代理身份或账号不明确时，请用户核实。凭据由本人在官方客户端配置。
2. 在用户选定的位置准备专用虚拟环境，避免覆盖已有配置。在模板根目录用该环境的 Python 安装依赖，运行 `python v3/verify.py` 做离线验证。
3. 把下面的 `LOGIN` 换成已核实的本人登录名，`NEW_DIRECTORY` 换成位于仓库外的新目录。使用同一个解释器。不要向脚本传入其他仓库所有者、组织或访问令牌。

```sh
python install.py setup --confirm-owner LOGIN --dest "NEW_DIRECTORY"
```

4. 检查退出码、`private_entry_verified`、仓库链接、代码与数据提交。出现错误先核查实际状态，不自行更换账号或切换到手工建库。只向本人展示结果。
5. 从 `client/mcp.json` 读取普通端启动配置，按当前宿主支持的方式备份并合并该项，保留其他服务和用户设置。按宿主授权规则安装 `store/skills/personal-memory`。不要自动安装管理技能或添加 `--admin`。只读场景加 `--read-only`。
6. 在新 MCP 会话核实有 `recall`、没有 `review`，执行 `recall(question="空库连通性检查", max_age_seconds=0)`。应返回 `fresh`、与初始化一致的数据提交和空结果。不要写测试记忆。不支持接入或需要重启时，明确告诉用户哪些步骤尚未完成。

## 脚本做了哪些检查

- 账号必须是 github.com 返回的个人用户。只在该账号下创建非 fork 私库。脚本对照登录名、账号数字 ID、仓库全名和仓库数字 ID，并同时要求 `private=true` 和 `visibility=private`。账号或仓库身份变化、状态未知均中止。
- 只从发布清单构建独立的本地代码提交，按文件核对内容。确认远端是刚创建的空私库后才推送 `main`。不复制原项目的 Git 历史、缓存或账号凭据。
- 比对远端代码提交及配置，再创建独立的 `memory-data` 数据分支。每次写入数据前复核归属与私有状态，回读两个空索引后才生成客户端文件。不会重置已有数据分支。
- `store/` 是使用者的私人代码副本，`client/` 是独立的本机配置目录。脚本不会直接改动宿主设置或 ChatGPT 个性化设置。不要将这些文件发回公共项目。

## 最后提醒本人完成 Chat 设置

将输出中的 `repository_url`、`client_files` 和 `next` 交给本人。请在 ChatGPT 设置中连接 GitHub，只授权自己的新私库。打开「设置 → 个性化 → 自定义指令」，保留原有设置，从下方选择一份，复制内容、粘贴并保存。

| 本机文件 | 适用场景 |
| --- | --- |
| `client/chat-full.txt` | 完整十二节指令，含长期有效素材自动提交授权 |
| `client/chat-compact.txt` | 较短输入框，含同样的素材授权 |
| `client/chat-read-only.txt` | 只检索，禁止提交和反馈 |

开新对话询问实际核验的代码提交、数据提交和索引路径。标准 GitHub 应用只读。实际提交需要该对话另有受信任且经授权的写入工具。不要把生成的个人提示词放进公开项目。

## 已有私库或安装中断

- 已有数据仓库不要重新运行 `setup`。中断后检查输出中提到的账号、目标仓库及安装目录。脚本不会删除、公开或覆盖任何仓库。若创建请求超时，先在 GitHub 核对仓库是否已创建。
- 已有同一私人副本和已核准的 `main`，但确认还没有数据分支，可在该副本按 [手动初始化步骤](v3/RUNBOOK.md#准备私人副本) 恢复。不要重复初始化已存在的数据。
- 只需重新生成客户端文件时，在经过核准的私人副本运行 `python install.py connect --protocol-sha CODE_SHA --dest "NEW_CLIENT_DIRECTORY"`。替换为已核实的完整提交 SHA 和新目录。
- `prepare` 仍可用于只生成本地副本。它与 `connect` 都不会创建远端仓库。
