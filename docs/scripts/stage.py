import json,os,sys
R="/Users/haukebartsch/src/RewritePixel2"
sets={"us":("training/data/us/labels_c","testdata/idc-us/dicom"),
      "kaggle":("training/data/v7/kaggle/labels_c","training/data/v7/kaggle_dicom"),
      "idc6":("training/data/v7/idc6/labels_c","testdata/idc-v6/use"),
      "us2":("training/data/us2/labels_c2","testdata/idc-us2/dicom"),
      "markers":("training/data/v5/markers/labels_m","training/data/v5/neg_in|training/data/v5/pool_in")}
W=sys.argv[1]
for n,(lab,root) in sets.items():
    g=json.load(open(f"{R}/{lab}/heldout_ground_truth.json"))["files"]
    for k in g:
        src=next(os.path.realpath(f"{R}/{r}/{k}") for r in root.split("|") if os.path.exists(f"{R}/{r}/{k}")); dst=f"{W}/in/{n}/{k}"
        os.makedirs(os.path.dirname(dst),exist_ok=True)
        if not os.path.exists(dst): os.link(src,dst)
    json.dump({"files":g},open(f"{W}/gt_{n}.json","w"))
    print(n,len(g))
