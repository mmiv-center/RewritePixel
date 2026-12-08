#!/usr/bin/env python3
"""Render example panels: input | old container output | new container output.

  render.py <examples.json> <out dir>

examples.json: [{"id", "set", "path" (input DICOM), "key" (ground-truth key), "rel" (path as /input/<rel> in both
runs), "frame", "crop": [x1, y1, x2, y2] or null, "width": panel width}]
The outputs are re-created from each container's boxes with each container's own fill rule, in the stored pixel
values, then shown like the detector input (minimum to maximum, MONOCHROME1 inverted):
  old (upstream master): frame 0 only, boxes filled with stored value 0, only for MONOCHROME2 / RGB / YBR_FULL_422;
  new: every frame, boxes filled with the displayed black.
Outlines: masks in the container's colour, text the container left (< 95 % covered) in red.
"""
import glob
import json
import os
import sys

import numpy as np
import pydicom
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from score import SAFE, CONF, norm, upstream_masks_pi, coverage  # noqa: E402

W = os.path.dirname(os.path.abspath(__file__))
R = "/Users/haukebartsch/src/RewritePixel2"
OLD, NEW, MISS, TEXT = (244, 114, 48), (37, 125, 224), (236, 70, 71), (0, 184, 148)


def load_sets():
    cache = {}

    def get(s):
        if s in cache:
            return cache[s]
        rep = {norm(e["file"]): e for e in json.load(open(f"{W}/rep/new_{s}.json"))["images"] if e.get("status") == "ok"}
        up = {}
        for m in glob.glob(f"{W}/map/{s}/*.json") + glob.glob(f"{W}/ex_{s}/map/*.json"):
            for e in (json.load(open(m)) or {}).values():
                w = e.get("word") or ""
                if w in SAFE or e["confidence"] < CONF or len(w.encode()) == 1:
                    continue
                b = e["bounding_box"]
                up.setdefault(norm(e["filename"]), []).append((b["x1"], b["y1"], b["x2"], b["y2"]))
        gtp = f"{R}/testdata/midi-b/ground_truth_midi_b_tight.json" if s == "midib" else f"{W}/gt_{s}.json"
        gt = json.load(open(gtp))["files"] if os.path.exists(gtp) else {}
        cache[s] = (rep, up, gt)
        return cache[s]
    return get


def frames_of(ds):
    a = ds.pixel_array
    nf = int(getattr(ds, "NumberOfFrames", 1) or 1)
    spp = int(ds.SamplesPerPixel)
    if nf == 1:
        a = a[None]
    return a, spp


def display(fr, pi, spp):
    if spp == 3:
        return np.clip(fr, 0, 255).astype(np.uint8)
    f = fr.astype(np.float64)
    lo, hi = f.min(), f.max()
    g = (f - lo) / max(1e-9, hi - lo) * 255
    if pi == "MONOCHROME1":
        g = 255 - g
    g = g.astype(np.uint8)
    return np.stack([g] * 3, -1)


def main():
    ex = json.load(open(sys.argv[1]))
    out = sys.argv[2]
    os.makedirs(out, exist_ok=True)
    get = load_sets()
    meta = []
    for x in ex:
        rep, up, gt = get(x["set"])
        e = rep[x["rel"]]
        ds = pydicom.dcmread(x["path"])
        if ds.PhotometricInterpretation.startswith("YBR"):
            ds.pixel_array  # noqa  (pydicom converts YBR to RGB)
        arr, spp = frames_of(ds)
        pi = ds.PhotometricInterpretation
        f = int(x.get("frame", 0))
        orig = arr[f].copy()
        t = gt.get(x["key"], {})
        gtb = [(b["xmin"], b["ymin"], b["xmax"], b["ymax"]) for b in t.get("boxes", []) if int(b.get("frame", 0)) == f]
        boxes = {"new": [tuple(int(v) for v in (b.get("mask_box") or b["box"])) for b in e["boxes"]
                         if b.get("action") == "mask" and int(b.get("frame", 0)) == f],
                 "old": (up.get(x["rel"], []) if (f == 0 and upstream_masks_pi(e)) else [])}
        panels, info = {}, {"id": x["id"]}
        for m in ("orig", "old", "new"):
            fr = orig.copy()
            if m == "old":
                for x1, y1, x2, y2 in boxes["old"]:
                    fr[y1:y2, x1:x2] = 0
            if m == "new":
                black = 0 if spp == 3 else (orig.max() if pi == "MONOCHROME1" else orig.min())
                for x1, y1, x2, y2 in boxes["new"]:
                    fr[y1:y2, x1:x2] = black
            img = Image.fromarray(display(fr, pi, spp)).convert("RGBA")
            crop = x.get("crop") or [0, 0, img.width, img.height]
            sc = x.get("width", 520) / (crop[2] - crop[0])
            lw = max(2, round(2 / sc)) if sc < 1 else 2
            ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(ov)
            if m == "orig":
                for b in gtb:
                    d.rectangle([b[0] - 3, b[1] - 3, b[2] + 2, b[3] + 2], outline=TEXT + (255,), width=lw)
            else:
                col = OLD if m == "old" else NEW
                for b in boxes[m]:
                    d.rectangle([b[0], b[1], b[2] - 1, b[3] - 1], outline=col + (255,), width=lw)
                left = [b for b in gtb if coverage(b, boxes[m]) < 0.95]
                for b in left:  # text left visible: translucent red fill plus a thick red outline
                    d.rectangle([b[0] - 4, b[1] - 4, b[2] + 3, b[3] + 3], fill=MISS + (90,), outline=MISS + (255,),
                                width=lw + max(1, lw // 2))
                outside = [b for b in boxes[m] if not any(b[0] < g[2] and g[0] < b[2] and b[1] < g[3] and g[1] < b[3] for g in gtb)]
                info[m] = {"masks": len(boxes[m]), "text": len(gtb), "text_left": len(left), "masks_outside_text": len(outside)}
            img = Image.alpha_composite(img, ov)
            img = img.crop(crop)
            img = img.resize((round(img.width * sc), round(img.height * sc)), Image.LANCZOS).convert("RGB")
            if m == "old" and x.get("old_no_output"):  # the old container wrote no file: show the input dimmed, labelled
                img = Image.blend(img, Image.new("RGB", img.size, (20, 20, 20)), 0.72)
                dd = ImageDraw.Draw(img)
                font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", max(14, img.width // 18))
                for i, line in enumerate(["No output file written", x["old_no_output"]]):
                    f = font if i == 0 else ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", max(11, img.width // 28))
                    w = dd.textlength(line, font=f)
                    dd.text(((img.width - w) / 2, img.height / 2 - (28 if i == 0 else -8)), line, fill=(255, 255, 255), font=f)
                info["old"] |= {"no_output": True}
            p = f"{out}/{x['id']}_{m}.jpg"
            img.save(p, quality=88)
            panels[m] = os.path.basename(p)
        info.update({"panels": panels, "modality": e.get("modality"), "pi": pi, "frames": int(e.get("frames") or 1),
                     "size": [int(e["columns"]), int(e["rows"])], "derived": "DERIVED" in (e.get("image_type") or "")})
        meta.append(info)
        print(json.dumps(info))
    json.dump(meta, open(f"{out}/examples_meta.json", "w"), indent=1)


if __name__ == "__main__":
    main()
