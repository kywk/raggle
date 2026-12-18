# 工作追蹤

[主規範](../AGENTS.md)

1. 依[任務表](../docs/tracking/tasks.md)確認任務編號、依賴和完成條件。跨階段排程見[實作計畫](../docs/tracking/implementation-plan.md)。
2. 依[驗收命令](verification.md)執行對應情境。交接記錄列出任務與驗收編號、分支及 commit、執行命令與結果、決定、待辦和阻塞。不另存已結束 wave 的交接檔；現況寫入任務表的進度註記，跨 repo 交接以 CP 後端 `docs/cowyao/handoff.md` 為準。
3. 使用 worker 派工時，在各自工作樹根目錄更新 `pm-progress.json`。填寫 `stage`、UTC 格式的 `updatedAt`、`readyForIntegration`、含命令與結果的 `validation`、`decisions`、`blockers`。依派工規則回報進度。進度檔保留在本機，公開交接只引用合成重播證據。
