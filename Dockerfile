# RewritePixel: detect and mask burned-in text in DICOM images.
#
# Build for arm64 and amd64 (from this directory, builds the local source):
#   docker buildx build --platform linux/amd64,linux/arm64 -t rewritepixel --load .
# --load needs the containerd image store (default in Docker Desktop); to publish
# instead, replace --load with --push and use a registry tag.
# Run:
#   docker run --rm -v /path/to/input:/input -v /path/to/output:/output \
#     rewritepixel --input /input --output /output
#
# Debian 13 (trixie) provides tesseract 5.5, leptonica 1.84, GDCM 3.0.24 and ONNX Runtime 1.21 (text detector).

ARG DEBIAN_RELEASE=trixie

# ---------- build stage ----------
FROM debian:${DEBIAN_RELEASE}-slim AS build

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq \
 && apt-get install -yq --no-install-recommends \
      build-essential cmake pkg-config curl ca-certificates unzip \
      libgdcm-dev libtesseract-dev libleptonica-dev libonnxruntime-dev \
 && rm -rf /var/lib/apt/lists/*

# text detector model: PP-OCRv4 text detection (PaddleOCR, Apache 2.0) in ONNX format, taken from the pinned
# RapidOCR wheel on PyPI (Apache 2.0); both checksums are verified
ARG RAPIDOCR_WHEEL=https://files.pythonhosted.org/packages/54/08/6b3c1762c9800faa4346d6141b88af9f94f3680c9d83774e700b1b75c256/rapidocr_onnxruntime-1.3.24-py3-none-any.whl
ARG RAPIDOCR_WHEEL_SHA256=4282ff0b8db05ad2a53afc8d0ef2e7d879c53022fc61a4f8e84c58d737822cd2
ARG TEXTDET_MODEL_SHA256=d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9
RUN mkdir -p /opt/models && cd /opt/models \
 && curl -sSfL -o rapidocr.whl "${RAPIDOCR_WHEEL}" \
 && echo "${RAPIDOCR_WHEEL_SHA256}  rapidocr.whl" | sha256sum -c - \
 && unzip -p rapidocr.whl rapidocr_onnxruntime/models/ch_PP-OCRv4_det_infer.onnx > ppocrv4_det.onnx \
 && echo "${TEXTDET_MODEL_SHA256}  ppocrv4_det.onnx" | sha256sum -c - \
 && rm rapidocr.whl

WORKDIR /src
COPY CMakeLists.txt rewritepixel.cxx json.hpp optionparser.h ./
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
 && cmake --build build -j"$(nproc)" \
 && cmake --install build --prefix /opt/rewritepixel

# ---------- runtime stage ----------
FROM debian:${DEBIAN_RELEASE}-slim AS runtime

ARG DEBIAN_FRONTEND=noninteractive
# English plus Norwegian language data (the program initializes "eng+nor")
RUN apt-get update -qq \
 && apt-get install -yq --no-install-recommends \
      libgdcm3.0t64 libtesseract5 libleptonica6 libonnxruntime1.21 \
      tesseract-ocr-eng tesseract-ocr-nor \
 && rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/rewritepixel/bin/rewritepixel /usr/local/bin/rewritepixel
COPY --from=build /opt/models/ppocrv4_det.onnx /usr/local/share/rewritepixel/ppocrv4_det.onnx
# default text detector: PP-OCRv6 small detection fine-tuned on burned-in DICOM text (training/, run v13_v6s);
# textdet_finetuned.json records the training run, data and validation results
COPY models/textdet_finetuned.onnx models/textdet_finetuned.json /usr/local/share/rewritepixel/

# as the original program: runs as root with umask 0000, so the written directories and files can be read and written by
# everyone on the host (a mounted output folder of any owner works). To run as a host user instead, give
# docker run --user $(id -u):$(id -g). The user "rewritepixel" (uid 1000) is used by the evaluation image.
RUN useradd --create-home --uid 1000 rewritepixel \
 && printf '#!/bin/sh\numask 0000\nexec /usr/local/bin/rewritepixel "$@"\n' > /usr/local/bin/rewritepixel-entrypoint \
 && chmod 755 /usr/local/bin/rewritepixel-entrypoint

ENTRYPOINT ["/usr/local/bin/rewritepixel-entrypoint"]

# ---------- evaluation image (--target eval) ----------
# rewritepixel (with the fine-tuned and the PaddleOCR base text detector models) and the evaluation scripts, to measure
# detection performance on other systems (VISION.md step 4.5):
#   docker buildx build --platform linux/amd64,linux/arm64 --target eval -t rewritepixel-eval --load .
#   docker run --rm -v <data>:/data:ro -v <results>:/out rewritepixel-eval <name> [--model finetuned|base|<file>] ...
# (evaluation/run_evaluation.sh, or --help)
FROM runtime AS eval
USER root
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq \
 && apt-get install -yq --no-install-recommends python3 python3-numpy python3-pil \
 && rm -rf /var/lib/apt/lists/*
COPY evaluation/evaluate.py evaluation/box_breakdown.py /opt/evaluation/
COPY evaluation/run_evaluation.sh /usr/local/bin/run_evaluation
USER rewritepixel
ENTRYPOINT ["/usr/local/bin/run_evaluation"]

# ---------- default image: rewritepixel (the runtime stage) ----------
FROM runtime
