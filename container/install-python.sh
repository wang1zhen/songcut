#!/bin/sh
# Shared by the cpu and rocm images, run after TensorFlow and PyTorch are installed.
#   install-python.sh deps   dependencies + models (cached layer; only depends on container/)
#   install-python.sh app    songcut itself
set -eu
PY=${PYTHON:-python3}

case "${1:-}" in
deps)
  # Pin the framework stack already present (tensorflow-cpu / tensorflow-rocm, torch, rocm-sdk ...).
  $PY -m pip list --format=freeze 2>/dev/null \
    | grep -iE '^(tensorflow[a-z_-]*|tf[-_]keras|keras|numpy|h5py|protobuf|ml[-_]dtypes|torch|torchaudio|triton|rocm[a-z0-9_-]*|amd[-_]torch[a-z0-9_-]*)==' \
    > /tmp/constraints.txt || true
  echo "Pinned:"; cat /tmp/constraints.txt
  # inaSpeechSegmenter and openai-whisper go in without their declared dependencies: they ask for
  # tensorflow[and-cuda], onnxruntime-gpu and CUDA triton. Their real needs are in requirements.txt.
  $PY -m pip install --no-cache-dir --no-deps "inaSpeechSegmenter==0.8.0" "openai-whisper==20250625"
  $PY -m pip install --no-cache-dir -c /tmp/constraints.txt -r /tmp/container/requirements.txt
  rm -f /tmp/constraints.txt
  # Download the models into the image so containers never fetch anything at run time.
  TF_CPP_MIN_LOG_LEVEL=2 $PY - <<'PY'
import os
from inaSpeechSegmenter import Segmenter
Segmenter(vad_engine="smn", detect_gender=False)
print("INA model OK")
from demucs.pretrained import get_model
get_model("htdemucs")
print("Demucs model OK")
import stable_whisper
stable_whisper.load_model("turbo", device="cpu", download_root=os.environ["SONGCUT_WHISPER_DIR"])
print("Whisper model OK")
import pykakasi
pykakasi.kakasi().convert("惹かれ合う")
PY
  ;;
app)
  $PY -m pip install --no-cache-dir --no-deps /src
  $PY -m pip check || true
  songcut --version
  ;;
*)
  echo "usage: $0 deps|app" >&2; exit 2 ;;
esac
