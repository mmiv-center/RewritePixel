#!/usr/bin/env python3
"""Collect the scores of all test sets into summary.json for the infographic.

  summarize.py <out summary.json>

Needs score_<set>.json (score.py) for every set, and the upstream logs (logs/<set>/*.txt) for the robustness counts.
"""
import collections
import glob
import json
import os
import re
import sys

from score import modality_group

W = os.path.dirname(os.path.abspath(__file__))

SETS = [
    ("midib", "MIDI-B synthetic validation set",
     "Validation data of the TCIA Medical Image De-Identification Benchmark (MIDI-B) with synthetic patient data "
     "burned into the pixels: names, birth dates and technologist initials. Not used for training.",
     "TCIA, DOI 10.7937/cf2p-aw56"),
    ("markers", "X-ray lead markers and initials",
     "Computed and digital radiographs (CR/DX) with lead markers, technologist initials and positioning text, labelled "
     "by hand. Held-out series.", "Dataset v5 pool: T7data, hackathon dataset, IDC"),
    ("idc6", "Radiographs and liver ultrasound",
     "CR/DX radiographs and liver ultrasound cine loops from IDC, labelled according to the common labelling rules. "
     "Held-out series.",
     "IDC: COVID-19-NY-SBU, LIDC-IDRI, COVID-19-AR, B-mode-and-CEUS-Liver"),
    ("us", "Ultrasound, set 1",
     "Text overlays of five vendors (GE, Philips, Siemens, SonoSite, Acuson). Held-out series.",
     "IDC: CMB, CPTAC, VAREPOP-APOLLO, B-mode-and-CEUS-Liver"),
    ("us2", "Ultrasound, set 2",
     "Echocardiography with Doppler, venous duplex and gynaecological cine loops; text on many frames of each loop. "
     "Held-out series.",
     "IDC: CMB-CRC, CMB-MEL, CPTAC-STAD, CPTAC-UCEC"),
    ("kaggle", "Endoscopy, dental and ultrasound images",
     "Colonoscopy and capsule endoscopy overlays (date, time, device), left/right markers on dental panoramic "
     "radiographs, breast and fetal ultrasound, converted to DICOM Secondary Capture. Held-out images.",
     "Kaggle: Hyper-Kvasir, GastroVision, KAUHC, Kyucapsule, dental panoramic, BUSI, BUS-UCLM, fetal US"),
    ("ctmr", "CT and MR secondary captures",
     "Up to eight images per series from 116 CT and MR series of 29 IDC collections (46 series with text): dose "
     "reports, contrast-injector reports, measurement and ROI labels, viewer annotations, 3D renderings with "
     "orientation letters, breast-MR maximum-intensity projections, slice numbers on localizer images, colour maps, "
     "and text-free reformats and fusions. Labelled by reviewing every box of five detectors, plus a search of one "
     "complete image per series for text no detector found. Held-out series.",
     "IDC: 29 CT/MR collections (CC BY 3.0/4.0), e.g. CMB-CRC, TCGA-BRCA, ISPY1, QIBA-CT-Liver-Phantom, CPTAC"),
]
SHORT = {"midib": "MIDI-B (synthetic PHI)", "markers": "X-ray markers", "idc6": "Radiographs and liver US",
         "us": "Ultrasound, set 1", "us2": "Ultrasound, set 2", "kaggle": "Endoscopy, dental, US",
         "ctmr": "CT and MR captures"}
MOD_NAMES = {"CT": "CT", "MR": "MR", "PT": "PET", "US": "Ultrasound", "MG": "Mammography (2D)",
             "DBT": "Breast tomosynthesis (3D)", "DX": "Digital X-ray (DX)",
             "CR": "Computed radiography (CR)", "ES": "Endoscopy", "PX": "Dental panoramic", "XA": "Angiography (XA)"}


def pct(a, b):
    return None if not b else round(100.0 * a / b, 2)


def block(c):
    return {"text_boxes": c["text_boxes"], "found": c["found"], "removed": c["removed"],
            "found_pct": pct(c["found"], c["text_boxes"]), "removed_pct": pct(c["removed"], c["text_boxes"]),
            "images": c["units"], "images_with_text": c["text_units"], "images_clean": c["clean_units"],
            "clean_pct": pct(c["clean_units"], c["text_units"]),
            "images_false_mask": c["fp_units"], "false_mask_pct": pct(c["fp_units"], c["units"]),
            "images_without_text": c["notext_units"], "notext_false_mask": c["fp_notext_units"],
            "notext_false_mask_pct": pct(c["fp_notext_units"], c["notext_units"]),
            "area_outside_pct": pct(c["area_outside"], c["units"])}


