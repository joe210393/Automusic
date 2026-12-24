# 執行長回報｜旋律與節奏雙軌收音改版

**分支：** `feature/journey-recording-layers`  
**基準：** `3000bb0`（joe210393/Automusic 旅程流程）  
**未推 main、未部署、未送出付費／ACE 生成請求。**

他人未提交工作（`app/main.py` V2 路由、`app/tourist_v2/`、查核點文件）已 `git stash`：`preserve unrelated wip before recording-layers`。

---

## 1. 實際音訊流程

```text
手機 PCM／MediaRecorder
  → POST /sounds（slot=路線任務 id，可選 role=melody|rhythm）
  → 分析：節奏起音／旋律短句／談話風險
  → 可用才進入混音；未採用保留原檔並標原因

ACE／預覽產生乾淨底檔
  → 備份 {name}.base.mp3
  → 從底檔混一次（不疊在已混檔上）
  → preview / candidate / final / final-voice / 下載 / 分享 都讀對外檔
```

關閉：`JOURNEY_RECORDING_LAYERS=0` 後重啟，混音直接退回底檔。既有分享連結與歷史作品不批次重做。

---

## 2. 變更檔案

| 檔案 | 作用 |
|------|------|
| `app/audio/recording_layers.py` | 節奏／旋律分析、談話風險、功能旗標 |
| `app/audio/mix_layers.py` | 從底檔混音、對位、閃避、原子寫檔 |
| `app/journey/layers.py` | 角色資料、分析、重混、狀態 |
| `app/journey/router.py` | 可選 role、擷取試聽、刪除單軌 |
| `app/journey/service.py` | 作曲素材優先旋律軌；預覽／成品／聲紋版接混音 |
| `app/journey/store.py` | 後台詳情帶 role／是否採用 |
| `app/tourist/index.html` `app.js` `styles.css` | 錄旋律／錄節奏、聽原音、聽擷取、重錄、刪除、略過 |
| `tests/test_recording_layers.py` | 節奏五擊、靜音、旋律、重混不增大、旗標 |
| `tests/test_journey_sound_roles.py` | 同任務雙軌與舊檔並存、刪一軌 |
| `scripts/render_layer_abcd.py` | 產出 A/B/C/D |

---

## 3. 測試指令與結果

```bash
.venv/bin/python3.11 tests/test_recording_layers.py -v
.venv/bin/python3.11 tests/test_journey_sound_roles.py -v
.venv/bin/python3.11 scripts/render_layer_abcd.py \
  --base journeys/jC2yRCDA81oQnWQ9/output/final.mp3 \
  --out journeys/_layer_abcd --bpm 74 --key A
```

| 測試 | 結果 |
|------|------|
| 節奏「兩下、停一下、再三下」 | 通過：5 擊，誤差 ≤ 60 ms，長停頓保留 |
| 靜音拒絕 | 通過 |
| 合成旋律短句 | 通過（合成音，非真人演奏） |
| 同一底檔重混兩次 RMS 相同 | 通過 |
| `JOURNEY_RECORDING_LAYERS=0` 退回底檔 | 通過 |
| 舊 slot 與 melody／rhythm 並存、刪旋律留節奏 | 通過 |
| FastAPI TestClient | 未跑：本機 venv 無 httpx |
| ACE 實機生成 | 未跑：任務禁止付費／正式生成 |

---

## 4. 四版私有試聽（未進 Git）

底檔：既有旅程 `jC2yRCDA81oQnWQ9` 的 `final.mp3`（62 秒）。  
素材：合成敲擊＋合成單音短句（無授權真人雙軌檔）。

目錄：`journeys/_layer_abcd/`（journeys/ 已在 gitignore）

| 版 | 檔名 | 最容易聽出差異的時間 | SHA-256 前 12 碼 |
|----|------|----------------------|------------------|
| A 原版 | `A-original.mp3` | — | `81d43e6b07ff` |
| B 加節奏 | `B-rhythm.mp3` | 約 0.25 秒起 | `57697b094c42` |
| C 加旋律 | `C-melody.mp3` | 約 2.00 秒起 | `2efc50905781` |
| D 雙軌 | `D-both.mp3` | 節奏 0.25 秒、旋律 2.00 秒 | `6e3650cf9b13` |

暫定音量：節奏 0.26、旋律 0.16。**待董事長試聽後再定。**  
來源片段：`src-rhythm.wav`、`src-melody.wav`。

客觀測量：上述時間窗 RMS 高於 A，四檔雜湊不同。這不能代替聽感。

---

## 5. T01–T08

| 編號 | 狀態 | 說明 |
|------|------|------|
| T01 | 部分通過 | 資料層：反序重錄、刪一軌，另一軌與舊檔仍在。瀏覽器重整恢復未做實機點擊 |
| T02 | 通過（合成敲擊） | 五擊順序與長停頓保留，誤差 ≤ 60 ms |
| T03 | 待驗 | 僅合成短句通過分析；真人旋律聽感未做 |
| T04 | 部分通過 | 靜音拒絕、雙軌資料狀態正確。談話夾雜僅啟發式，真人對話未測 |
| T05 | 部分通過 | 重混不增大。切換候選／取消的完整 ACE 流程未實跑 |
| T06 | 部分通過 | 程式已接 preview／final／voice／下載／分享讀對外檔。未用新生成旅程走完整下載分享 |
| T07 | 待驗 | 無 iPhone／Android 實機 |
| T08 | 待驗 | 無 5 人盲聽 |

---

## 6. 已知問題

- 預覽預設仍關閉（`JOURNEY_PREVIEW`），正式出口以 ACE `final.mp3` 為主。
- 談話偵測是啟發式，可能誤殺或漏放。
- 對位依底檔能量找空隙，不是人工標段落。
- 合成素材能過分析，不代表空靈鼓現場一定穩。
- GET `/api/journey/{id}` 仍回完整 meta（含分析），與舊行為相同；公開分享 payload 不含原檔與分析。

---

## 7. 功能旗標與回復

1. 關閉混音：環境變數 `JOURNEY_RECORDING_LAYERS=0`，重啟服務。  
2. 已混歌曲若留有 `{stem}.base.mp3`，把底檔複製回對外檔名即可還原。  
3. 程式回復：切回 `main`（`3000bb0`）。  
4. 還原他人暫存：`git stash pop`（在確認不覆蓋本分支後）。

工程完成，交總經理複驗；董事長試聽 A/B/C/D 後才算定版。
