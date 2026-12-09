#!/usr/bin/env python3
"""Composition and provenance of the training data of the default detector -> train_data.json for the infographic.

  train_data.py <out train_data.json> [--run runs/v13_v6s]

Rebuilds the training items of a train_det.py run from its runs/<name>/data.json exactly as train_det.py does
(dbdata.build_index, split_of; checked against the counts the run recorded) and counts them per training set and per
modality. A training item is one frame (detector input PNG). Text regions are the labelled boxes that are training
targets (dbdata.counted: at least two characters); ignore regions are not counted.

Provenance: real images are traced to their SeriesInstanceUID (pool images behind the generated images via
generated_v5/sources/<split>/medical/pool/sources.json, negatives and markers via data/v5/neg_in/negatives.json,
IDC sets from their reports) and looked up in the IDC index (idc-index: collection, DOI, licence); collection
citations come from DataCite (cached in datacite_cache.json next to the output). Images not in IDC are counted by
their local source (SIIM hackathon dataset, local image collection). Kaggle datasets are taken from the file path.

Overlap with the test sets: run in the work directory (rep/new_<set>.json, gt_<set>.json; see README), it counts per
test set the test images that are also training images (same SOPInstanceUID, also as the background of a generated
image), those whose own text is a training target there, and test images of a series with other images in training;
for a set with such images it writes gt_<set>_notrain.json without them (score.py <set>_notrain ...).

Needs idc-index (for the lookup) and the standard library; REPO (default: two levels above this script) is the
repository root with training/ and testdata/.
"""
import collections
import hashlib
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("REPO") or os.path.abspath(os.path.join(HERE, "..", ".."))
TR = os.path.join(REPO, "training")
sys.path.insert(0, HERE)
from score import modality_group  # noqa: E402

MIN_CHARS = 2  # dbdata.MIN_CHARS

# training sets of the run, in the order of its arguments: id, name, kind, description
SETS = {
    "gen_report.json": ("gen", "Generated text", "synthetic",
                        "Text drawn into medical images, screen captures and report pages: about 60 fonts, sizes, "
                        "colours, outlines and shadows, single lines and blocks at typical overlay positions."),
    "tilt_report.json": ("tilt", "Generated text, rotated and mirrored", "synthetic",
                         "As the generated text, with lines rotated by any angle and mirrored, like lead markers "
                         "and labels on rotated radiographs."),
    "markers_report.json": ("markers", "X-ray lead markers and initials", "real",
                            "Lead markers, technologist initials and positioning text on radiographs, mammograms and "
                            "angiograms, reviewed by hand on contact sheets."),
    "nq/train_report.json": ("nq", "Report pages", "real",
                             "Five report pages of a brain-MRI volumetry product, at 30 to 80 % of their size; labels "
                             "from the detections at full size."),
    "v6c/train_report.json": ("colour", "Colour renderings and viewer graphics", "synthetic",
                              "Colour volume renderings of procedural 3D phantoms (CBCT-, angiography- and "
                              "torso-like) and gray images as RGB, with viewer graphics (arrows, rulers, crosshairs, "
                              "ROI shapes) that are not text; text drawn in viewer colours; 20 % without text."),
    "us2/train/us_report_no_midib.json": ("us", "Ultrasound, set 1", "real",
                                          "Ultrasound overlays of five vendors (training series)."),
    "labels_c2/us_report.json": ("us2", "Ultrasound, set 2", "real",
                                 "Echocardiography, Doppler and gynaecological cine loops (training series; "
                                 "subsampled frames)."),
    "kaggle_other_report.json": ("kaggle", "Endoscopy and ultrasound (Kaggle)", "real",
                                 "Colonoscopy and capsule endoscopy overlays, breast and fetal ultrasound "
                                 "(training images)."),
    "kaggle_dental_report.json": ("dental", "Dental panoramic radiographs (Kaggle)", "real",
                                  "Left/right markers and labels on dental panoramic radiographs (training images)."),
    "idc6_xr_report.json": ("xr", "Radiographs (IDC)", "real",
                            "Lead markers, initials and labels on CR and DX chest radiographs (training series)."),
    "idc6_liver_report.json": ("liver", "Liver ultrasound cine loops (IDC)", "real",
                               "Contrast-enhanced liver ultrasound cine loops (training series)."),
    "neg_report.json": ("neg", "Images without text", "negative",
                        "CT, MR, PET, mammography, nuclear medicine and radiographs without burned-in text "
                        "(ultrasound left out), sampled at a fixed share of every batch."),
}


