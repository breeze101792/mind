# 音訊校正

狀態：draft · 更新：2026-11-18

`[audio]` 的數值不是猜的，但有些只能在實際房間決定。這份文件寫清楚哪些要量、怎麼量、量到之後填哪裡。

## 1. 先確認有回音路徑

```bash
uv run pytest -m hardware tests/test_audio_hardware.py -s -rs
```

兩個測試：

| 測試 | 證明 | 前提 |
| --- | --- | --- |
| `test_loopback_reference_alignment` | 播放→monitor source 的延遲估計正確（實測 632 ms） | 有預設 sink |
| `test_measure_room_erle` | 真實房間的 ERLE | 麥克風聽得到喇叭 |

`test_measure_room_erle` 會先印出每 0.5 秒的音量區塊。若 `echo` 小於 0.005，測試會 skip 並說明「沒有回音路徑」。2026-11-18 的實測是這個情況：麥克風只錄到噪聲底（0.00027），即使把 sink 開到 100% 也一樣。可能原因是喇叭（螢幕）沒有開，或麥克風沒有實際收音。**這不是程式問題，先確認硬體。**

## 2. 量測延遲並填入 `aec_delay_ms`

當回音路徑存在時：

1. 跑上面那個測試，看 `delay=NNN ms`。
2. 把 `NNN` 填進 `mind.toml`：

```toml
[audio]
aec_delay_ms = 120     # 以實測值為準
```

3. 再跑一次，`ERLE` 應該明顯上升。低於 3 dB 表示延遲估計或喇叭/麥克風距離仍有問題。

延遲的估計方式：刺激訊號前面有靜音，取兩段錄音「第一次持續超過門檻」的位置差。不用互相關，因為週期性測試訊號會產生假的峰值（實測會挑到 2264 ms 的鏡像峰）。

## 3. 端點判定

| 參數 | 預設 | 依據 |
| --- | --- | --- |
| `pre_roll_ms` | 300 | VAD 要 200 ms 才觸發，這段緩衝把被吃掉的開頭補回來 |
| `tail_pad_ms` | 300 | 辨識器在音訊突然結束時會掉最後幾個字（實測 `DIREC`） |
| `end_silence_ms` | 500 | **只用於 VAD 起點**；結束改用「辨識文字停止變動 800 ms」 |
| `min_speech_ms` | 200 | 太短會把關門聲當成一句話 |
| `vad_threshold` | 0.02 | 能量式 VAD；環境噪音大時提高 |

**為什麼結束不看能量**：能量 VAD 會在句子中間的低沉音節收話，實測把 `…ITEMS IN THE TEMPORARY DIRECTORY` 切在 `IN`。改成追蹤辨識文字是否還在變動，句子就完整了。代價是安靜的長停頓要 800 ms 才結束一句。

## 4. 播放與收音

| 參數 | 預設 | 依據 |
| --- | --- | --- |
| `aec` | `true` | 播放中才啟用；沒有遠端參考時完全繞過，避免破壞乾淨的擷取 |
| `input_device` / `output_device` | 空 = 系統預設 | 指定 ALSA 裝置名稱 |
| `sample_rate` | 16000 | 兩個模型都吃 16 kHz |

AEC 的呼叫順序是 `process(capture, reference)`。這個順序是實驗確定的：把「混音」當第一參數、「其中一個成分」當第二，另一個成分會被保留。

## 5. 文字轉語音

| 參數 | 值 | 依據 |
| --- | --- | --- |
| 引擎 | Kokoro multi-lang（sherpa-onnx） | 唯一有 CPU 實測的可行選項 |
| 中文 lexicon | `lexicon-zh.txt` + `*-zh.fst` | 少了會回傳 0 個樣本，且不報錯 |
| 英文 lexicon | `lexicon-us-en.txt` | 同上 |
| 念出前處理 | `audio/sanitize.py` | 程式碼、表格、URL、絕對路徑不逐字念；長回答在句號截斷 |

英文實測可懂；中文長句可懂度不足（見 `audio-pipeline.md`）。回答語言由每回合偵測使用者訊息決定，不靠模型的猜測。
