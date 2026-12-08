#!/usr/bin/env python3
"""Provenance of every test image: source collection, licence, citation and download route -> sources.json.

  sources.py <out sources.json>

Run in the work directory (W, default: current directory) with gt_<set>.json and in/<set>/ (markers, idc6, us, us2);
the CT/MR images are read from testdata/idc-ctmr/use. Needs pydicom and idc-index (collection, source_DOI and licence
of each SeriesInstanceUID from the IDC index); citations of the collection DOIs come from the DataCite API (cached in
datacite_cache.json). Kaggle and journal references are fixed below: taken from the Kaggle dataset pages (Kaggle MCP
server, 2026-12-06) and checked against Crossref.
"""
import collections
import json
import os
import sys
import urllib.request

import pydicom
from idc_index import index

W = os.environ.get("W", os.getcwd())
REPO = os.environ.get("REPO") or os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
ROOTS = {"markers": f"{W}/in/markers", "idc6": f"{W}/in/idc6", "us": f"{W}/in/us", "us2": f"{W}/in/us2",
         "ctmr": f"{REPO}/testdata/idc-ctmr/use"}
NEG = f"{REPO}/training/data/v5/neg_in/negatives.json"   # pool file -> original file (markers set)

KAGGLE = [  # Kaggle id, short name, licence on Kaggle, reference, note
    ("kelkalot/the-hyper-kvasir-dataset", "HyperKvasir", "CC BY 4.0",
     "Borgli H, Thambawita V, Smedsrud PH, et al. HyperKvasir, a comprehensive multi-class image and video dataset "
     "for gastrointestinal endoscopy. Sci Data. 2020;7:283.", "10.1038/s41597-020-00622-y",
     "Terms of use: research and education; commercial use requires permission."),
    ("orvile/gastrovision-gastrointestinal-disease-detection", "GastroVision", "CC BY 4.0",
     "Jha D, Sharma V, Riegler M, Halvorsen P, Bagci U. GastroVision. Open Science Framework; 2023. osf.io/84e7f.",
     None, "Re-upload of the OSF release."),
    ("nisarahmedrana/capsule-endoscopy-dataset-kauhc", "KAUHC capsule endoscopy", "Apache-2.0",
     "Ghandorh H, Bali HH, Yafooz WMS, Boulila W, Alsahafi M. King Abdulaziz University Hospital Capsule dataset: a "
     "novel small-bowel endoscopic image repository from Saudi Arabia. Data Brief. 2024;57:111093.",
     "10.1016/j.dib.2024.111093", ""),
    ("capsuleyolo/kyucapsule", "SEE-AI capsule endoscopy", "CC BY 4.0",
     "Yokote A, Umeno J, Kawasaki K, et al. Small bowel capsule endoscopy examination and open access database with "
     "artificial intelligence: the SEE-artificial intelligence project. DEN Open. 2024;4(1):e258.",
     "10.1002/deo2.258", ""),
    ("lokisilvres/dental-disease-panoramic-detection-dataset", "Dental panoramic radiographs", "Apache-2.0",
     "No publication listed; source given on Kaggle: Roboflow.", None, "Origin and original licence not documented."),
    ("aryashah2k/breast-ultrasound-images-dataset", "BUSI", "CC0-1.0",
     "Al-Dhabyani W, Gomaa M, Khaled H, Fahmy A. Dataset of breast ultrasound images. Data Brief. 2020;28:104863.",
     "10.1016/j.dib.2019.104863", "Re-upload; licence as listed on Kaggle."),
    ("orvile/bus-uclm-breast-ultrasound-dataset", "BUS-UCLM", "CC BY 4.0",
     "Vallez N, Bueno G, Deniz O, Rienda MA, Pastor C. BUS-UCLM: breast ultrasound lesion segmentation dataset. "
     "Mendeley Data, V1; 2024.", "10.17632/7fvgj4jsp7.1", "Re-upload of the Mendeley Data release."),
    ("orvile/ultrasound-fetus-dataset", "Ultrasound Fetus Dataset", "CC BY 4.0",
     "Anitha A. Ultrasound Fetus Dataset. Mendeley Data, V1; 2024.", "10.17632/yrzzw9m6kk.1",
     "Re-upload of the Mendeley Data release."),
]
MIDIB = {"name": "MIDI-B", "licence": "CC BY 4.0", "doi": "10.7937/cf2p-aw56",
         "reference": "Rutherford MW, Nolan T, Pei L, et al. Data in Support of the MIDI-B Challenge "
                      "(MIDI-B-Synthetic-Validation, MIDI-B-Curated-Validation, MIDI-B-Synthetic-Test, "
                      "MIDI-B-Curated-Test), Version 1. The Cancer Imaging Archive; 2025."}
