#!/usr/bin/env bash
# Set the project up from nothing. Safe to re-run: finished steps are skipped and
# interrupted downloads resume.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# Development and execution run on different machines; a shared .venv carries
# absolute interpreter paths across hosts. Keep one environment per host.
HOST="$(hostname | tr -d '\n' | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9-' '-')"
export UV_PROJECT_ENVIRONMENT=".venv_$HOST"

WITH_GPT=0
WITH_QWEN3=0
for arg in "$@"; do
  case "$arg" in
    --with-gpt-sovits) WITH_GPT=1 ;;
    --with-qwen3-tts) WITH_QWEN3=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

# Upstream ships CUDA and CPU builds only. CUDA cannot run here, and the CPU
# build runs near realtime on an M2, which misses the voice budget. Refuse
# before installing anything; a remote engine still works via gpt_sovits_url.
if [ "$WITH_GPT" = "1" ] && [ "$(uname -s)" = "Darwin" ]; then
  echo "--with-gpt-sovits is not supported on macOS." >&2
  echo "GPT-SoVITS upstream ships CUDA and CPU builds only. The CPU build runs" >&2
  echo "about 1x realtime on an M2, which misses the voice budget." >&2
  echo "Point [audio] gpt_sovits_url at a machine with a CUDA build instead." >&2
  exit 2
fi

MODELS="$ROOT/.mind/models"
DOWNLOADS="$ROOT/.mind/downloads"
ASR_DIR="$MODELS/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
KOKORO_DIR="$MODELS/kokoro-multi-lang-v1_0"
mkdir -p "$MODELS" "$DOWNLOADS"

# Slow links are the norm here: 60 Mbps with variance. Be patient and resumable.
# No time limit on purpose: downloads are allowed to take as long as the link needs.
# Stop them with Ctrl-C; a rerun resumes where it stopped.
CURL=(curl -fL -C - --retry 20 --retry-delay 5 --retry-all-errors)

fetch_model() {
  local name="$1" url="$2" target="$3"
  if [ -d "$target" ]; then
    echo "✓ $name already present"
    return
  fi
  local archive="$DOWNLOADS/$name.tar.bz2"
  echo "↓ $name ($(basename "$url"))"
  "${CURL[@]}" -o "$archive" "$url"
  echo "  extracting"
  tar xjf "$archive" -C "$MODELS"
  rm -f "$archive"
  echo "✓ $name"
}

echo "== python dependencies"
uv sync

echo "== speech models"
fetch_model sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20 \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20.tar.bz2" \
  "$ASR_DIR"

fetch_model kokoro-multi-lang-v1_0 \
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-multi-lang-v1_0.tar.bz2" \
  "$KOKORO_DIR"

if [ "$WITH_GPT" = "1" ]; then
  echo "== GPT-SoVITS (optional engine)"
  GPT="$ROOT/.mind/engines/gpt-sovits"
  if [ ! -d "$GPT" ]; then
    git clone --depth 1 https://github.com/RVC-Boss/GPT-SoVITS "$GPT"
  fi
  # The repo lives on the project mount; the venv must not. A CUDA venv is ~7 GB
  # of many small files, and copying that over a network mount takes minutes.
  VENV="${MIND_GPT_VENV:-$HOME/.local/share/mind/gpt-sovits-venv}"
  if [ ! -d "$VENV" ]; then
    uv venv "$VENV" --python 3.10
  fi
  # Several GB of CUDA wheels. The timeout below is a per-request stall
  # detector, not a deadline for the whole download; nothing is killed on a clock.
  UV_HTTP_TIMEOUT=300 UV_CONCURRENT_DOWNLOADS=1 UV_LINK_MODE=copy \
    uv pip install --python "$VENV/bin/python" torch torchaudio \
    --index-url https://download.pytorch.org/whl/cu128
  if [ ! -d "$GPT/pretrained_models" ]; then
    archive="$DOWNLOADS/pretrained_models.zip"
    "${CURL[@]}" -o "$archive" \
      "https://huggingface.co/XXXXRT/GPT-SoVITS-Pretrained/resolve/main/pretrained_models.zip"
    (cd "$GPT" && unzip -q -o "$archive")
    rm -f "$archive"
  fi
  if [ ! -d "$GPT/nltk_data" ]; then
    archive="$DOWNLOADS/nltk_data.zip"
    "${CURL[@]}" -o "$archive" \
      "https://huggingface.co/XXXXRT/GPT-SoVITS-Pretrained/resolve/main/nltk_data.zip"
    (cd "$GPT" && unzip -q -o "$archive")
    rm -f "$archive"
  fi
  echo "✓ GPT-SoVITS (start it with [audio] gpt_sovits_autostart = true)"
fi

if [ "$WITH_QWEN3" = "1" ]; then
  echo "== Qwen3-TTS (optional engine, speech.cpp + ggml/Vulkan)"
  # No system install (ADR-0010): the release unpacks into ~/.local/share and
  # links ~/.local/bin/speech. --no-modify-path leaves the user's shell alone;
  # mind.toml names the binary by absolute path.
  SPEECH="${MIND_SPEECH_BIN:-$HOME/.local/bin/speech}"
  if [ ! -x "$SPEECH" ]; then
    curl -fsSL https://raw.githubusercontent.com/nyosegawa/speech.cpp/main/install.sh \
      | sh -s -- --no-modify-path
  fi
  if [ ! -x "$SPEECH" ]; then
    echo "speech.cpp did not install; set MIND_SPEECH_BIN to its executable" >&2
    exit 1
  fi
  # speech.cpp needs a Vulkan loader and the GPU vendor's ICD on Linux. The
  # macOS release is a Metal build with no such dependency. Installing system
  # packages is the user's call; say what is missing rather than failing deep
  # in ggml.
  if [ "$(uname -s)" = "Linux" ] && [ ! -d /usr/share/vulkan/icd.d ] && [ ! -d /etc/vulkan/icd.d ]; then
    echo "  no Vulkan ICD found: install vulkan-icd-loader and the NVIDIA driver" >&2
    echo "  (Arch: vulkan-icd-loader nvidia-utils), then run setup.sh again" >&2
    exit 1
  fi
  # The model lives under .mind/ with every other weight, not in ~/.cache.
  QWEN3_MODELS="$MODELS/speech-cpp"
  mkdir -p "$QWEN3_MODELS"
  SPEECH_MODEL_DIR="$QWEN3_MODELS" "$SPEECH" pull qwen3-tts-1.7b >/dev/null
  echo "✓ Qwen3-TTS-1.7B ($(du -sh "$QWEN3_MODELS" | cut -f1) in $QWEN3_MODELS)"
  echo "  start it with [audio] tts_engine = \"qwen3_tts\" and qwen3_tts_autostart = true"
fi

if [ ! -f "$ROOT/mind.toml" ]; then
  cp "$ROOT/mind.toml.example" "$ROOT/mind.toml"
  echo "✓ created mind.toml from the example"
fi

cat <<'DONE'

Setup done.

  ./start.sh daemon            # terminal A
  ./start.sh chat              # terminal B (text)
  ./start.sh voice             # terminal B (voice)

If the microphone is in a different room than the speaker, run
`./start.sh calibrate --yes` once.
DONE
