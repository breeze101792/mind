# ADR-0024：本機 Qwen3-TTS 作為第三個合成引擎

狀態：accepted（已實作 2026-12-19）· 相關 ADR-0009、ADR-0020、ADR-0021

## 問題

`voice_policy = "zh"` 下，中文聲音念英文片段帶明顯中文腔（ADR-0020 刻意接受的代價）。使用者要的是本機執行、能同時說中英的聲音，而不是另一條雲端依賴。

## 決策

新增 `tts_engine = "qwen3_tts"`：本機 `speech.cpp`（MIT，v0.20.0）跑 Qwen3-TTS-12Hz-1.7B-CustomVoice，Q8_0 GGUF 2.29 GB，經 Vulkan 在 GPU 上執行，對外是 OpenAI `/v1/audio/speech` 子集，`response_format = "pcm"` 邊做邊送。`audio/tts_qwen3.py` 是純 HTTP adapter，PyTorch 與權重都不進 daemon。

1. **引擎不變的契約照舊**：`stream()`／`synthesize()`／`padding_ms`／`stream_rate`。聲音由回合決定（ADR-0020），adapter 只看 `language`，不看文字。
2. **`padding_ms = (200, 150)`** 由實測決定：前導 81–96 ms、尾端 13–84 ms（20 句）。修剪仍走 ADR-0021。
3. **`max_seconds`（預設 30）是護欄，不是旋鈕**：二十次取樣有一次退化到 12.5 s 才講完 2 s 的句子。
4. **Edge 仍是預設引擎**。這是一個可切換的選項，不是替換。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| Python `qwen-tts` 套件（官方路徑） | Turing（sm_75）無原生 bf16；fp16 會 device-side assert（issue #43，維護者要求 float32）；fp32 權重 5.0 GB、RTF 預估 >1；官方 Python 路徑**不串流**（`non_streaming_mode` 只模擬串流輸入），97 ms 首包是內部 vLLM + torch.compile + CUDA graphs 的數字 |
| 官方 0.6B | 前導靜音 383–839 ms（實測），吃掉 REQ-VOICE-001 的預算；CER 也較差（8.1% vs 4.5%，日文樣本） |
| Azure `zh-CN-XiaoxiaoMultilingualNeural` | 文件上確實是一個聲音說 76 種語言（含 zh-CN／en-US），但免費 edge 通道拿不到（實測 `NoAudioReceived`），需付費金鑰；且未解決句內混說。列為「要雲端時」的候選 |
| 火山豆包／阿里 CosyVoice／Inworld | 文件明寫支援中英混，但都要金鑰與網路；使用者要求本機 |
| 在句內依語言切段合成再拼接 | 同 ADR-0020 的否決理由：段間韻律要自己造，等於把 ADR-0021 的問題放大到句內 |

## 後果

- 純英文回合改用 `ryan`（母語音色），這是相對 Edge 中文聲音的實際收益：首塊 40 ms、前導 96 ms，比 Edge 的 500–670 ms ＋ 160–350 ms 快一個量級。
- 句內中英混說**沒有**改善。實測以 Qwen3-ASR 回聽，混說句可懂度與 Edge 中文聲音同級，部分更差。要真正解決只能等有句內切換證據的模型；ADR-0009 的結論仍然成立。
- `tts_speed` 對這個引擎無效（模型無此選項，speech.cpp 拒收未知成員）。
- 多一個可選的系統依賴（`speech` 執行時 + 2.29 GB 模型檔），不在 `scripts/setup.sh` 的預設下載裡。
- 新增設定鍵：`qwen3_tts_url`、`qwen3_tts_voice`、`qwen3_tts_voice_zh`、`qwen3_tts_max_seconds`、`qwen3_tts_autostart`、`qwen3_tts_binary`、`qwen3_tts_model`、`qwen3_tts_device`。
- 測試：`tests/test_tts_qwen3.py`（請求欄位、奇數位元組切分、非 200 的錯誤、宣告的速率與 padding）。