def main():
    out = {"sets": [], "by_modality": {}, "totals": {}, "robustness": {}}
    pooled = {m: collections.defaultdict(collections.Counter) for m in ("old", "new")}
    tot = {m: collections.Counter() for m in ("old", "new")}
    composition = collections.defaultdict(lambda: collections.Counter())
    for sid, name, desc, src in SETS:
        sc = json.load(open(f"{W}/score_{sid}.json"))
        st = sc["stats"]
        mods = sorted(k for k in st["new"] if k != "all")
        rep = [e for e in json.load(open(f"{W}/rep/new_{sid}.json"))["images"] if e.get("status") == "ok"]
        frames = collections.Counter()
        files = collections.Counter()
        derived = collections.Counter()
        multi = collections.Counter()
        for e in rep:
            m = modality_group(e)
            files[m] += 1
            frames[m] += int(e.get("frames") or 1)
            derived[m] += "DERIVED" in (e.get("image_type") or "")
            multi[m] += int(e.get("frames") or 1) > 1
        s = {"id": sid, "name": name, "short": SHORT[sid], "description": desc, "source": src,
             "old": block(collections.Counter(st["old"]["all"])), "new": block(collections.Counter(st["new"]["all"])),
             "base": block(collections.Counter(st["base"]["all"])) if "base" in st else None,
             "modalities": {m: {"images": files[m], "frames": frames[m], "derived": derived[m], "multiframe": multi[m],
                                "scored_images": st["new"][m]["units"], "text_boxes": st["new"][m].get("text_boxes", 0),
                                "images_with_text": st["new"][m].get("text_units", 0)} for m in mods},
             "by_modality": {m: {"old": block(collections.Counter(st["old"][m])),
                                 "new": block(collections.Counter(st["new"][m]))} for m in mods}}
        nt = f"{W}/score_{sid}_notrain.json"   # the set without its images that also occur in training (train_data.py)
        if os.path.exists(nt):
            sn = json.load(open(nt))["stats"]
            s["notrain"] = {k: block(collections.Counter(sn[k]["all"])) for k in sn}
        out["sets"].append(s)
        for m in mods:
            for k in ("old", "new"):
                pooled[k][m].update(st[k][m])
            c = composition[m]
            c["images"] += files[m]
            c["frames"] += frames[m]
            c["text_boxes"] += st["new"][m].get("text_boxes", 0)
            c["images_with_text"] += st["new"][m].get("text_units", 0)
            c["derived"] += derived[m]
            c["multiframe"] += multi[m]
            c["sets"] += 0
            composition[m].setdefault("_sets", 0)
        for k in ("old", "new"):
            tot[k].update(st[k]["all"])
    out["totals"] = {k: block(tot[k]) for k in ("old", "new")}
    held = {k: collections.Counter() for k in ("old", "new")}
    for s in out["sets"]:
        if s["id"] != "midib":
            for k in ("old", "new"):
                held[k].update(json.load(open(f"{W}/score_{s['id']}.json"))["stats"][k]["all"])
    out["totals_heldout"] = {k: block(held[k]) for k in ("old", "new")}
    # base model (PP-OCRv6-small as published) vs fine-tuned, pooled over the sets that were run with both
    bsets = [s["id"] for s in out["sets"] if s["base"]]
    bt = {k: collections.Counter() for k in ("old", "new", "base")}
    for sid in bsets:
        for k in bt:
            bt[k].update(json.load(open(f"{W}/score_{sid}.json"))["stats"][k]["all"])
    out["totals_base"] = {"sets": bsets, **{k: block(bt[k]) for k in bt}}
    # published model with PaddleOCR's default box threshold 0.6 (score_<set>_b06.json; MIDI-B as a random sample)
    b06 = {}
    for sid in bsets:
        f = f"{W}/score_{sid}_b06.json" if sid != "midib" else f"{W}/score_midib_s_b06.json"
        if os.path.exists(f):
            st6 = json.load(open(f))["stats"]
            b06[sid] = {k: block(collections.Counter(st6[k]["all"])) for k in ("new", "base")}
    if b06:
        p6 = {k: collections.Counter() for k in ("new", "base")}
        for sid in b06:
            f = f"{W}/score_{sid}_b06.json" if sid != "midib" else f"{W}/score_midib_s_b06.json"
            for k in p6:
                p6[k].update(json.load(open(f))["stats"][k]["all"])
        out["base_thresh06"] = {"sets": b06, "pooled": {k: block(p6[k]) for k in p6},
                                "midib_sample": len(json.load(open(f"{W}/rep/new_midib_s.json"))["images"])
                                if os.path.exists(f"{W}/rep/new_midib_s.json") else None}
        f = f"{W}/score_midib_s_padnone.json"   # same MIDI-B sample, box threshold 0.2, detector input not padded
        if os.path.exists(f):
            out["base_thresh06"]["midib_sample_pad_none"] = block(collections.Counter(json.load(open(f))["stats"]["base"]["all"]))
    # images whose frame 0 ends up more than half black (new and base reports; single-frame view)
    import numpy as np
    for s in out["sets"]:
        if not s["base"]:
            continue
        for k in ("new", "base"):
            half = 0
            for e in json.load(open(f"{W}/rep/{k}_{s['id']}.json"))["images"]:
                if e.get("status") != "ok":
                    continue
                a = np.zeros((int(e["rows"]), int(e["columns"])), bool)
                for bx in e.get("boxes", []):
                    if bx.get("action") == "mask" and int(bx.get("frame", 0)) == 0:
                        x1, y1, x2, y2 = (int(v) for v in (bx.get("mask_box") or bx["box"]))
                        a[max(0, y1):y2, max(0, x1):x2] = True
                half += a.mean() > 0.5
            s[k]["images_half_black"] = int(half)
    out["by_modality"] = {m: {"name": MOD_NAMES.get(m, m), "old": block(pooled["old"][m]), "new": block(pooled["new"][m]),
                              "composition": {k: v for k, v in composition[m].items() if not k.startswith("_") and k != "sets"},
                              "in_sets": [s["id"] for s in out["sets"] if m in s["modalities"]]}
                          for m in sorted(pooled["new"], key=lambda m: -composition[m]["images"])}
    rb = json.load(open(f"{W}/robustness.json")) if os.path.exists(f"{W}/robustness.json") else {}
    out["robustness"] = rb
    json.dump(out, open(sys.argv[1], "w"), indent=1)
    t = out["totals"]
    print("all sets: removed", t["old"]["removed_pct"], "->", t["new"]["removed_pct"], " false-mask images",
          t["old"]["false_mask_pct"], "->", t["new"]["false_mask_pct"])


if __name__ == "__main__":
    main()
