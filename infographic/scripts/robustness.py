#!/usr/bin/env python3
"""Robustness counts of the old container and frame statistics, for the infographic (robustness.json)."""
import collections, glob, json, os, re
W = os.path.dirname(os.path.abspath(__file__))
R = "/Users/haukebartsch/src/RewritePixel2"
SETS = ["midib", "markers", "idc6", "us", "us2", "kaggle", "ctmr"]
HANDLED = {"RGB", "MONOCHROME2", "YBR_FULL_422"}
no_out = collections.Counter(); later = 0; read_fail = 0
for s in SETS:
    rep = [e for e in json.load(open(f"{W}/rep/new_{s}.json"))["images"] if e.get("status") == "ok"]
    ok = {re.sub("/+", "/", e["file"].replace("/input/", "", 1)) for e in rep}
    for e in rep:
        pi = (e.get("photometric_interpretation_gdcm") or "").strip()
        if pi not in HANDLED:
            no_out[pi] += 1
    for f in glob.glob(f"{W}/logs/{s}/c*.txt"):
        for l in open(f, errors="replace"):
            m = re.search(r'Failed to read: "/input/(.*)" in thread', l)
            if m and re.sub("/+", "/", m.group(1)) in ok:
                read_fail += 1
    if s != "midib":
        gt = json.load(open(f"{W}/gt_{s}.json"))["files"]
        later += sum(1 for v in gt.values() for b in v["boxes"] if int(b.get("frame", 0)) > 0)
ver = {"match": 0, "total": 0}
for l in open(f"{W}/verify_all.txt"):
    m = re.match(r"(\w+): match (\d+), differ (\d+)", l)  # noqa
    if m:
        ver["match"] += int(m.group(2)); ver["total"] += int(m.group(2)) + int(m.group(3))
runs = [l for l in open(f"{W}/chunk_status_run1.txt")]
crashed = sum(1 for l in runs if "exit 139" in l)
out = {"no_output": dict(no_out), "no_output_total": sum(no_out.values()), "boxes_later_frames": later,
       "read_failures": read_fail, "crashed_batches": crashed, "batches": len(runs),
       "leak_run_files": 8603, "leak_run_written": 5967,
       "verified_match": ver["match"], "verified_total": ver["total"]}
json.dump(out, open(f"{W}/robustness.json", "w"), indent=1)
print(out)
