#!/bin/bash
# new production image, production settings (-c 20), report with the masked boxes
W=${W:-$(cd "$(dirname "$0")" && pwd)}
run(){ local name=$1 in=$2; mkdir -p $W/rep; s=$(date +%s)
  docker run --rm -v $in:/input:ro -v $W/rep:/rep rewritepixel:latest --input /input --detect-only -c 20 \
    --report /rep/new_$name.json > $W/log_new_$name.txt 2>&1
  echo "$name done $(( $(date +%s)-s )) s; $(tail -2 $W/log_new_$name.txt | tr '\n' ' ')"; }
for x in "$@"; do run ${x%%=*} ${x#*=}; done
