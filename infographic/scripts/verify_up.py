#!/usr/bin/env python3
"""Check the rebuilt upstream boxes against the files upstream actually wrote.

  verify_up.py <set> [max files]

For each input with an output (matched by SOPInstanceUID): predicted = input frame 0 with the filtered mapping boxes
set to 0 (only where upstream_masks_pi). Reports exact matches, and for mismatches the share of differing pixels.
"""
import glob
import json
import os
import sys
import warnings

import numpy as np
import pydicom

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from score import norm, upstream_boxes, upstream_masks_pi  # noqa: E402

W = os.path.dirname(os.path.abspath(__file__))
s = sys.argv[1]
mx = int(sys.argv[2]) if len(sys.argv) > 2 else 10 ** 9
rep = {norm(e["file"]): e for e in json.load(open(f"{W}/rep/new_{s}.json"))["images"] if e.get("status") == "ok"}
up = upstream_boxes(glob.glob(f"{W}/map/{s}/*.json"))
outs = {os.path.splitext(os.path.basename(p))[0]: p for p in glob.glob(f"{W}/out_up/{s}/**/*.dcm", recursive=True)}
ok = bad = unread = nout = 0
bad_list = []
for c in sorted(d for d in os.listdir(f"{W}/chunks/{s}") if d.startswith("c")):
    for p in glob.glob(f"{W}/chunks/{s}/{c}/**/*", recursive=True):
        if not os.path.isfile(p) or ok + bad >= mx:
            continue
        rel = os.path.relpath(p, f"{W}/chunks/{s}/{c}")
        e = rep.get(rel)
        if e is None:
            continue
        o = outs.get(e["sop_instance_uid"])
        if o is None:
            nout += 1
            continue
        try:
            a = pydicom.dcmread(p).pixel_array
            b = pydicom.dcmread(o).pixel_array
        except Exception:
            unread += 1
            continue
        nf = int(e.get("frames") or 1)
        a0 = (a[0] if nf > 1 else a).copy()
        b0 = b[0] if nf > 1 else b
        if upstream_masks_pi(e):
            for x1, y1, x2, y2 in up.get(rel, []):
                a0[y1:y2, x1:x2] = 0
        if a0.shape == b0.shape and np.array_equal(a0, b0):
            ok += 1
        else:
            bad += 1
            frac = float((a0 != b0).mean()) if a0.shape == b0.shape else 1.0
            bad_list.append((rel, e.get("photometric_interpretation_gdcm"), round(frac, 4)))
print(f"{s}: match {ok}, differ {bad}, unreadable {unread}, no output {nout}")
for x in bad_list[:15]:
    print("  ", x)
