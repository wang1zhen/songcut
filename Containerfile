# songcut images. Build with podman (or docker):
#   podman build --target cpu  -t songcut:cpu  .
#   podman build --target rocm -t songcut:rocm .
ARG LYRICBRIDGE_REF=v0.2.1
ARG ROCM_TF_IMAGE=docker.io/rocm/tensorflow:rocm7.14.1-ubuntu24.04-py3.12-tf2.20
ARG TF_CPU_VERSION=2.20.*
ARG TORCH_VERSION=2.11.0
# GPU architectures for PyTorch's ROCm kernels (each ~50 MB). The TensorFlow base image covers the same
# consumer cards: RX 6000 (gfx1030), RX 7000 (gfx1100-1102), Ryzen AI (gfx1150/1151), RX 9000 (gfx1200/1201).
ARG TORCH_GFX="gfx1030 gfx1100 gfx1101 gfx1102 gfx1150 gfx1151 gfx1200 gfx1201"

# --- lyricbridge (command line only, no GUI dependencies) -------------------------------------
FROM docker.io/library/rust:1-bookworm AS lyricbridge
ARG LYRICBRIDGE_REF
RUN git clone --depth 1 --branch "${LYRICBRIDGE_REF}" https://github.com/wang1zhen/lyricbridge /lyricbridge
WORKDIR /lyricbridge
RUN cargo build --release --locked -p lyricbridge --no-default-features \
 && install -m 0755 target/release/lyricbridge /usr/local/bin/lyricbridge

# --- CPU image --------------------------------------------------------------------------------
FROM docker.io/library/python:3.12-slim-bookworm AS cpu
ARG TF_CPU_VERSION
ARG TORCH_VERSION
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk fontconfig ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "tensorflow-cpu==${TF_CPU_VERSION}" \
 && pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
      "torch==${TORCH_VERSION}" "torchaudio==${TORCH_VERSION}"
ENV SONGCUT_WHISPER_DIR=/opt/songcut/models/whisper \
    HF_HOME=/opt/songcut/models/huggingface \
    TORCH_HOME=/opt/songcut/models/torch
COPY container/ /tmp/container/
RUN sh /tmp/container/install-python.sh deps
COPY --from=lyricbridge /usr/local/bin/lyricbridge /usr/local/bin/lyricbridge
# only what the package needs, so stray local files (media, credentials) never end up in a layer
COPY pyproject.toml README.md LICENSE /src/
COPY src/ /src/src/
RUN sh /tmp/container/install-python.sh app && rm -rf /src /tmp/container
ENV LYRICBRIDGE_DATA_DIR=/var/lib/lyricbridge \
    HF_HUB_OFFLINE=1 \
    TF_CPP_MIN_LOG_LEVEL=2 \
    PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.source="https://github.com/wang1zhen/songcut" \
      org.opencontainers.image.description="Cut songs out of livestream recordings, identify them and time their lyrics" \
      org.opencontainers.image.licenses="Apache-2.0"
WORKDIR /work
ENTRYPOINT ["songcut"]
CMD ["--help"]

# --- ROCm image (AMD GPUs) --------------------------------------------------------------------
FROM ${ROCM_TF_IMAGE} AS rocm
ARG TORCH_VERSION
ARG TORCH_GFX
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# TensorFlow's GPU JIT (MLIR-generated kernels and XLA) looks for ld.lld under $ROCM_PATH/llvm/bin,
# but ROCm 7 moved LLVM to $ROCM_PATH/lib/llvm. Without this link, model loading fails with
# "JIT compilation failed" and XLA aborts with "unable to find ld.lld in PATH".
RUN [ -e /opt/rocm/llvm ] || ln -s /opt/rocm/lib/llvm /opt/rocm/llvm
# PyTorch built against the same ROCm SDK as the TensorFlow wheel (so they share one copy), plus
# the per-architecture kernel packages.
RUN ROCM_VER=$(pip list --format=freeze | sed -n 's/^rocm==//p') \
 && EXTRAS=$(echo ${TORCH_GFX} | tr ' ' '\n' | sed 's/^/device-/' | paste -sd, -) \
 && pip list --format=freeze | grep -iE '^(rocm[a-z0-9_-]*|tensorflow[a-z_-]*|numpy|protobuf|keras|h5py)==' > /tmp/c.txt \
 && pip install --no-cache-dir -c /tmp/c.txt \
      --index-url https://repo.amd.com/rocm/whl-multi-arch/ --extra-index-url https://pypi.org/simple \
      "torch[${EXTRAS}]==${TORCH_VERSION}+rocm${ROCM_VER}" "torchaudio==${TORCH_VERSION}+rocm${ROCM_VER}" \
 && rm /tmp/c.txt
ENV SONGCUT_WHISPER_DIR=/opt/songcut/models/whisper \
    HF_HOME=/opt/songcut/models/huggingface \
    TORCH_HOME=/opt/songcut/models/torch
COPY container/ /tmp/container/
RUN sh /tmp/container/install-python.sh deps
COPY --from=lyricbridge /usr/local/bin/lyricbridge /usr/local/bin/lyricbridge
# only what the package needs, so stray local files (media, credentials) never end up in a layer
COPY pyproject.toml README.md LICENSE /src/
COPY src/ /src/src/
RUN sh /tmp/container/install-python.sh app && rm -rf /src /tmp/container
# No HSA_OVERRIDE_GFX_VERSION by default: the TensorFlow and PyTorch builds ship kernels for the cards
# above, and a forced override also applies to integrated GPUs, which makes the HSA runtime fail.
# Pass `-e HSA_OVERRIDE_GFX_VERSION=...` only for other cards.
ENV LYRICBRIDGE_DATA_DIR=/var/lib/lyricbridge \
    HF_HUB_OFFLINE=1 \
    TF_CPP_MIN_LOG_LEVEL=2 \
    PYTHONUNBUFFERED=1 \
    MIOPEN_LOG_LEVEL=3
LABEL org.opencontainers.image.source="https://github.com/wang1zhen/songcut" \
      org.opencontainers.image.description="Cut songs out of livestream recordings, identify them and time their lyrics" \
      org.opencontainers.image.licenses="Apache-2.0"
WORKDIR /work
ENTRYPOINT ["songcut"]
CMD ["--help"]
