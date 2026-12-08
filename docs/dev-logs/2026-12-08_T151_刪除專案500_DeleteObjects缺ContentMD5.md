# T151 🐛 後台刪除專案 500:DeleteObjects 缺 Content-MD5

**專案:** upload-program
**建立日期:** 2026-12-08 03:50
**最後更新:** 2026-12-08 04:05
**版本:** v1.1
**對應任務:** T151

---

## 計畫(動工前寫,第二條 2)

### 症狀

Benny 截圖:`POST /admin/projects/fccid-downloader/delete` → 500,trace `104d8986-376e-4b13-bfa0-88156972b87c`。

### 推定根因(VM log 尚未取得,待以 trace 確認)

`ObjectStorage.delete_prefix()` 呼叫 S3 `DeleteObjects`。

- `requirements.txt` 是相容區間 `aioboto3>=13.0,<16.0`,不是 lock 檔 → 建置時拿到新版。
- 本機實測 aioboto3 15.5.0 / botocore 1.40.61 送出的 `DeleteObjects` 標頭只有
  `x-amz-checksum-crc32`,**沒有 `Content-MD5`**(botocore 1.36 起的預設行為)。
- compose 的 MinIO 是 `RELEASE.2024-09-13T20-26-02Z`;該世代的 MinIO 對 `DeleteObjects`
  **要求 `Content-MD5`**,缺少就回 `MissingContentMD5` → `ClientError` → 500。
- 測試用 `tests/conftest.py` 的假 storage,**從未打過真的 S3 協定**,所以 700 條全綠也看不到。

受影響路徑(都走 `delete_prefix`):後台刪除專案、`DELETE /v1/projects/{slug}`、`DELETE /v1/releases/{id}`。
單檔刪除走 `DeleteObject`(不需 checksum),不受影響。

### 目標

`delete_prefix` 不再依賴 `DeleteObjects`:先列出 key,再逐一 `DeleteObject`。
不依賴任何 checksum 標頭,新舊 MinIO、新舊 botocore 都成立。

捨棄的替代方案:

- 手動帶 `ContentMD5`:要賭 botocore 日後不再改 checksum 行為,而這次就是被它改掉的。
- 升級 MinIO:要動 VM 上的資料服務,範圍與風險都大得多,不適合當止血手段。
- 逐一刪除的代價:一個專案的物件數是「版本數 × 檔案數」,通常幾十個,請求數可接受。

### 影響範圍

`app/storage.py`(`delete_prefix`)、新測試 `tests/test_storage_delete_prefix.py`。

### 對現有資料的影響

🟢 不動。失敗時 `delete_prefix` 在刪 DB 之前就拋例外,MinIO 整批拒絕 → **該專案的 DB 與物件都還在**,修好後重按刪除即可。

### 驗收標準

1. 🔴 紅測試:對「拒收沒有 Content-MD5 的 DeleteObjects」的模擬 S3,`delete_prefix` 仍能刪光前綴下的物件
2. 🔴 前綴以外的物件不得被刪
3. 全套測試、ruff 全綠

### 回滾方式

revert 該 commit。

---

## 結果(2026-12-08 04:05)

### 異動檔案

- `app/storage.py`:`delete_prefix` 改為先列完 key 再逐一 `delete_object`,並在 docstring 註明根因與「不要改回」
- `tests/test_storage_delete_prefix.py`(新):以模擬舊版 MinIO 的 client 驅動真的 `ObjectStorage.delete_prefix`

### 測試(紅→綠)

- 紅:2 failed,`ClientError: MissingContentMD5`(修正前)
- 綠:2 passed;全套 **702 passed**,`ruff check` 乾淨

### 對現有資料的影響

🟢 不動。

### 遺留

1. 🔴 **根因仍是推定**:需以 trace `104d8986-…` 在 VM log 確認錯誤碼是 `MissingContentMD5`。若不是,本修正仍成立(移除對 checksum 行為的依賴),但 500 另有原因要再查。
2. 本測試是模擬,不是對真 MinIO;真 MinIO 的整合測試要在 CI 起 MinIO 容器(建議併入 `requirements.txt` lock 化那個收尾項目一起做 —— 這次正是未鎖版本讓 botocore 在建置時被換掉)。
3. 換版後在 VM 重按一次刪除 `fccid-downloader` 驗證。

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.1 | 2026-12-08 04:05 | Claude | 補結果:改逐一 DeleteObject,紅→綠,全套 702 passed |
| v1.0 | 2026-12-08 03:50 | Claude(Benny 截圖回報) | 計畫段:推定根因為 botocore 1.36+ 的 DeleteObjects 不送 Content-MD5 |
