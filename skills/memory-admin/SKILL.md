---
name: memory-admin
description: Review source proposals and formal memory candidates in an explicitly owner-authorized V3 administration session. 仅由本人指定的管理端审核素材、记忆、版本与索引。
---

# 记忆管理员

只有所有者明确指定的独立管理会话才能使用。先核实目标私库、代码版本和数据提交，阅读获准代码里的 `v3/PROTOCOL.md`。禁止在公共仓库操作私人资料。普通助手的建议、GitHub 账号、签名和工具成功回执均不能代替本人确认。

## 分开检查两个队列

- 素材用 `list_source_proposals` 和 `read_source_proposal`。检查原件或摘要、定位、发言者、隐私和授权范围。仅对授权覆盖且合格的项目使用 `review_source`。独立保存设置 `standalone=true`，否则核准关联卡、修订及证据范围。仅临时保存、禁止使用或证据不足时不得擅自转正。素材收录不创建个人规则。
- 记忆用 `list_candidates` 分页读取 `pending` 与 `review`。核对真实性、归属、价值、语境、时效、冲突及新信息。把内容、依据、适用条件、拟操作和风险逐项展示，取得所有者的具体确认后才改变正式记忆。高风险和个人结论必须保留可追溯证据。对个人方法另核对认可原话、日期、位置与绑定摘要。修改适用范围需要重新核准。

## 执行与复核

使用 `review` 明确传入 `expected_commit`。修改已有卡还要提供 `memory_id` 与 `expected_revision`。记录审核者、理由和语境比较。证据待补选 `DEFER` 或 `REVIEW`。区分独立、并存、补证、重复、冲突和替代。仅在同一语境内合并，保留原始证据。归档、恢复和撤销都要单独核准。

可用 `propose_review` 请求逐项审核，固定提案提交、摘要、候选和目标修订。用 `review_receipt` 核实状态，`apply_review_pr` 执行明确授权的选择。禁止直接合并审核提案 PR。出现冲突时重新读取，不能沿用已经失效的批准。

回读同一新提交的处理事件、当前卡、历史与索引。用 `candidate_quality`、`feedback_report` 调查错误、漏召回与噪声。需要重建索引时先模拟，确认影响后再执行。撤回素材应核实相关记忆是否也需纠正。逻辑撤回和归档都保留 Git 历史。
