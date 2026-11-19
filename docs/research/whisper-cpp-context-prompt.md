# whisper.cpp 作為單使用者語音助理 ASR：上下文提示、串流、成本

查證日期 2026-11-19。版本：whisper.cpp v1.9.5（2026-10-06 發佈）與 master
`cb4da34`（2026-11-19）。行號皆指 master 該 commit。

問題：把目前的 sherpa-onnx 串流 Zipformer 換成 whisper.cpp，並把前 2–3 輪對話
當成上下文餵給辨識器，是否可行、代價多少。

## 1. 上下文提示

**觀測（文件與原始碼）**

| 介面 | 名稱 |
| --- | --- |
| CLI | `--prompt TEXT`、`--carry-initial-prompt`、`-mc/--max-context N`（`examples/cli/cli.cpp:165,200-201`） |
| C API | `whisper_full_params.initial_prompt`（`const char *`）、`carry_initial_prompt`、`prompt_tokens`/`prompt_n_tokens`、`no_context`、`n_max_text_ctx`（`include/whisper.h:496,523-530`） |
| Python | `pywhispercpp` 的 `Model.transcribe(initial_prompt=...)`；`faster-whisper` 的 `transcribe(initial_prompt=...)` |

- 機制：文字先 `whisper_tokenize`，再以 `<|startofprev|>` 標記接在
  `[SOT, lang, task]` 之後，作為 decoder 的前綴 token（`src/whisper.cpp:7164-7186,
  7304-7315`）。**觀測**：整個 repo 沒有外部語言模型的融合路徑，提示只改變
  decoder 的上下文分佈，encoder 的聲學輸出不受影響。**推論**：這是 in-context
  biasing，不是真正的熱詞/詞典約束；拼錯的音素不會被重新打分。
- 預算：`max_prompt_ctx = min(n_max_text_ctx, n_text_ctx/2)`，`n_text_ctx = 448`，
  所以上限 224（`:578, :7114`）。超長時保留**尾部**、丟棄開頭，並印警告
  （`:7137-7143`）；每次組 prompt 也從尾部取 `max_prompt_ctx-n_take0-1` 個
  （`:7314-7315`）。
- 是否跨段攜帶：**會**。`prompt_past1` 存在 `whisper_state`，每次解碼後把本次
  token 併入，下一次解碼再從尾部取用（`:7799-7808`）。但它會被 224 token 視窗
  逐漸擠出；溫度回退 `t_cur >= 0.5` 時完全不使用歷史（`:127, :7298`）；結尾
  不足 0.5 s 的短段會清空歷史以免重複（`:7233-7238`）；`no_context` 直接清空。
  `carry_initial_prompt` 改成每個視窗都重新前置（`prompt_past0`），同樣只留最後
  223 個 token。
- 已知缺陷：`-mc 0` 會連 `--prompt` 一起忽略，`--carry-initial-prompt` 也救不回
  （issue #4098，2026-10-03，仍 open，1.9.4-dev 重現）。

## 2. 提示的失敗模式

**觀測**

- 提示洩漏：openai/whisper discussion #1150（2023-03-26）回報 initial prompt 出現
  在轉寫開頭，且「總是取代前 30 秒應有的轉寫」，有時逐字、有時改寫。
- 靜音/噪聲回顯：dev.to 文章（2026-11-03）在 small / base.en / tiny.en 上量測，
  回顯時 `no_speech_prob` 落在 0.43–0.97，faster-whisper 預設門檻 0.6 擋不住。
- 重複迴圈：openai/whisper `transcribe.py` 的 docstring 明說
  `condition_on_previous_text` 會讓模型「卡進失敗迴圈，例如重複或時間戳失去同步」；
  whisper.cpp 端有 #1724（靜音幻覺，open，29 則）、#3744（長音訊重複，open）。
- whisper.cpp 自己就把「短尾段 + 歷史提示」視為會「讓 decoder 重複或幻覺」，
  所以在 `:7233-7238` 清空（原始碼註解即為證據）。

**緩解（觀測到的做法）**

1. 解碼前用獨立 VAD 擋掉無語音片段（blurt PR #9、dev.to 量測）。
2. 關閉跨段歷史（`no_context` / `condition_on_previous_text=False`），只留固定
   提示；代價是跨視窗文字不一致。
3. 溫度回退時重置提示（whisper.cpp 0.5 截止、openai `prompt_reset_on_temperature=0.5`）。
4. 不要把 ASR 自己的輸出回餵成提示（amical PR #154，2026-06-11，重複迴圈）。
5. 限制提示長度；只放名詞與識別字，不要放整句。

## 3. 串流

**觀測**

- 官方 `whisper-stream` 自稱 naive：每 `--step`（預設 3000 ms）對最近
  `--length`（預設 10000 ms）的音訊重跑一次 `whisper_full`，用 ANSI 抹行重寫整段
  文字（`examples/stream/README.md`、`stream.cpp:20-22,349`）。**沒有** local
  agreement、沒有端點偵測；`--step 0` 才切到 VAD 模式，偵測到語音後轉寫最近
  `--length` 毫秒並輸出帶時間戳的區塊。
