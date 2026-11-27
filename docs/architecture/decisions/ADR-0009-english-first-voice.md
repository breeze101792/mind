# ADR-0009：語音第一版只做英文合成

狀態：superseded by ADR-0020（2026-11-27）· 2026-11-18

## 決策

P2 的第一版：ASR 選可處理中英混說的引擎，TTS 只支援英文。純中文語句得到明確回覆「目前只支援英文語音」，不得對著錯的轉錄硬答。

## 理由

1. 研究沒有找到任何一個 CPU 可用的開源 TTS 在「同一句內中英切換」上有可引用的品質證據（`research/voice-agent-cpu-zh-en.md` §2）。
2. 使用者自己表示第一版英文可接受，並同意中英混說「不確定好不好做」。
3. 做一個會念但念得錯的 TTS，比明確拒答更糟：使用者會以為辨識錯了。

## 已知代價

對一個中文使用者而言，這一版語音不是可用功能，是 demo（OPEN-2）。真正的可用性要等中文 TTS 或雙語 TTS 落地。

## 後續路徑

1. 先量測 Kokoro 中文 checkpoint 與 `en_callable` 的實際表現。
2. 不夠好則評估 GPT-SoVITS（MIT）或 CosyVoice2（Apache-2.0，但 README 有 academic purposes 字樣，需法務判斷）。
3. 切換隻影響 `audio/` 的 TTS adapter，不動核心。
