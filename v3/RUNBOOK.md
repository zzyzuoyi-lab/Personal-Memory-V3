# 部署与验证

## 选择安装方式

首次使用请选 [一句话安装](../README.md#发给-agent-一句话) 或按 [安装指南](../INSTALL.md) 运行 `python install.py`。脚本自动创建并核验个人私库、初始化空库、生成客户端文件。成功后跳过下方的手动初始化，直接启用 ChatGPT。仅在分步部署或恢复中断的安装时需要手动准备私人副本。

## 准备私人副本

1. 从发布的干净文件包开始。用自己的账号新建一个空的 **Private** 仓库。只将这些模板文件放进去，使用独立 Git 历史。不要延用公开模板的远端地址。
2. 仅在私人副本的 [config.json](config.json) 把 `OWNER/PRIVATE_REPO` 改为自己的完整仓库名，大小写与 GitHub 返回值一致。保留 `main`、`memory-data` 及协议路径。提交到该私人仓库的 `main`。确定本地文件与核准版本一致，记下完整 40 位提交 SHA。下文的 `APPROVED_CODE_SHA` 都指这次代码提交。
3. 用 `gh api --hostname github.com user --jq '{login,id,type}'` 核对当前登录的个人账号。手动初始化也要求该账号拥有目标仓库。仓库必须为非 fork 私库，登录名和数字 ID 须与仓库所有者匹配。不要把令牌写进配置或提示词。
4. 按 [离线体验](../README.md#离线体验) 安装 Python 依赖并检查空布局。以下命令在项目根目录运行，先替换两个占位符。

```sh
python v3/init_data.py
```

仅在所有者决定开始使用、确认目标与空布局后，才运行下一条命令。它在**自己的私库**内创建一个无父提交的 `memory-data` 分支。已有同名分支会停止，绝不自动重置。若请求中断，先检查远端状态。

```sh
python v3/init_data.py --apply --confirm-repository OWNER/PRIVATE_REPO --protocol-sha APPROVED_CODE_SHA
```

确认返回 `verified: true`。在数据分支核对 `index/root.json` 与 `index/catalog.json` 均为空。空库能检索，但不会有命中。已有数据分支的接入者跳过创建，核实来源与版本即可。

## ChatGPT 首答前检索

1. 在支持 GitHub 的 ChatGPT 界面，进入设置中的插件或应用，连接 GitHub，仅授权自己的私有运行仓库。先确认当前对话能读取该仓库的元数据、分支与指定提交。在不同套餐、工作区和对话模式下可用能力可能不同。[GitHub 接入说明](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt)
2. 选 Agent 生成的 `chat-full.txt`、`chat-compact.txt` 或 `chat-read-only.txt` 之一。手动部署时，选 [完整版](../chatgpt/custom-instructions.zh-CN.txt)、[精简版](../chatgpt/compact.zh-CN.txt) 或 [只读版](../chatgpt/read-only.zh-CN.txt)，把仓库名、核准代码 SHA 替换成自己的值。只在 ChatGPT 的设置 → 个性化 → 自定义指令中粘贴替换后的内容，启用并保存。将其他已有指令计入客户端长度限制。[自定义指令说明](https://help.openai.com/en/articles/8096356-chatgpt-custom-instructions)
3. 开新对话，先问一个普通问题。再问“请说明本轮实际核验的代码和数据提交、读过的索引路径，以及哪些记录影响了答案”。空库应能读到根索引并报告零命中。核对真实工具记录和文件路径，不能只看模型是否自称已连接。
4. 已经有正式卡时，另开新对话，提出需要该卡才能回答的短问，问题中不提供答案。核对回复依据的 ID、修订号、适用范围与实际卡片。仅有待审候选时，不应以它作为现行依据。
5. 自定义指令在收到首条消息后引导模型调用工具，无法在发送消息前启动进程，也不能保证每次一定调用。工具不能核实私有状态或不能读 `memory-data` 的指定提交时，应报告未完成检索。不要把仓库改成公开来解决连接问题。需要稳定控制调用顺序时，可以在自己的客户端先调用 MCP 再把获准结果交给模型。

完整版和精简版授权向自己私库的素材待审区提交有长期价值的增量。希望先体验检索时选只读版。标准 GitHub 应用只读，只有同一对话另有允许写入的工具、操作权限及可靠回读能力时才可提交。只有读取能力时要说明未提交。授权文字无法赋予工具权限。GitHub 工具可能把查询词送往 GitHub，读取的片段也会进入对话。只对信任的环境启用，避免传入无关隐私。更新代码后重新审核提交，并同步更换自定义指令和本地启动参数中的 SHA。

## 本地助手

从同一核准版本复制 `skills/personal-memory` 到客户端支持的技能目录。使用客户端的 stdio MCP 设置，指定虚拟环境的 Python 可执行文件、服务器脚本和仓库外独立缓存文件的绝对路径。以下是等效命令，示例在项目根目录运行。

```sh
python v3/mcp_server.py --db ../memory-local/reader.sqlite --protocol-sha APPROVED_CODE_SHA --read-only
```

该进程通过标准输入输出等待 MCP 客户端。代码 SHA 校验比较远端指针与配置，不能证明本机文件未经改动。先使用可信副本。只读模式仍会写本地缓存。保持缓存目录仅本人可读，分账号、分实例隔离。

| 会话 | 启动参数及用途 |
| --- | --- |
| 只读 | 保留 `--read-only`，检索和核证 |
| 普通 | 去掉 `--read-only`，仅在获准后提交候选和反馈 |
| 管理 | 单独配置 `--admin` 和独立缓存，安装 `skills/memory-admin`，只向获准的管理会话提供 |

管理端可以使用 `python v3/shared_workbench.py --db ../memory-local/admin.sqlite --protocol-sha APPROVED_CODE_SHA`，在本机 `http://127.0.0.1:18769` 查看记忆队列。请勿转发端口。素材审核使用管理 MCP 工具。管理工具和浏览器工作台依赖本机账户权限，请勿在不受信任的共享环境启动。

默认使用本地词法检索。若要混合排序，`--embedding-adapter` 可指向本人审核过的本地 Python 文件。它必须定义版本明确的字符串 `MODEL_ID` 和函数 `embed(texts, query=False)`，按输入顺序返回等长数值向量列表。此文件会作为代码执行并接触查询与记忆，默认不启用，不附带模型或云服务配置。

## 出现异常时

- `blocked` 或身份不符时停止，核对授权与私有状态。`unavailable` 时不要换库。`stale` 只可标明为旧快照，不能据此确认最新决定。
- `pending_verification` 表示工具收到了写入结果，但回读未确认。先核实返回的提交与素材 ID，避免重复写入。
- `conflict` 时重新读取并复核。`pending_sync` 只表示本机待发，补发前确认原授权仍有效。素材失败要重新核对结果，不能当作已同步。
- 停用时先暂停写入，检查未发队列，再停服务或断开应用。更正正式卡用新修订，必要时审核归档或撤销。不要用强推、删除历史或重新初始化来回滚。