- 每次更新都是一次完整 encoder pass（固定 30 s 視窗，見 §6），CPU 上 500 ms
  更新一次等於數倍即時算力。**推論**。
- 維護中的 wrapper：`ufal/whisper_streaming`（MIT，最後 push 2025-11-12）實作
  LocalAgreement-2 + Silero VAD，論文報告 3.3 s 延遲（GPU）；README 自 2025 起
  說它正被 SimulStreaming 取代，且目前後端只有 faster-whisper /
  whisper_timestamped / openai-api，**沒有 whisper.cpp 後端**。SimulStreaming
  （MIT，2026-07-12）以 1–2 張 GPU 為前提。
- 結論：whisper.cpp 生態沒有「串流 + 端點」的成品；端點與部分結果要自己接。

## 4. Python 綁定

| 套件 | 版本 / 日期 | 授權 | 文字 initial prompt | 串流 | 維護 |
| --- | --- | --- | --- | --- | --- |
| pywhispercpp | 1.5.1 / 2026-08-22 | MIT | 有（含 `carry_initial_prompt`、`n_max_text_ctx`） | 無 API；僅 `examples/livestream.py`，自述 quick and dirty | repo 2026-08-22 有 push |
| whispercpp（aarnphm） | 0.0.17 / 2023-03-22 | Apache-2.0 | 只有 `prompt_tokens`/`prompt_num_tokens`（token id） | 有 `stream_transcribe()` 麥克風迭代器 | 最後 push 2024-12-08，事實停更 |
| faster-whisper | 1.2.1 / 2025-10-31 | MIT | 有，另有 `hotwords`、`condition_on_previous_text` | 無 API；VAD 切塊 + `BatchedInferencePipeline` | 活躍，2026-11-12 push，26.9k stars |

註：faster-whisper 用 CTranslate2，不是 whisper.cpp；三者的模型檔不相容。

## 5. CPU 成本

模型大小（官方 HF repo 與 README）：

| 模型 | f16 | q5_1 | q8_0 | q4_0* | 執行期 RAM |
| --- | --- | --- | --- | --- | --- |
| base | 141 MiB | 56.9 MB | 78 MB | 46.5 MB | ~388 MB |
| small | 465 MiB | 181.3 MB | 252.2 MB | 145.5 MB | ~852 MB |
| medium | 1462.7 MiB | 514.2 MB（q5_0） | 785.2 MB | 444.5 MB | ~2.1 GB |

\* q4_0 不在官方 repo，數字取自 discussion #3752 的實測檔。

已發佈的 x86 量測：

| 硬體 | 設定 | 結果 |
| --- | --- | --- |
| i7-11800H, 8 執行緒, commit `a792c40`（2023-08-01） | encoder/30 s 視窗 | base 319 ms、small 1107 ms、medium 5435 ms |
| i7-12700K, 8 執行緒, whisper.cpp v1.7.2 | small, fp32, 13 分鐘音訊 | 2m05s，約 6.2× 即時 |
| i5-460M（2010）, discussion #3752（2026-04-13） | 11 s jfk.wav | base q4_0 0.86×、small q4_0 0.28×、medium q4_0 0.096× |
| i5-7260U, lowpclab（2026-11-03） | 10 分鐘音訊 | base 0.68×、small 1.37× |

- **未找到**任何 whisper.cpp 的「中文+英文混合」RTF 發佈數據。混合語言只影響
  decoder 的 token 數（中文每字 token 較多），不影響 encoder 成本（推論）。
- 授權：程式碼 MIT（repo LICENSE）。權重：openai/whisper repo 為 MIT，但
  HuggingFace 上 `openai/whisper-base` 模型卡標 `apache-2.0`，兩者不一致，需自行認定。

## 6. 1–3 s 短句的端到端延遲

**觀測（原始碼）**：mel 在音訊尾端補 30 秒零（`src/whisper.cpp:3253-3262`），
encoder 固定吃 `2*n_audio_ctx = 3000` 個 mel frame，即 30 秒（`:2428-2439`）。
**推論**：短句延遲與句長幾乎無關，主要由一次 30 s encoder pass 決定。

以 i7-11800H 級、8 執行緒、2023 年程式碼推算（純推論，非量測）：

| 模型 | encoder | decoder（10–30 token） | 合計 |
| --- | --- | --- | --- |
| base | ~0.32 s | ~0.05 s | **~0.4 s** |
| small | ~1.1 s | ~0.15 s | **~1.3 s** |
| medium | ~5.4 s | ~0.4 s | **~5.8 s** |

- **明說**：沒有找到任何針對 1–3 s 短句、在 x86 桌面上量測 whisper.cpp 的已發佈
  數字。上表是從 encoder 量測加固定視窗結構推出來的。
- 新版 ggml（F16/AVX2 改進）應更快，幅度未驗證。
- `no_timestamps` + `single_segment` 會減少 decoder token，對短句有幫助。

## 尚未確定

1. 在目標機器上 base/small 的實際「語尾到定稿」延遲（需實測）。
2. 224 token 的對話上下文，對中文專有名詞的實際增益（無公開數據）。
3. 提示在 zh-en 混合語音上的洩漏率（現有報告多為英語）。
4. `-mc 0` 的行為是否會在 1.9.5 之後修掉。
