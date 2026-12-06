# FR-20261206-public-sanitize『公開版去敏』

## 1. 改了什麼
- 移除內部交接文件 `HANDOFF.md` 與退役說明 `NOTE-RETIRED.md`（含主機商名稱、主機路徑與雲端備份位置）。
- `Docs/推送介面與維護.md` 的「維護範圍」改成通用佔位字（安裝目錄、資料目錄、連接埠），移除與同主機其他服務相關的說明。
- `Docs/FR/ARCHIVE-2026.md` 中涉及同主機其他服務的核對細節與內部證據位置改寫為通用說法；`Docs/FR/ACTIVE.md` 更新為無進行中修訂。
- `deploy/btc-observatory.service` 加上「範例，請依安裝調整路徑」註解。
- `tests/test_recorder.py` 一個測試用網址字串改用字串串接寫法（行為相同），避免掃描器誤判成信箱。
- 新增 `README.md`、`LICENSE`（MIT）、`.env.example`，更新 `.gitignore`。

## 2. 為什麼要改
準備以全新歷史公開為 `rabbitvillage/btc-observatory-clean`，必須移除主機、維運與內部交接資訊。

## 3. 修改前行為
程式行為：同修改後。文件含部署主機的實際目錄、連接埠、與其他服務的關係及退役備份位置。

## 4. 修改後行為
程式邏輯、預設參數、API 與資料格式完全不變。文件只保留通用部署說明。

## 5. 影響檔案
`HANDOFF.md`（移除）、`NOTE-RETIRED.md`（移除）、`Docs/推送介面與維護.md`、`Docs/FR/ARCHIVE-2026.md`、`Docs/FR/ACTIVE.md`、`deploy/btc-observatory.service`（僅註解）、`tests/test_recorder.py`（字串寫法）、`README.md`、`LICENSE`、`.env.example`、`.gitignore`、本檔。

## 6. 對交易、下單、風控、資料判斷的影響
無。本專案本來就沒有交易／下單功能；資料採集、保存與計算邏輯均未修改。
