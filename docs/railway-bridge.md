# Railway 回連 Mac

Railway 提供遊客網站、帳號、旅程、作品庫與分享。資料存放於 `/voice` 持久化磁碟。

Mac 上的 `scripts/start-railway-bridge.py` 啟動獨立回連服務，只監聽 `127.0.0.1:8794`。
ngrok 將既有網域轉至此服務。所有回連請求都必須帶有 `Authorization: Bearer <token>`。
密鑰至少 32 個字元，Mac 存放於 `~/.automusic-bridge/token`（權限 0600），
Railway 存放於 `AUTOMUSIC_BRIDGE_TOKEN`。不要將密鑰提交至 Git。

Railway 環境變數：

- `AUTOMUSIC_BRIDGE_MODE=client`
- `AUTOMUSIC_BRIDGE_URL=https://tactually-venerable-inez.ngrok-free.dev`
- `AUTOMUSIC_BRIDGE_TOKEN`：與 Mac 相同的隨機密鑰
- `JOURNEY_RECORDING_LAYERS=1`
- `JOURNEYS_DIR=/voice/journeys`
- `ACCOUNTS_DIR=/voice/accounts`
- `OPS_DIR=/voice/ops`
- `CONTENT_DIR=/voice/content`
- `RECORDINGS_DIR=/voice/recordings`
- `VOICEPRINT_DIR=/voice/voiceprint`

首次遷移時，Mac 的 `~/.automusic-bridge/migration/railway-data.tgz` 保存原 Railway 資料。
Railway 設定 `AUTOMUSIC_RESTORE_INITIAL_DATA=1` 及該壓縮檔的
`AUTOMUSIC_MIGRATION_SHA256` 後，會在網站啟動前還原一次。
完成標記為 `/voice/.automusic-migration-complete`，後續重新部署不會再次還原。

Mac 回連服務固定使用 google/gemma-3-12b、acestep-v15-xl-turbo、
acestep-5Hz-lm-4B、Thinking、8 steps、Shift 3、180 秒、Batch 1，以及 E 版混音與母帶。
模型離線時回傳錯誤，不使用其他模型、模板歌詞或既有歌曲代替。

本機呼叫紀錄：`~/.automusic-bridge/events.jsonl`。
