#!/bin/bash
# Re-run each file upstream failed to read in its own process (single-file mode), per set.
W=${W:-$(cd "$(dirname "$0")" && pwd)}
for s in "$@"; do
  rm -f $W/map/$s/retry*.json; rm -rf $W/out_up/$s/retry; mkdir -p $W/out_up/$s/retry
  i=0; fail=0
  for c in $(ls $W/chunks/$s | grep '^c'); do
    for rel in $(grep -a -h "Failed to read" $W/logs/$s/$c.txt 2>/dev/null | sed -E 's/.*"\/input\/(.*)" in thread.*/\1/' | sed 's#//*#/#g' | grep -v LICENSE); do
      i=$((i+1))
      docker run --rm -v "$W/chunks/$s/$c/$(dirname $rel)":/input:ro -v $W/out_up/$s/retry:/output -v $W/map/$s:/map rewritepixel:upstream-master \
        --input "/input/$(basename $rel)" --output /output -c 20 -t 1 -m /map/retry_$i.json 2>&1 | grep -a -q "Failed to read" && fail=$((fail+1))
      # file names in the mapping are /input/<basename>: rewrite them to /input/<rel> for scoring
      [ -f $W/map/$s/retry_$i.json ] && python3 -c "
import json,sys; p='$W/map/$s/retry_$i.json'; m=json.load(open(p))
for e in m.values(): e['filename']='/input/$rel'
json.dump(m,open(p,'w'))"
    done
  done
  echo "$s: $i files re-run one per process, still failing $fail"
done