def set_of(report_path):
    for k, v in SETS.items():
        if report_path.endswith(k):
            return v
    raise SystemExit(f"unknown training set {report_path}")


def split_of(key, val_share):  # dbdata.split_of
    return "val" if int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < val_share else "train"


def index(report_path, png_dir, gt_path=None, skip=()):
    """dbdata.build_index: [(key, frame, n text targets, report entry, ground truth entry)]."""
    rep = json.load(open(report_path))
    gt = json.load(open(gt_path))["files"] if gt_path else {}
    out = []
    for e in rep["images"]:
        if e.get("status") != "ok" or not e.get("sop_instance_uid"):
            continue
        key = e["file"][len("/in/"):] if e["file"].startswith("/in/") else e["file"]
        if skip and key.startswith(tuple(skip)):
            continue
        n = int(e.get("frames_processed") or 0)
        t = gt.get(key, {"boxes": []}) if gt else {"boxes": []}
        for f in range(n):
            if not os.path.exists(os.path.join(png_dir, e["sop_instance_uid"] + (f"_frame{f}" if n > 1 else "") + ".png")):
                continue
            nb = sum(1 for b in t.get("boxes", []) if int(b.get("frame", 0)) == f and
                     (b.get("text") is None or len("".join(str(b.get("text")).split())) >= MIN_CHARS))
            out.append((key, f, nb, e, t))
    return out


def background(sid, key, t, pool, neg):
    """(kind of image, provenance key) of a training file. kind: real | phantom | screen | page | rendering."""
    if sid in ("gen", "tilt", "colour"):
        src = os.path.basename(t.get("source") or "")
        if src.startswith("pool_"):
            m = re.match(r"(pool_[a-z]+_\d+)", src)
            p = pool.get(m.group(1) + ".dcm") if m else None
            if p is None:
                raise SystemExit(f"{key}: pool source {src} not found")
            return "real", ("pool", p["original"], p["series_instance_uid"])
        kind = "rendering" if src.startswith("render") else "screen" if src.startswith("screen") else \
            "page" if src.startswith("page") else "phantom"
        return kind, None
    if sid in ("markers", "neg"):
        p = neg[key]
        return "real", ("pool", p["original"], p["series_instance_uid"])
    if sid in ("kaggle", "dental"):
        return "real", ("kaggle", key, None)
    if sid == "nq":
        return "real", ("pages", t.get("source") or key, None)
    return "real", ("idc", key, None)  # series UID from the report entry


def pct(a, b):
    return None if not b else round(100.0 * a / b, 2)


