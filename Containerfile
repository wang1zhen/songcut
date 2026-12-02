# songcut images. Build with podman (or docker):
#   podman build --target cpu  -t songcut:cpu  .
#   podman build --target rocm -t songcut:rocm .
ARG LYRICBRIDGE_REF=v0.1.0
ARG ROCM_TF_IMAGE=docker.io/rocm/tensorflow:rocm7.14.1-ubuntu24.04-py3.12-tf2.20
ARG TF_CPU_VERSION=2.20.*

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
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "tensorflow-cpu==${TF_CPU_VERSION}"
COPY --from=lyricbridge /usr/local/bin/lyricbridge /usr/local/bin/lyricbridge
COPY . /src
RUN sh /src/container/install-python.sh && rm -rf /src
ENV LYRICBRIDGE_DATA_DIR=/var/lib/lyricbridge \
    TF_CPP_MIN_LOG_LEVEL=2 \
    PYTHONUNBUFFERED=1
WORKDIR /work
ENTRYPOINT ["songcut"]
CMD ["--help"]

# --- ROCm image (AMD GPUs) --------------------------------------------------------------------
FROM ${ROCM_TF_IMAGE} AS rocm
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# TensorFlow's GPU JIT (MLIR-generated kernels and XLA) looks for ld.lld under $ROCM_PATH/llvm/bin,
# but ROCm 7 moved LLVM to $ROCM_PATH/lib/llvm. Without this link, model loading fails with
# "JIT compilation failed" and XLA aborts with "unable to find ld.lld in PATH".
RUN [ -e /opt/rocm/llvm ] || ln -s /opt/rocm/lib/llvm /opt/rocm/llvm
COPY --from=lyricbridge /usr/local/bin/lyricbridge /usr/local/bin/lyricbridge
COPY . /src
RUN PIP_BREAK_SYSTEM_PACKAGES=1 sh /src/container/install-python.sh && rm -rf /src
# No HSA_OVERRIDE_GFX_VERSION by default: this TensorFlow build ships kernels for gfx1030, gfx1100-1102,
# gfx1150/1151, gfx1200/1201 and the Instinct GPUs, and a forced override also applies to integrated
# GPUs, which makes the HSA runtime fail. Pass `-e HSA_OVERRIDE_GFX_VERSION=...` only for other cards.
ENV LYRICBRIDGE_DATA_DIR=/var/lib/lyricbridge \
    TF_CPP_MIN_LOG_LEVEL=2 \
    PYTHONUNBUFFERED=1 \
    MIOPEN_LOG_LEVEL=3
WORKDIR /work
ENTRYPOINT ["songcut"]
CMD ["--help"]
