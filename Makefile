ENGINE ?= podman
LYRICBRIDGE_REF ?= v0.1.0

.PHONY: all cpu rocm test lint install

all: cpu

cpu:
	$(ENGINE) build --target cpu --build-arg LYRICBRIDGE_REF=$(LYRICBRIDGE_REF) -t songcut:cpu .

rocm:
	$(ENGINE) build --target rocm --build-arg LYRICBRIDGE_REF=$(LYRICBRIDGE_REF) -t songcut:rocm .

test:
	python3 -m pytest -q

lint:
	ruff check .

# Put the wrapper on PATH (~/.local/bin by default).
PREFIX ?= $(HOME)/.local
install:
	install -Dm755 bin/songcut $(PREFIX)/bin/songcut
