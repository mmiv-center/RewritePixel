#!/usr/bin/env python3
"""Score the production baseline (upstream master, -c 20) and the new image (-c 20) on the same files, same metric.

  score.py <set name> <ground truth json> <new report json> <upstream mapping json> [more mapping json ...]
           [--base <report json>]

--base adds a third method "base": a rewritepixel report of the same files made with another detector model
(here PP-OCRv6 small as published, without fine-tuning), scored like "new".

Units: held-out sets score every labelled frame (as training/eval_markers.py); MIDI-B (key sop_instance_uid) scores
frame 0 for text and every frame for false masks.
Per text box: found = touched by a mask, removed = >= 95 % of its area masked.
False masks: a unit with a mask that touches neither a text box nor an ignore region.

Upstream boxes are rebuilt from its mapping (-m), with the filters of upstream rewritepixel.cxx: safe list, confidence
< 20, one-byte words; masking happens only for RGB 8-bit, MONOCHROME2 8/16-bit and YBR_FULL_422 8-bit, frame 0 only.
"""
import collections
import json
import os
import sys

import numpy as np

SAFE = {"Patient", "Name", "Study", "Protocol", "Date", "A", "P", "I", "L", "R", "H"}
CONF = 20


def norm(p):
    p = p.replace("//", "/")
    return p[len("/input/"):] if p.startswith("/input/") else p


def upstream_boxes(maps):
    out = collections.defaultdict(list)
    for m in maps:
        for k, e in (json.load(open(m)) or {}).items():
            w = e.get("word") or ""
            if w in SAFE or e["confidence"] < CONF or len(w.encode()) == 1:
                continue
            b = e["bounding_box"]
            out[norm(e["filename"])].append((b["x1"], b["y1"], b["x2"], b["y2"]))
    return out


def upstream_masks_pi(e):
    """Does upstream write its boxes into this image? (masking branches of upstream rewritepixel.cxx)"""
    pi = (e.get("photometric_interpretation_gdcm") or e.get("photometric_interpretation_header") or "").strip()
    st = (e.get("scalar_type") or "").strip()
    if int(e.get("planar_configuration") or 0) == 1:
        return False  # read as interleaved: boxes land on other pixels
    if pi == "MONOCHROME2":
        return st in ("UINT8", "INT16", "UINT16")
    if pi in ("RGB", "YBR_FULL_422"):
        return st == "UINT8"
    return False


def modality_group(e):
    """Modality key of a report entry; MG is split into 2D views (MG) and tomosynthesis volumes (DBT)."""
    mod = e.get("modality") or "?"
    if mod == "MG" and "TOMOSYNTHESIS" in (e.get("image_type") or "").upper():
        return "DBT"
    return mod


def coverage(b, masked):
    x1, y1, x2, y2 = b
    w, h = max(0, x2 - x1), max(0, y2 - y1)
    if w == 0 or h == 0:
        return 1.0
    c = np.zeros((h, w), bool)
    for a, bb, cc, d in masked:
        c[max(0, bb - y1):max(0, d - y1), max(0, a - x1):max(0, cc - x1)] = True
    return float(c.mean())


def touches(r, b):
    return r[0] < b[2] and b[0] < r[2] and r[1] < b[3] and b[1] < r[3]