GENERAL = [
    ("Clark K, Vendt B, Smith K, et al. The Cancer Imaging Archive (TCIA): maintaining and operating a public "
     "information repository. J Digit Imaging. 2013;26(6):1045–1057.", "10.1007/s10278-013-9622-7"),
    ("Fedorov A, Longabaugh WJR, Pot D, et al. National Cancer Institute Imaging Data Commons: toward transparency, "
     "reproducibility, and scalability in imaging artificial intelligence. RadioGraphics. 2023;43(12):e230180.",
     "10.1148/rg.230180"),
]


def datacite(doi, cache):
    if doi not in cache:
        a = json.load(urllib.request.urlopen(f"https://api.datacite.org/dois/{doi}", timeout=30))["data"]["attributes"]
        cache[doi] = {"title": a["titles"][0]["title"], "year": a.get("publicationYear"), "publisher": a.get("publisher"),
                      "creators": [[c.get("familyName") or c.get("name"), c.get("givenName") or ""] for c in a["creators"]],
                      "rights": [r.get("rights") for r in a.get("rightsList", [])]}
    return cache[doi]


def authors(cr):
    def one(f, g):
        f = " ".join(f.split())
        if "," in f and not g:
            f, g = (x.strip() for x in f.split(",", 1))
        return f"{f} {''.join(p[0] for p in g.replace('-', ' ').replace('.', ' ').split())}".strip() if g else f
    names = [one(f, g) for f, g in cr]
    return ", ".join(names[:3]) + (", et al." if len(names) > 3 else ".")


def main():
    neg = {x["file"]: x["original"] for x in json.load(open(NEG))["files"]}
    files = {}   # set -> [(rel, series uid, local)]
    for s, root in ROOTS.items():
        rows = []
        for rel in json.load(open(f"{W}/gt_{s}.json"))["files"]:
            ds = pydicom.dcmread(os.path.join(root, rel), stop_before_pixels=True)
            orig = rel if rel.startswith("t7/") else neg.get(rel, "") if s == "markers" else ""
            rows.append((rel, str(ds.SeriesInstanceUID), orig.startswith("t7/")))
        files[s] = rows
    c = index.IDCClient()
    c.fetch_index("collections_index")
    uids = sorted({u for rows in files.values() for _, u, _ in rows})
    df = c.sql_query("SELECT SeriesInstanceUID, collection_id, source_DOI, license_short_name FROM index "
                     "WHERE SeriesInstanceUID IN (%s)" % ",".join(f"'{u}'" for u in uids))
    ser = {r.SeriesInstanceUID: (r.collection_id, r.source_DOI, r.license_short_name) for r in df.itertuples()}
    names = {r.collection_id: r.collection_name for r in
             c.sql_query("SELECT collection_id, collection_name FROM collections_index").itertuples()}
    cpath = f"{W}/datacite_cache.json"
    cache = json.load(open(cpath)) if os.path.exists(cpath) else {}
    cols = collections.defaultdict(lambda: {"sets": collections.defaultdict(lambda: {"images": 0, "series": set()}),
                                            "local_images": 0})
    unknown = collections.Counter()
    for s, rows in files.items():
        for rel, u, local in rows:
            if u not in ser:
                unknown[s] += 1
                continue
            cid, doi, lic = ser[u]
            e = cols[cid]
            e.update(doi=doi.lower(), licence=lic)
            e["sets"][s]["images"] += 1
            e["sets"][s]["series"].add(u)
            e["local_images"] += local
    out_cols = []
    for cid, e in sorted(cols.items(), key=lambda kv: names.get(kv[0], kv[0]).lower()):
        d = datacite(e["doi"], cache)
        out_cols.append({"id": cid, "name": names.get(cid, cid), "doi": e["doi"], "licence": e["licence"],
                         "reference": f"{authors(d['creators'])} {' '.join(d['title'].split())}. {d['publisher']}; {d['year']}.",
                         "datacite_rights": d["rights"], "local_images": e["local_images"],
                         "sets": {s: {"images": v["images"], "series": len(v["series"])} for s, v in e["sets"].items()}})
    json.dump(cache, open(cpath, "w"), indent=1, ensure_ascii=False)
    kag = collections.Counter(rel.split("/")[0] for rel in json.load(open(f"{W}/gt_kaggle.json"))["files"])
    out = {"idc_version": c.get_idc_version(), "idc_index_version": getattr(index, "__version__", ""),
           "collections": out_cols, "unknown": dict(unknown), "midib": MIDIB,
           "kaggle": [{"kaggle": k, "name": n, "licence": l, "reference": r, "doi": d, "note": note,
                       "images": kag[k.replace("/", "__")]} for k, n, l, r, d, note in KAGGLE],
           "general": [{"reference": r, "doi": d} for r, d in GENERAL]}
    json.dump(out, open(sys.argv[1], "w"), indent=1, ensure_ascii=False)
    print(len(out_cols), "IDC collections;", "not in IDC:", dict(unknown), "; Kaggle images:", sum(kag.values()))


if __name__ == "__main__":
    main()
