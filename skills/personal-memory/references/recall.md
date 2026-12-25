# 从问题到证据

1. 先用少量不含隐私的关键词。明确项目名时用 `locate_project(entity=...)`，多义同名先消歧。单问用 `recall`，同条件多问用 `recall_batch`，每批最多 24 问。留意 `limited` 和 `next_index`，续页时重新核对版本。
2. 核对 `commit`、`freshness`、类型、范围和时间。`fresh` 表示本次查过远端，`snapshot` 表示在允许时限内复用，`stale` 表示离线旧数据。要核实新修订、撤回或最新结论，用 `max_age_seconds=0` 并检查确实返回 `fresh`。不可把旧快照当最新状态。
3. 优先读 1–3 个相关结果。用返回的 `id`、`path`、`revision` 调用 `read_memory`，传 `expected_commit` 和 `expected_revision`。只展开必要段落。需要过去版本时显式设置 `include_history`，标明历史时间。发生 `conflict` 则重新检索。
4. 多类型任务用 `task_context`，给定 `needed_types` 和 `strategy="scoped"`，带上本轮明确要求。覆盖旧偏好时传 `override_preference=true` 及 `current_instruction`。对截断、范围缺失和不适用记录保持谨慎。
5. 获准核证时，先按记忆 ID 和修订号调用 `list_memory_sources`，再按片段 `read_source`。需要独立探索素材时，先核对授权，使用 `search_sources` 或 `search_sources_batch` 及 `explore=true`。不得用一次素材命中推断个人规则。

只有 GitHub 时，沿 `index/root.json`、领域、主题、正式卡逐层访问，始终固定本轮数据提交。核对同一 ID、修订号、有效性、来源、确认和适用范围。无关领域不展开。不得把 GitHub 搜索摘要、归档、待审或撤回记录当成现行依据。