def main():
    argv = sys.argv[1:]
    base_path = None
    if "--base" in argv:
        i = argv.index("--base")
        base_path = argv[i + 1]
        del argv[i:i + 2]
    name, gt_path, new_path, maps = argv[0], argv[1], argv[2], argv[3:]
    methods = ("old", "new") + (("base",) if base_path else ())
    base = {}
    if base_path:
        for e in json.load(open(base_path))["images"]:
            if e.get("status") == "ok":
                base[norm(e["file"])] = e
    gt = json.load(open(gt_path))
    by_sop = gt.get("key") == "sop_instance_uid"
    files = gt["files"]
    rep = [e for e in json.load(open(new_path))["images"] if e.get("status") == "ok"]
    up = upstream_boxes(maps)
    st = {m: collections.defaultdict(collections.Counter) for m in methods}
    per_file = []
    seen = set()
    for e in rep:
        rel = norm(e["file"])
        key = e.get("sop_instance_uid") if by_sop else rel
        t = files.get(key)
        if t is None or key in seen:
            continue
        seen.add(key)
        mod = modality_group(e)
        W, H, nf = int(e["columns"]), int(e["rows"]), int(e.get("frames") or 1)
        masks = {m: collections.defaultdict(list) for m in methods}
        for m, src in (("new", e), ("base", base.get(rel))):
            if m not in methods:
                continue
            if src is None:
                raise SystemExit(f"{rel}: not in the base report")
            for b in src.get("boxes", []):
                if b.get("action") == "mask":
                    masks[m][int(b.get("frame", 0))].append(tuple(int(v) for v in (b.get("mask_box") or b["box"])))
        if upstream_masks_pi(e):
            masks["old"][0] = up.get(rel, [])
        gtb = collections.defaultdict(list)
        for b in t.get("boxes", []):
            gtb[int(b.get("frame", 0))].append((b["xmin"], b["ymin"], b["xmax"], b["ymax"]))
        ign = collections.defaultdict(list)
        for r in t.get("ignore", []):
            ign[int(r[4])].append(tuple(r[:4]))
        units = (sorted(gtb) or [0]) if not by_sop else [0]  # frames with labels; frame 0 of an image without text
        if by_sop:  # MIDI-B: one unit per image; false masks on any frame
            units_fp = list(range(nf))
        rec = {"file": rel, "modality": mod, "boxes": sum(len(v) for v in gtb.values())}
        for m in methods:
            s_mod, s_all = st[m][mod], st[m]["all"]
            removed_all = True
            fp = False
            area = 0.0
            for f in units:
                for b in gtb.get(f, []):
                    cov = coverage(b, masks[m][f])
                    found = any(touches(r, b) for r in masks[m][f])
                    for s in (s_mod, s_all):
                        s["text_boxes"] += 1
                        s["found"] += found
                        s["removed"] += cov >= 0.95
                    removed_all &= cov >= 0.95
            for f in (units_fp if by_sop else units):
                keep = gtb.get(f, []) + ign.get(f, [])
                fp |= any(not any(touches(r, k) for k in keep) for r in masks[m][f])
                a = np.zeros((H, W), bool)
                for x1, y1, x2, y2 in masks[m][f]:
                    a[max(0, y1):max(0, y2), max(0, x1):max(0, x2)] = True
                for k in keep:
                    a[max(0, k[1]):k[3], max(0, k[0]):k[2]] = False
                area += float(a.mean())
            n_units = len(units_fp) if by_sop else len(units)
            has_text = rec["boxes"] > 0
            for s in (s_mod, s_all):
                s["units"] += 1
                s["text_units"] += has_text
                s["clean_units"] += has_text and removed_all
                s["fp_units"] += fp
                s["notext_units"] += not has_text
                s["fp_notext_units"] += fp and not has_text
                s["area_outside"] += area / max(1, n_units)
            rec[m] = {"masks": sum(len(v) for v in masks[m].values()), "fp": fp, "clean": removed_all}
        per_file.append(rec)
    missing = [k for k in files if k not in seen]
    out = {"set": name, "missing_from_report": len(missing),
           "stats": {m: {g: dict(c) for g, c in s.items()} for m, s in st.items()}, "files": per_file}
    json.dump(out, open(f"{os.path.dirname(os.path.abspath(__file__))}/score_{name}.json", "w"), indent=1)
    for m in methods:
        a = st[m]["all"]
        tb = max(1, a["text_boxes"])
        print(f"{name:8} {m}: units {a['units']} text boxes {a['text_boxes']} found {100*a['found']/tb:.1f} % "
              f"removed {100*a['removed']/tb:.1f} % clean {a['clean_units']}/{a['text_units']} "
              f"false-mask units {a['fp_units']}/{a['units']} (no-text {a['fp_notext_units']}/{a['notext_units']}) "
              f"area outside {100*a['area_outside']/max(1,a['units']):.2f} %")
    print("missing", len(missing))


if __name__ == "__main__":
    main()
