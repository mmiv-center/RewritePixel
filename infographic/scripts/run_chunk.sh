#!/bin/bash
# one chunk with the upstream baseline, production settings (-c 20, default 4 threads)
W=${W:-$(cd "$(dirname "$0")" && pwd)}
set=$1 c=$2
mkdir -p $W/out_up/$set/$c $W/map/$set $W/logs/$set
s=$(date +%s)
docker run --rm -v $W/chunks/$set/$c:/input:ro -v $W/out_up/$set/$c:/output -v $W/map/$set:/map rewritepixel:upstream-master \
  --input /input --output /output -c 20 -m /map/$c.json 2>&1 | grep -a "Failed to read\|Info: processing\|rror\|bort\|ssert" > $W/logs/$set/$c.txt
rc=${PIPESTATUS[0]}
echo "$set $c exit $rc $(( $(date +%s)-s )) s files $(find $W/chunks/$set/$c -type f | wc -l) out $(find $W/out_up/$set/$c -type f | wc -l) map $([ -f $W/map/$set/$c.json ] && echo yes || echo no)"
