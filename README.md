# Personal Memory V3

## 发给 Agent 一句话

复制下面整行，发给能在你电脑上执行命令的 Agent。

```text
请从 https://github.com/zzyzuoyi-lab/Personal-Memory-V3 安装 Personal Memory V3，按 INSTALL.md 运行 install.py setup，我授权你核对当前登录的 GitHub 个人账号后在该账号下新建独立私有仓库，仅上传干净模板并初始化空库，不导入旧资料，接入当前助手，验证后给我私库链接和 ChatGPT 自定义指令，并提醒我粘贴到 Chat。
```

**安装脚本会在你自己的 GitHub 账号下新建私有仓库**，默认名为 `personal-memory-store`。遇到重名会另选新名字，保留已有仓库。脚本会核对登录账号、仓库所有者、数字 ID 和私有状态。核验失败就停止，不会继续初始化。

也可以[自行安装](INSTALL.md#本人运行)。准备好依赖并登录 GitHub CLI 后，运行 `python install.py`，选择新目录并确认自己的登录名。成功后脚本会给出私库链接、三份指令的位置和 ChatGPT 设置提醒。这个公开仓库只提供模板，安装时不会导入你的历史资料。

## 使用个人记忆

让不同的 AI 助手在回答前查到同一份经过审核的记忆。用户能回看依据、修改结论、撤回素材，也能只在本轮使用一条新要求。

安装完成后，选一份 Agent 为你生成的指令，粘贴到 ChatGPT 的「设置 → 个性化 → 自定义指令」并保存。

| 自定义指令 | 适合的使用方式 |
| --- | --- |
| [十二节完整版](chatgpt/custom-instructions.zh-CN.txt) | 持续检索，授权自动提交有长期价值的素材，要求回读和补交 |
| [精简版](chatgpt/compact.zh-CN.txt) | 输入框较短，保留相同授权与规则 |
| [只读版](chatgpt/read-only.zh-CN.txt) | 只查现有记忆，禁止保存和反馈 |

**启用前请注意**，前两份指令都带有自动采集授权。标准 [ChatGPT GitHub 应用](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt) 只读。实际提交需要当前会话另有受信任且已获授权的写入工具。只安装本地 MCP 无法让网页 Chat 自动获得它。回读前不得报告已同步。

## 使用入口

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 在 ChatGPT 中先检索再回答 | [接入指南](v3/RUNBOOK.md) · [可复制的自定义指令](chatgpt/custom-instructions.zh-CN.txt) |
| 接入支持 MCP 的本地助手 | [个人记忆技能](skills/personal-memory/SKILL.md) · [运行服务](v3/RUNBOOK.md#本地助手) |
| 审核素材或正式记忆 | [管理技能](skills/memory-admin/SKILL.md) · [数据协议](v3/PROTOCOL.md) |
| 了解工程实现 | [检索](v3/retrieval.py) · [记忆事务](v3/shared_memory.py) · [素材服务](v3/source_service.py) · [存储](v3/repository.py) |

## 系统如何工作

```mermaid
flowchart TD
    Q["问题"] --> R["核验私库、代码版本与本轮数据提交"]
    R --> I["根索引 → 领域 → 主题摘要"]
    I --> C["按需核对正式卡、版本和适用条件"]
    C --> A["结合当前对话回答"]
    I -->|无关或空库| A
    S["获准记录的事实或摘要"] --> SQ["素材待审"]
    SQ -->|审核通过| E["可核对的证据"]
    K["长期知识或已获认可的方法"] --> MQ["记忆待审"]
    MQ -->|逐项审核| M["正式卡与修订历史"]
    M --> I
    M -.按修订关联.-> E
```

- **两条审核路径**。事情的经过可以作为素材。把某种做法列为今后的个人规则，需要本人明确认可具体方法和边界，再交给管理端审核。
- **两种读取方式**。ChatGPT 用有权访问私库的 GitHub 工具按路径读文件。本地助手通过 MCP 调用检索、核证和审核工具。每次检索固定一个数据提交，避免把两个版本混在一起。
- **三个权限范围**。只读端查询，普通端可按授权提交候选和反馈，管理端维护正式记忆。工具分工不能替代账号、设备和仓库权限隔离。
- **两个分支**。在使用者自己的私库里，`main` 提供核准代码，`memory-data` 从两个空索引独立开始。SQLite 保存本机缓存和待发项，可能含敏感信息。

## 离线体验

使用 Python 3.12，在解压后的项目根目录运行。第一次安装依赖需要访问软件包源。安装完成后，下面的预演和测试不需要 GitHub 账号、网络或真实资料。

```sh
python -m venv .venv
```

在 PowerShell 使用 `.\.venv\Scripts\Activate.ps1`，在 macOS 或 Linux 使用 `source .venv/bin/activate`。随后运行以下命令。

```sh
python -m pip install -r v3/requirements.txt
python v3/init_data.py
python v3/verify.py
```

预演输出 `"writes": false`，根索引中的 `domains` 和目录中的 `entries` 都是空数组。测试使用临时目录和虚构输入。[集成测试](v3/tests/test_portable.py) 会让三个 MCP 端依次检索、提交、审核和回读，再沿 GitHub 文件路径核对同一张卡。

## 开始使用

先看 [部署与验证指南](v3/RUNBOOK.md)。默认配置保留占位符，不能直接连到任何人的仓库。只需阅读时可停在只读模式。保存、持续采集和管理操作都要另行明确授权。

公开问题单、截图和运行日志请只用合成输入。切勿把配置完成的私库、个人自定义指令、缓存文件或数据分支推回代码模板。归档和逻辑撤回会保留历史，敏感数据应在进入 Git 前排除。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。
