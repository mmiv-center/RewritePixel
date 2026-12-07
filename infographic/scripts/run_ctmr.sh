#!/bin/bash
# CT/MR set: the new container (with detector-input PNGs), three PaddleOCR models without fine-tuning, and the upstream baseline
W=${W:-$(cd "$(dirname "$0")" && pwd)}
U=/Users/haukebartsch/src/RewritePixel2/testdata/idc-ctmr/use
X=/Users/haukebartsch/src/RewritePixel2/training/models/external
mkdir -p $W/ctmr_png
d(){ docker run --rm -v $U:/input:ro -v $W/rep:/rep -v $X:/x:ro -v $W/ctmr_png:/png rewritepixel:latest --input /input --detect-only -c 20 "$@"; }
d --report /rep/new_ctmr.json --debug-dir /png > $W/log_new_ctmr.txt 2>&1; echo "new $(tail -1 $W/log_new_ctmr.txt)"
d --detector-model /x/PP-OCRv6_small_det_onnx/inference.onnx --report /rep/base_ctmr.json > $W/log_base_ctmr.txt 2>&1; echo "v6s base $(tail -1 $W/log_base_ctmr.txt)"
d --detector-model /x/PP-OCRv6_medium_det_onnx/inference.onnx --report /rep/v6m_ctmr.json > $W/log_v6m_ctmr.txt 2>&1; echo "v6m $(tail -1 $W/log_v6m_ctmr.txt)"
d --detector-model /usr/local/share/rewritepixel/ppocrv4_det.onnx --report /rep/v4_ctmr.json > $W/log_v4_ctmr.txt 2>&1; echo "v4 $(tail -1 $W/log_v4_ctmr.txt)"
for c in $(ls $W/chunks/ctmr | grep '^c'); do $W/run_chunk.sh ctmr $c; done
