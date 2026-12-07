#!/bin/bash
# PP-OCRv6 small as published by PaddleOCR (no fine-tuning), in the production container with production settings.
# TAG=base06 BOX=0.6 ./run_base.sh ... : same with another box threshold (report rep/<TAG>_<set>.json)
W=${W:-$(cd "$(dirname "$0")" && pwd)}
M=/Users/haukebartsch/src/RewritePixel2/training/models/external/PP-OCRv6_small_det_onnx
TAG=${TAG:-base}; BOX=${BOX:-0.2}
run(){ local name=$1 in=$2; mkdir -p $W/rep; s=$(date +%s)
  docker run --rm -v $in:/input:ro -v $W/rep:/rep -v $M:/basemodel:ro rewritepixel:latest --input /input --detect-only \
    -c 20 --detector-model /basemodel/inference.onnx --box-thresh $BOX --report /rep/${TAG}_$name.json > $W/log_${TAG}_$name.txt 2>&1
  echo "$name done $(( $(date +%s)-s )) s; $(tail -2 $W/log_${TAG}_$name.txt | tr '\n' ' ')"; }
for x in "$@"; do run ${x%%=*} ${x#*=}; done
