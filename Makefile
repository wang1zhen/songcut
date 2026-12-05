ENGINE ?= podman
REGISTRY ?= ghcr.io/wang1zhen/songcut
LYRICBRIDGE_REF ?= v0.2.1

.PHONY: all cpu rocm test lint push-cpu push-rocm

all: cpu

cpu:
	$(ENGINE) build --target cpu --build-arg LYRICBRIDGE_REF=$(LYRICBRIDGE_REF) -t songcut:cpu .

rocm:
	$(ENGINE) build --target rocm --build-arg LYRICBRIDGE_REF=$(LYRICBRIDGE_REF) -t songcut:rocm .

# The CPU image is also built and pushed by GitHub Actions on every push to main.
push-cpu: cpu
	$(ENGINE) push songcut:cpu $(REGISTRY):cpu

# The ROCm image (~20 GB) is too large for GitHub's runners, so it is pushed from here.
# Needs `podman login ghcr.io` with a token that has the write:packages scope.
push-rocm: rocm
	$(ENGINE) push songcut:rocm $(REGISTRY):rocm

test:
	python3 -m pytest -q

lint:
	ruff check .
