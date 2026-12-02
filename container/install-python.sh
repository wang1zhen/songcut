#!/bin/sh
# Shared by the cpu and rocm images: install inaSpeechSegmenter + songcut on top of an existing
# TensorFlow without letting pip replace it, then fetch and load the INA model once.
set -eu
PY=${PYTHON:-python3}

# Pin whatever TensorFlow stack is already present (tensorflow-cpu, tensorflow-rocm, ...).
$PY -m pip list --format=freeze 2>/dev/null \
  | grep -iE '^(tensorflow[a-z_-]*|tf[-_]keras|keras|numpy|h5py|protobuf|ml[-_]dtypes)==' \
  > /tmp/constraints.txt || true
echo "Pinned:"; cat /tmp/constraints.txt

$PY -m pip install --no-cache-dir -c /tmp/constraints.txt -r /src/container/requirements-ina.txt
$PY -m pip install --no-cache-dir --no-deps "inaSpeechSegmenter==${INA_VERSION:-0.8.0}"
$PY -m pip install --no-cache-dir -c /tmp/constraints.txt /src

# Download the speech/music/noise model into /root/.keras and make sure Keras can load it.
TF_CPP_MIN_LOG_LEVEL=2 $PY -c "
from inaSpeechSegmenter import Segmenter
Segmenter(vad_engine='smn', detect_gender=False)
print('INA model OK')
"
rm -f /tmp/constraints.txt