def main():
    out_path = os.path.abspath(sys.argv[1])
    work = os.getcwd()
    run = sys.argv[sys.argv.index("--run") + 1] if "--run" in sys.argv else "runs/v13_v6s"
    os.chdir(TR)
    d = json.load(open(f"{run}/data.json"))
    a = d["args"]
    ignore_n = sum(len(v) for v in json.load(open(a["ignore"])).values())
    pool = {}
    for split in ("train",):
        for x in json.load(open(f"{REPO}/testdata/generated_v5/sources/{split}/medical/pool/sources.json"))["files"]:
            pool[x["file"]] = x
    neg = {x["file"]: x for x in json.load(open("data/v5/neg_in/negatives.json"))["files"]}

    specs = [(r, p, g, 1.0) for r, p, g in a["data"]] + [(r, p, g, float(w)) for r, p, g, w in a["extra_data"]]
    specs += [(r, p, None, None) for r, p in a["negatives"]]
    sets, items = [], []
    for r, p, g, w in specs:
        sid, name, kind, desc = set_of(r)
        it = [x for x in index(r, p, g, a["skip_negatives"] if g is None else ()) if split_of(x[0], a["val_share"]) == "train"]
        sets.append({"id": sid, "name": name, "kind": kind, "description": desc, "weight": w, "_items": it})
        items += [(sid,) + x for x in it]
    pos = [s for s in sets if s["kind"] != "negative"]
    n_pos = sum(len(s["_items"]) for s in pos)
    n_neg = sum(len(s["_items"]) for s in sets if s["kind"] == "negative")
    n_extra = sum(len(s["_items"]) for s in pos if s["weight"] != 1.0)
    if (n_pos, n_extra, n_neg) != (d["train_text"], d["train_extra"], d["train_negatives"]):
        raise SystemExit(f"rebuilt {n_pos}/{n_extra}/{n_neg}, run recorded {d['train_text']}/{d['train_extra']}/{d['train_negatives']}")
    wsum = sum(s["weight"] * len(s["_items"]) for s in pos)
    nw = a["negative_weight"]

    series = {}   # provenance unit -> series UID; unit = (origin, file)
    seen_sop = collections.defaultdict(set)   # SOPInstanceUID of a real training image -> training sets
    target_sop = collections.Counter()        # ... -> labelled real text regions there
    seen_series = set()
    by_mod = collections.defaultdict(collections.Counter)
    seen_mod = set()
    out_sets = []
    for s in sets:
        it = s.pop("_items")
        files = {}
        c = collections.Counter()
        mods = collections.defaultdict(collections.Counter)
        bg = collections.Counter()
        for key, f, nb, e, t in it:
            m = modality_group(e)
            if s["id"] in ("gen", "tilt", "colour"):
                src = re.match(r"(pool_[a-z]+_\d+)", os.path.basename(t.get("source") or ""))
                if src:
                    x = pool[src.group(1) + ".dcm"]
                    seen_sop[x["sop_instance_uid"]].add(s["id"])
                    seen_series.add(x["series_instance_uid"])
                    target_sop[x["sop_instance_uid"]] += sum(1 for b in t.get("boxes", []) if b.get("label") == "marker")
            else:
                seen_sop[e["sop_instance_uid"]].add(s["id"])
                seen_series.add(e.get("series_instance_uid"))
                target_sop[e["sop_instance_uid"]] += nb
            c["frames"] += 1
            c["frames_with_text"] += nb > 0
            c["text_boxes"] += nb
            mods[m]["frames"] += 1
            mods[m]["text_boxes"] += nb
            if key not in files:
                kind, prov = background(s["id"], key, t, pool, neg)
                files[key] = (kind, prov)
                bg[kind] += 1
                mods[m]["files"] += 1
                if prov:
                    origin, ref, uid = prov
                    series[(origin, ref)] = uid or e.get("series_instance_uid")
            src = "synthetic" if s["kind"] == "synthetic" else "real"
            bm = by_mod[m]
            bm["frames"] += 1
            if (s["id"], key) not in seen_mod:
                seen_mod.add((s["id"], key))
                bm["files"] += 1
            bm[f"text_boxes_{src}"] += nb
            bm["frames_with_text"] += nb > 0
            bm["frames_without_text"] += nb == 0
            bm["frames_" + ("negative" if s["kind"] == "negative" else src)] += 1
        share = (1 - nw) * s["weight"] * len(it) / wsum if s["kind"] != "negative" else nw
        out_sets.append({**s, "files": len(files), **dict(c), "frames_without_text": c["frames"] - c["frames_with_text"],
                         "sample_share": round(100 * share, 2), "backgrounds": dict(bg),
                         "modalities": {m: dict(v) for m, v in sorted(mods.items(), key=lambda kv: -kv[1]["frames"])}})

    # provenance: IDC lookup of every series UID
    prov = collections.Counter()
    by_origin = collections.Counter(o for o, _ in series)
    uids = sorted({u for u in series.values() if u})
    cols = {}
    try:
        from idc_index import index as idc
        cl = idc.IDCClient()
        cl.fetch_index("collections_index")
        ser = {}
        for i in range(0, len(uids), 2000):
            q = ",".join(f"'{u}'" for u in uids[i:i + 2000])
            for r in cl.sql_query("SELECT SeriesInstanceUID, collection_id, source_DOI, license_short_name FROM index "
                                  f"WHERE SeriesInstanceUID IN ({q})").itertuples():
                ser[r.SeriesInstanceUID] = (r.collection_id, (r.source_DOI or "").lower(), r.license_short_name)
        names = {r.collection_id: r.collection_name for r in
                 cl.sql_query("SELECT collection_id, collection_name FROM collections_index").itertuples()}
        idc_version = cl.get_idc_version()
    except ImportError:
        ser, names, idc_version = {}, {}, None
    cpath = os.path.join(os.path.dirname(os.path.abspath(out_path)), "datacite_cache.json")
    cache = json.load(open(cpath)) if os.path.exists(cpath) else {}
    local = collections.Counter()
    kaggle = collections.Counter()
    for (origin, ref), uid in series.items():
        if origin == "kaggle":
            kaggle[ref.split("/")[0].replace("__", "/")] += 1
        elif origin == "pages":
            local["pages"] += 1
        elif uid in ser:
            cid, doi, lic = ser[uid]
            e = cols.setdefault(cid, {"id": cid, "name": names.get(cid, cid), "doi": doi, "licence": lic,
                                      "images": 0, "series": set(), "via": collections.Counter()})
            e["images"] += 1
            e["series"].add(uid)
            e["via"][ref.split("/")[0] if origin == "pool" else "idc"] += 1
        else:
            local[ref.split("/")[0] if origin == "pool" else "idc_missing"] += 1
    out_cols = []
    for cid, e in sorted(cols.items(), key=lambda kv: kv[1]["name"].lower()):
        ref = None
        if e["doi"]:
            if e["doi"] not in cache:
                at = json.load(urllib.request.urlopen(f"https://api.datacite.org/dois/{e['doi']}", timeout=30))["data"]["attributes"]
                cache[e["doi"]] = {"title": at["titles"][0]["title"], "year": at.get("publicationYear"),
                                   "publisher": at.get("publisher"),
                                   "creators": [[c.get("familyName") or c.get("name"), c.get("givenName") or ""] for c in at["creators"]],
                                   "rights": [r.get("rights") for r in at.get("rightsList", [])]}
            dc = cache[e["doi"]]
            from sources import authors
            ref = f"{authors(dc['creators'])} {' '.join(dc['title'].split())}. {dc['publisher']}; {dc['year']}."
        out_cols.append({"id": cid, "name": e["name"], "doi": e["doi"], "licence": e["licence"], "reference": ref,
                         "images": e["images"], "series": len(e["series"]), "via": dict(e["via"])})
    json.dump(cache, open(cpath, "w"), indent=1, ensure_ascii=False)

    overlap = {}
    for sid in ("midib", "markers", "idc6", "us", "us2", "kaggle", "ctmr"):
        rp = os.path.join(work, "rep", f"new_{sid}.json")
        if not os.path.exists(rp):
            continue
        rep = [e for e in json.load(open(rp))["images"] if e.get("status") == "ok"]
        img = [e for e in rep if e["sop_instance_uid"] in seen_sop]
        overlap[sid] = {"images": len(rep), "same_image": len(img),
                        "same_image_text_target": sum(1 for e in img if target_sop[e["sop_instance_uid"]] > 0),
                        "same_series_other_image": sum(1 for e in rep if e["sop_instance_uid"] not in seen_sop and
                                                       e.get("series_instance_uid") in seen_series),
                        "via": dict(collections.Counter("+".join(sorted(seen_sop[e["sop_instance_uid"]])) for e in img))}
        gp = os.path.join(work, f"gt_{sid}.json")
        if img and os.path.exists(gp):
            gt = json.load(open(gp))
            drop = {e["file"][len("/input/"):] if e["file"].startswith("/input/") else e["file"] for e in img}
            gt["files"] = {k: v for k, v in gt["files"].items() if k not in drop}
            overlap[sid]["notrain_images"] = len(gt["files"])
            json.dump(gt, open(os.path.join(work, f"gt_{sid}_notrain.json"), "w"), indent=1)

    out = {"run": os.path.basename(run.rstrip("/")),
           "base_model": os.path.basename(os.path.dirname(a["base"])),
           "epochs": a["epochs"], "iters_per_epoch": a["iters_per_epoch"], "batch": a["batch"],
           "samples_drawn": a["epochs"] * a["iters_per_epoch"] * a["batch"], "crop": a["crop"],
           "negative_share": nw, "val_share": a["val_share"],
           "frames": n_pos + n_neg, "frames_text_sets": n_pos, "frames_negatives": n_neg,
           "files": sum(s["files"] for s in out_sets),
           "text_boxes": sum(s["text_boxes"] for s in out_sets),
           "text_boxes_synthetic": sum(s["text_boxes"] for s in out_sets if s["kind"] == "synthetic"),
           "text_boxes_real": sum(s["text_boxes"] for s in out_sets if s["kind"] == "real"),
           "ignore_regions": ignore_n,
           "backgrounds": dict(sum((collections.Counter(s["backgrounds"]) for s in out_sets), collections.Counter())),
           "sets": out_sets, "test_overlap": overlap,
           "by_modality": {m: dict(v) for m, v in sorted(by_mod.items(), key=lambda kv: -kv[1]["frames"])},
           "sources": {"idc_version": idc_version, "collections": out_cols, "kaggle": dict(kaggle),
                       "local": dict(local), "real_images": len(series)}}
    json.dump(out, open(out_path, "w"), indent=1, ensure_ascii=False)
    print(f"{out['frames']:,} frames ({n_pos:,} in text sets, {n_neg:,} negatives), {out['files']:,} files, "
          f"{out['text_boxes']:,} text regions ({out['text_boxes_synthetic']:,} synthetic, {out['text_boxes_real']:,} real); "
          f"real images {len(series):,}: {len(out_cols)} IDC collections, not in IDC {dict(local)}, Kaggle {sum(kaggle.values())}")


if __name__ == "__main__":
    main()
