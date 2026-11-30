# 首輪跨產品整合交接

公開整合使用 Python 3.13，Bloodhound 使用 JDK 21。Dogstack、Bloodhound 與 Charlotte 各通過 21、31 與 21 項測試。

- Bloodhound 以合成服務重播欄位反查。報告達上限時須保留截斷標記。
- Charlotte 以 C1 至 C6 驗收候選 trace、時間線、部署版本、受限補查、遮罩及離線報告。部署端仍須設定 ELK、授權、事件欄位與模型，並以歷史結案紀錄驗收。
- 服務端可依快照指南整合 CI/CD。本輪僅在本機驗證，未修改試點服務的正式 pipeline。
