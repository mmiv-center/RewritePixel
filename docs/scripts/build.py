#!/usr/bin/env python3
"""Build the infographic: index.html (data embedded) and img/ from summary.json, examples and robustness counts.

  build.py <summary.json> <examples dir (render.py output)> <examples.json> <out dir>
"""
import collections
import glob
import json
import os
import shutil
import sys

W = os.path.dirname(os.path.abspath(__file__))
summary = json.load(open(sys.argv[1]))
exdir, exspec, out = sys.argv[2], json.load(open(sys.argv[3])), sys.argv[4]
meta = {m["id"]: m for m in json.load(open(f"{exdir}/examples_meta.json"))}
rb = summary["robustness"]
sets = {s["id"]: s for s in summary["sets"]}
T = summary["totals"]
mb = sets["midib"]
cm = sets["ctmr"]
TB = summary["totals_base"]
bsets = [sets[i] for i in TB["sets"]]
held_ids = [i for i in TB["sets"] if i != "ctmr"]
B6 = summary["base_thresh06"]
TD = json.load(open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), "train_data.json")))
OV = TD["test_overlap"]
SNAME = {s["id"]: s["name"] for s in summary["sets"]}
PHRASE = {"midib": "MIDI-B", "markers": "X-ray marker", "idc6": "IDC radiograph",
          "us": "ultrasound set 1", "us2": "ultrasound set 2", "kaggle": "Kaggle", "ctmr": "CT/MR capture"}
ov_sets = [i for i in SNAME if OV.get(i, {}).get("same_image") or OV.get(i, {}).get("same_series_other_image")]
free_sets = [i for i in SNAME if i in OV and i not in ov_sets]
h6 = {k: collections.Counter() for k in ("new", "base")}
for sid, v in B6["sets"].items():
    if sid != "midib":
        for k in h6:
            h6[k].update({"removed": v[k]["removed"], "text_boxes": v[k]["text_boxes"]})
rm6 = 100.0 * h6["base"]["removed"] / h6["base"]["text_boxes"]


def p(v, d=1):
    return f"{v:.{d}f}"


examples = []
for x in exspec:
    m = meta[x["id"]]
    examples.append({k: x[k] for k in ("title", "tag", "why", "input_note") if k in x} |
                    {"old_note": x.get("old_note"), "panels": m["panels"], "old": m["old"], "new": m["new"]})
    for f in m["panels"].values():
        os.makedirs(f"{out}/img", exist_ok=True)
        shutil.copy(f"{exdir}/{f}", f"{out}/img/{f}")

mono1 = rb["no_output"]
BM = summary["by_modality"]
notext_mods = [m for m, v in BM.items() if v["composition"]["text_boxes"] == 0]
text_mods = sorted((m for m in BM if m not in notext_mods), key=lambda m: -BM[m]["composition"]["text_boxes"])
notext_imgs = sum(BM[m]["composition"]["images"] for m in notext_mods)
all_boxes = sum(v["composition"]["text_boxes"] for v in BM.values())
us_share = 100.0 * BM["US"]["composition"]["text_boxes"] / all_boxes
def lc(s):
    s = s.split(" (")[0]
    return s if s[1:2].isupper() else s[0].lower() + s[1:]


mod_list = ", ".join(f"{lc(BM[m]['name'])} ({BM[m]['composition']['text_boxes']:,})" for m in text_mods)
ctmr_imgs = sum(BM[m]["composition"]["images"] for m in ("CT", "MR"))
ctmr_notext = ctmr_imgs - sum(BM[m]["composition"]["images_with_text"] for m in ("CT", "MR"))
def and_join(xs):
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


noname_list = [lc(BM[m]["name"]) for m in sorted(notext_mods, key=lambda m: -BM[m]["composition"]["images"])]
noname = and_join(noname_list)
noname_cap = noname[0].upper() + noname[1:]
factors = [
    {"title": "Intensity conversion that preserves text contrast",
     "text": "The previous method scaled 16-bit pixel data to 8 bit over the full range of the data type, so CT, MR "
             "and radiographic images reached the character recognition as almost uniform or almost black images. "
             "MONOCHROME1, YBR_FULL and planar RGB images were not converted at all. The new method scales each frame "
             "linearly from its minimum to its maximum value, inverts MONOCHROME1 images, and decodes YBR and "
             "palette-colour images, both planar configurations and compressed transfer syntaxes.",
     "evidence": f"The previous method produced no output for {rb['no_output_total']} test images in formats it "
                 f"cannot process ({', '.join(f'{v} {k}' for k, v in mono1.items())}). On the CT and MR captures it "
                 f"removed {p(cm['old']['removed_pct'])}&nbsp;% of the text regions; the new method removed "
                 f"{p(cm['new']['removed_pct'])}&nbsp;%."},
    {"title": "Processing of every frame of multi-frame images",
     "text": "The previous method analysed only the first frame. Ultrasound cine loops and other multi-frame images "
             "carry text on every frame, and some text appears only in later frames. The new method detects and "
             "masks text in each frame separately.",
     "evidence": f"{rb['boxes_later_frames']:,} of the labelled text regions lie on frame 2 or later; the previous "
                 f"method could remove none of them."},
    {"title": "Text detection instead of optical character recognition",
     "text": "The previous method used Tesseract optical character recognition (OCR), which is designed to read words "
             "on document pages. Recognised words were then discarded if their confidence was below 20 "
             "(<code>-c 20</code>), if they consisted of a single character, or if they appeared on a list of words "
             "regarded as safe, such as \"Name\", \"Date\", \"L\" or \"R\". The new method uses a text detector, "
             "PP-OCRv6-small from the PaddleOCR project (Differentiable Binarization architecture, run with ONNX "
             "Runtime), fine-tuned on medical images for this work. A detector only localises text without reading "
             "it, and every detected region is masked.",
     "evidence": f"Labelled text regions overlapped by at least one mask: {p(T['old']['found_pct'])}&nbsp;% with OCR, "
                 f"{p(T['new']['found_pct'])}&nbsp;% with the detector."},
    {"title": "Fine-tuning on burned-in text in medical images",
     "text": "As published by PaddleOCR, PP-OCRv6-small is a general-purpose detector for printed, handwritten, rotated "
             "and stylised text in documents and natural scenes; it was not trained on medical images. For this work "
             "it was fine-tuned on (a) synthetic text with exact bounding boxes (about 60 fonts; rotated, mirrored "
             "and multi-line text on CT and MR images, analysis screens and report pages) and (b) real text reviewed "
             "by hand: ultrasound overlays from five vendors, lead markers and technologist initials on radiographs, "
             "and endoscopy and dental images. The same labelling rules were applied to all data. "
             f"The {and_join([PHRASE[i] for i in free_sets])} test sets share no image or series with the "
             f"training data; the {and_join([PHRASE[i] for i in ov_sets])} test sets partly do (see Training data "
             "and Limitations).",
     "evidence": f"With identical software and settings and only the model weights exchanged, pooled over "
                 f"{len(bsets)} test sets: the pre-trained model removes {p(TB['base']['removed_pct'])}&nbsp;% of "
                 f"the text regions and produces false-positive masks on {p(TB['base']['false_mask_pct'])}&nbsp;% of "
                 f"the images; the fine-tuned model {p(TB['new']['removed_pct'])}&nbsp;% and "
                 f"{p(TB['new']['false_mask_pct'])}&nbsp;%. See \"Effect of fine-tuning\" below."},
    {"title": "Fewer false-positive masks through training rather than thresholds",
     "text": "A higher confidence threshold would also suppress real text. Instead, the training data contain hard "
             "negatives, i.e. image content that resembles text but is not text: anatomy, colour volume renderings, "
             "viewer graphics such as arrows, rulers and colour bars, ultrasound icons and colour Doppler. The "
             "detector learns not to mark these structures.",
     "evidence": f"Text-free MIDI-B images with false-positive masks: {p(mb['old']['notext_false_mask_pct'])}&nbsp;% → "
                 f"{p(mb['new']['notext_false_mask_pct'])}&nbsp;%. Image area masked outside text: "
                 f"{p(T['old']['area_outside_pct'], 2)}&nbsp;% → {p(T['new']['area_outside_pct'], 2)}&nbsp;%."},
    {"title": "Masks that fully cover the text",
     "text": "Each detected box is enlarged by max(2&nbsp;px, 20&nbsp;% of its height) so that the edges of the "
             "letters are covered, and is filled with the value displayed as black: the frame minimum, or the frame "
             "maximum for MONOCHROME1 images. The previous method filled masks with the stored value 0, which is "
             "displayed as grey on CT images with signed pixel values (0 HU, water) and as white on MONOCHROME1 "
             "images.",
     "evidence": f"Images with all text regions removed: {p(T['old']['clean_pct'])}&nbsp;% → "
                 f"{p(T['new']['clean_pct'])}&nbsp;%."},
    {"title": "Reliable batch processing with an unchanged interface",
     "text": "The new method runs one detector instance per thread, does not leak memory, and skips and reports "
             "unreadable files. The command-line options (<code>-c</code>, <code>-m</code>), the output directory "
             "layout and the file permissions are unchanged, so the new version replaces the previous one without "
             "changes to existing workflows.",
     "evidence": f"In batch runs the previous method failed to read {rb['read_failures']} valid images (each of which "
                 f"could be read individually), {rb['crashed_batches']} of {rb['batches']} batches terminated at "
                 f"start-up, and one run over {rb['leak_run_files']:,} files stopped after "
                 f"{rb['leak_run_written']:,} output files. The new method processed all {mb['new']['images']:,} "
                 f"MIDI-B images in a single run."},
]

notes = [
    "<b>Previous method:</b> RewritePixel, upstream repository <code>mmiv-center/RewritePixel</code>, master branch "
    "(commit d791078), the version in routine use until December 2026. It was rebuilt in its original software "
    "environment (Ubuntu 18.04, Tesseract 4.0.0-beta, GDCM 3.0.4, languages English and Norwegian); only changes "
    "required for compilation were made (g++-8 instead of gcc-9 from a third-party repository; GDCM linked to the "
    "system zlib). It was run with the settings used in routine operation: <code>-c 20</code>, 4 threads, plus "
    "<code>-m</code> to record its detections.",
    "<b>New method:</b> RewritePixel 2, Docker image <code>rewritepixel:latest</code> (version v13), with the same "
    "executable and detector model (v13_v6s, SHA-256 3423da5e…) as the release archives in <code>dist/</code>, run "
    "with <code>-c 20</code>.",
    f"<b>Masks of the previous method</b> were reconstructed from its <code>-m</code> output, applying its own filters "
    f"(confidence &lt; 20, single characters, list of safe words) and masking rules (first frame only; RGB, "
    f"MONOCHROME2 and YBR_FULL_422 images only). The reconstruction was compared with the pixel data the method "
    f"wrote: {rb['verified_match']:,} of {rb['verified_total']:,} readable output files were identical. The other "
    f"{rb['verified_total'] - rb['verified_match']} are planar RGB images, in which the previous method writes its "
    f"masks onto the wrong pixels; they are scored as not masked.",
    "<b>Outcome measures:</b> a labelled text region counts as <i>removed</i> when at least 95&nbsp;% of its area is "
    "masked, and as <i>detected</i> when any mask overlaps it. An image counts as having <i>all text removed</i> when "
    "every labelled text region in it is removed. A <i>false-positive mask</i> is a mask that overlaps neither a "
    "labelled text region nor an ignore region (rows of white redaction squares, regions too blurred to classify). "
    "<i>Area masked outside text</i> is the fraction of image pixels masked outside labelled regions, averaged over "
    "images.",
    "<b>MIDI-B</b> was scored with refined reference labels: two-line name and birth-date blocks were split into one "
    "box per line, giving 45 text regions in 35 images.",
    f"<b>Formats the previous method cannot process</b> ({', '.join(mono1)}; {rb['no_output_total']} images) produce "
    "no output file. They are counted as not de-identified: the text is not removed and the image is lost.",
    f"<b>Batch failures of the previous method</b> were corrected before scoring, so that its results reflect its "
    f"detection performance: {rb['read_failures']} valid images it failed to read in a batch were processed again "
    f"one per process, and the {rb['crashed_batches']} batches that terminated at start-up were repeated. Batches "
    f"contained at most 300 files; an earlier run over {rb['leak_run_files']:,} files had stopped after "
    f"{rb['leak_run_written']:,} output files. In routine operation these failures leave images unprocessed.",
    "<b>Held-out test sets</b> (series, or for Kaggle images, held out from the training split of their dataset; "
    "overlaps with other training sets are listed under Limitations): only the labelled frames of each file are scored (all "
    "frames of short cine loops, sampled frames of long ones). Candidate text regions were taken from the detections "
    "of earlier detector versions, including the pre-trained PP-OCRv6-small, and each was reviewed by hand.",
    f"<b>CT and MR captures</b> ({cm['new']['images']} images, 116 series, 29 collections of the NCI Imaging Data "
    "Commons, IDC): series were selected from contact sheets of all 1,277 CT and MR secondary-capture and colour "
    "series in IDC so as to cover the types of burned-in text found there, together with text-free reformats, fusions "
    "and colour maps; up to eight images per series, spread over the series; 30 images that also occur in MIDI-B were "
    "excluded. Labelling: every box of five detectors (previous method, fine-tuned and pre-trained PP-OCRv6-small, "
    "PP-OCRv6-medium, PP-OCRv4) was reviewed with the same labelling rules, and one complete image per series was "
    "then searched for text that no detector had found. Orientation letters, measurement labels and slice numbers "
    "count as text. Because every detector's boxes were reviewed, false-positive masks are counted completely for "
    "each method.",
    "<b>Pre-trained detector:</b> <code>PP-OCRv6_small_det</code> as released by PaddleOCR (Apache-2.0 licence), "
    "exported to ONNX and run with <code>--detector-model</code> in the new software with the same settings (box "
    "threshold 0.2, every frame, same padding and fill), on all seven test sets. The detector implementation follows "
    "PaddleOCR's own pre- and post-processing (ImageNet normalisation in BGR channel order, image sizes rounded to "
    "multiples of 32, probability threshold 0.3, DB unclip). Two control experiments: box threshold 0.6 "
    f"(PaddleOCR's default) on all held-out sets and on a random sample of {B6['midib_sample']:,} MIDI-B images; and "
    "the same sample without padding of the detector input, where the pre-trained model still masks "
    f"{p(B6['midib_sample_pad_none']['area_outside_pct'], 0)}&nbsp;% of the image area outside text.",
    f"<b>Distribution of text:</b> all {all_boxes:,} labelled text regions are on {mod_list}; "
    f"{us_share:.0f}&nbsp;% of them are on ultrasound images. The {notext_imgs:,} {noname} images and "
    f"{ctmr_notext:,} of the {ctmr_imgs:,} CT and MR images contain no burned-in text and therefore measure only "
    f"false-positive masks.",
]

def overlap_text():
    parts = []
    for i in ov_sets:
        o = OV[i]
        t = []
        if o["same_image"]:
            t.append(f"{o['same_image']} of the {o['images']} images also occur in the training data, "
                     f"{o['same_image_text_target']} of them with their own text labelled there")
        if o["same_series_other_image"]:
            t.append(f"{o['same_series_other_image']} {'more ' if o['same_image'] else ''}images belong to a series "
                     f"whose other images are in the training data")
        parts.append(f"{sets[i]['name']}: " + "; ".join(t) + ".")
    return " ".join(parts)


nt_txt = []
for i in ov_sets:
    s_ = sets[i]
    if s_.get("notrain"):
        a_, b_ = s_["notrain"]["new"], s_["new"]
        if a_["images"] < 30:
            nt_txt.append(f"The {a_['images']} {PHRASE[i]} test images that were not in training are too few for a "
                          f"separate estimate (the new method removed {a_['removed']} of their {a_['text_boxes']} text "
                          f"regions).")
        else:
            nt_txt.append(f"On the {a_['images']} {PHRASE[i]} test images that were not in training, the new method "
                          f"removed {p(a_['removed_pct'])}&nbsp;% of {a_['text_boxes']:,} text regions and masked image "
                          f"content on {a_['images_false_mask']} images (all {b_['images']} images: "
                          f"{p(b_['removed_pct'])}&nbsp;% and {b_['images_false_mask']}).")
limitations = [
    "<b>Test images that also occur in the training data.</b> The X-ray marker images and the IDC radiographs were "
    "each split into training and test series on their own, and generated training images use the same pool of "
    "radiographs as backgrounds; held-out markers are ignore regions in those generated images, but a test image of "
    "one dataset can be a labelled training image of the other. " + overlap_text() + " "
    + (" ".join(nt_txt) + " " if nt_txt else "")
    + (f"Results on the {and_join([sets[i]['name'] for i in ov_sets if OV[i]['same_image'] > OV[i]['images'] / 2])} "
       "set rest mostly on images that were seen in training." if any(OV[i]["same_image"] > OV[i]["images"] / 2 for i in ov_sets) else ""),
    "<b>Reference labels of the held-out sets</b> were derived from detector output and reviewed by hand. Text that "
    "no detector found may be missing, and detectors whose output was used for labelling, including the pre-trained "
    "PP-OCRv6-small, are favoured on the detection rate. The MIDI-B reference labels were created independently.",
    "<b>MIDI-B labels only patient data.</b> Lead markers and other text without patient information on its "
    "radiographs count as false-positive masks, so part of the new method's false-positive masks on CR, DX and MG "
    "images cover real text that it removes intentionally.",
    "<b>CT and MR captures:</b> text that no detector found was searched for on one image per series only.",
    f"<b>Text missed by the new method on CT and MR:</b> {p(100 - cm['new']['found_pct'])}&nbsp;% of the text "
    "regions are not overlapped by any mask. Most are single letters: S/I/L/F/H orientation letters on 3D "
    "renderings, grey letters of the orientation cube on breast-MR maximum-intensity projections, and small slice "
    "numbers on localizer images.",
    "The previous method and the pre-trained detector were each run once (after correction of the batch failures "
    "described above). For the new method, training-run variability was estimated by cross-validation (section "
    "Run-to-run variability); all other results are those of the single production model. The cross-validation "
    "held-out folds have few patients for ultrasound set 2 and the liver cine loops, so their standard deviations "
    "mix training variability with differences between patients.",
]

hb = f"{cm['base']['images_half_black']} of {cm['base']['images']}"
ft_sub = (
    "PP-OCRv6-small is the general-purpose text detector of the PaddleOCR project (Apache-2.0 licence), trained for "
    "printed, handwritten, rotated and stylised text in documents and natural scenes. The new method uses it after "
    "fine-tuning on burned-in text in medical images. To isolate the effect of fine-tuning, both models were run in "
    "the new software with identical settings; only the model weights differed. "
    f"Without fine-tuning, the detector overlapped a similar share of the labelled text regions "
    f"({p(TB['base']['found_pct'])}&nbsp;% vs {p(TB['new']['found_pct'])}&nbsp;%) but removed fewer of them "
    f"({p(TB['base']['removed_pct'])}&nbsp;% vs {p(TB['new']['removed_pct'])}&nbsp;%), and it masked anatomy, colour "
    f"maps and icons; on CT, MR and PET slices it frequently returned a single box covering the whole frame. "
    f"<b>On MIDI-B, {mb['base']['images_half_black']:,} of {mb['base']['images']:,} images were more than half "
    f"masked</b> (fine-tuned: {mb['new']['images_half_black']}). On the CT and MR captures the pre-trained model "
    f"removed more text than the fine-tuned model ({p(cm['base']['removed_pct'])}&nbsp;% vs "
    f"{p(cm['new']['removed_pct'])}&nbsp;%), but {hb} images were more than half masked. "
    f"A stricter threshold does not resolve this: with PaddleOCR's default box threshold of 0.6 the pre-trained model "
    f"removed only {p(rm6)}&nbsp;% of the text regions of the held-out sets and still masked "
    f"{p(B6['sets']['midib']['base']['area_outside_pct'], 0)}&nbsp;% of the image area outside text in a sample of "
    f"{B6['midib_sample']:,} MIDI-B images ({p(B6['sets']['ctmr']['base']['area_outside_pct'], 0)}&nbsp;% on the CT "
    f"and MR captures). Because the held-out labels were partly derived from this model's detections, its detection "
    f"rate is probably overestimated.")

# run-to-run variability: 5-fold cross-validation of the training recipe (training/data/cv5, cv_summary.py)
SDIR = os.path.dirname(os.path.abspath(sys.argv[1]))
CVS = json.load(open(f"{SDIR}/cv5_summary.json"))
CVC = json.load(open(f"{SDIR}/cv5_folds.json"))["counts"]
nfold = len(CVC)
CVNAME = {"ctmr": "CT and MR captures", "midib_s": "MIDI-B, random sample", "markers": "X-ray lead markers and initials",
          "us": "Ultrasound, set 1", "us2": "Ultrasound, set 2", "kaggle": "Endoscopy and US (Kaggle)",
          "dental": "Dental panoramic radiographs", "xr": "Radiographs (IDC)", "liver": "Liver ultrasound cine loops"}
prod = {"ctmr": cm["new"], "midib_s": B6["sets"]["midib"]["new"]}   # production model on the same images
cv_rows = []
for sid in ["ctmr", "midib_s", "markers", "us", "us2", "kaggle", "dental", "xr", "liver"]:
    v = CVS[sid]
    fixed = sid in prod
    files = [CVC[str(k)].get(f"test_{sid}_files") for k in range(nfold)]
    row = {"id": sid, "name": CVNAME[sid], "fixed": fixed,
           "folds": [{"removed": 100 * f["removed_share"] if f["boxes"] else None, "found": 100 * f["found_share"] if f["boxes"] else None,
                      "fp": 100 * f["fp_share"], "boxes": f["boxes"], "images": f["images"], "fp_images": f["fp_images"],
                      "files": files[i]} for i, f in enumerate(v["folds"])],
           **{k: {kk: (100 * v[k][kk] if kk != "n" and v[k][kk] is not None else v[k][kk]) for kk in v[k]} for k in ("removed", "found", "fp")},
           "pooled": v["pooled"]}
    if fixed:
        row["sub"] = f"same {v['folds'][0]['images']:,} images in every fold · {v['folds'][0]['boxes']:,} text regions"
        row["prod"] = {"removed": prod[sid]["removed_pct"], "found": prod[sid]["found_pct"], "fp": prod[sid]["false_mask_pct"]}
    else:
        row["sub"] = (f"{min(files)}–{max(files)} files per fold · {v['pooled']['boxes']:,} text regions")
    cv_rows.append(row)
CR = {r["id"]: r for r in cv_rows}
c_ = CR["ctmr"]
held = [r for r in cv_rows if not r["fixed"]]
cv_sub = (
    f"The production model is the result of one training run. To estimate how much the results depend on that run, "
    f"the training recipe of the production model (same data sets, weights and settings) was repeated {nfold} times in "
    f"a {nfold}-fold cross-validation. All labelled real images of the training and held-out parts of the "
    f"{len(held)} real training sets were pooled and split into {nfold} folds by patient. Each fold trained a new model "
    f"on the other {nfold - 1} folds and was tested on its own fold, so that every labelled image was tested exactly once. "
    f"All {nfold} models were also run in the production container on two fixed test sets, the CT and MR captures and "
    f"a random sample of {CR['midib_s']['folds'][0]['images']:,} MIDI-B images. "
    f"<b>On the fixed sets, where only the training run differs, the spread was small:</b> on the CT and MR captures "
    f"the models removed {p(c_['removed']['mean'])}&nbsp;±&nbsp;{p(c_['removed']['sd'])}&nbsp;% of the text regions "
    f"(mean&nbsp;±&nbsp;SD; range {p(c_['removed']['min'])}–{p(c_['removed']['max'])}&nbsp;%) and masked image content "
    f"on {p(c_['fp']['mean'])}&nbsp;±&nbsp;{p(c_['fp']['sd'])}&nbsp;% of the images "
    f"(range {p(c_['fp']['min'])}–{p(c_['fp']['max'])}&nbsp;%). The production model did "
    f"{'slightly better than all ' + str(nfold) + ' fold models' if c_['prod']['removed'] > c_['removed']['max'] and c_['prod']['fp'] < c_['fp']['min'] else 'about as well as the fold models'} "
    f"there ({p(c_['prod']['removed'])}&nbsp;% and {p(c_['prod']['fp'])}&nbsp;%): it removed "
    f"{p(c_['prod']['removed'] - c_['removed']['mean'])} percentage points more text than the mean fold model. Part of "
    f"this difference may come from the training data, since each fold model was trained on a different selection "
    f"of images. On the MIDI-B sample the production model's rate of false-positive masks "
    f"({p(CR['midib_s']['prod']['fp'])}&nbsp;%) lies within the range of the fold models "
    f"({p(CR['midib_s']['fp']['min'])}–{p(CR['midib_s']['fp']['max'])}&nbsp;%). "
    f"On the held-out folds the spread also reflects which patients a fold received. It is large for false-positive "
    f"masks on the ultrasound sets and the liver cine loops, which have few patients or loops per fold.")
cv_note = (
    f"<b>Cross-validation</b> (section Run-to-run variability): {nfold} folds by patient (an IDC patient, looked up by "
    "SeriesInstanceUID; a group of near-duplicate Kaggle images), assigned per set so that the folds hold similar numbers "
    "of text regions; a patient is in one fold for all sets. Generated training images and negatives whose background "
    "image belongs to the test fold were left out of that fold's training. Each fold used the recipe of the production "
    "model with its own random seed. The held-out folds were scored on their labelled frames with the training "
    "evaluation (same model, same pre- and post-processing as the container: mean padding, box threshold 0.2; removed "
    "at 95&nbsp;% coverage; a false-positive frame has a mask outside labelled text and ignore regions); the fixed sets "
    "with the exported model in the production container and the scoring used for the test sets. The held-out folds "
    "include images of the test sets above as well as training images, so these numbers are not directly comparable "
    "with the test-set results; the CT and MR captures and the MIDI-B sample are the same images.")

data = dict(summary)
data["cv"] = {"sub": cv_sub, "rows": cv_rows, "nfold": nfold}
src = json.load(open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), "sources.json")))
SETNAME = {s["id"]: s["name"] for s in summary["sets"]}
for st in data["sets"]:
    cs = sorted((c for c in src["collections"] if st["id"] in c["sets"]),
                key=lambda c: -c["sets"][st["id"]]["images"])
    if not cs:
        continue
    lic = " / ".join(sorted({c["licence"] for c in cs}))
    names = [c["name"] for c in cs]
    txt = ", ".join(names) if len(names) <= 6 else f"{len(names)} collections, e.g. {', '.join(names[:5])}"
    unk = src["unknown"].get(st["id"], 0)
    st["source"] = f"IDC: {txt} ({lic})" + (f"; {unk} image of undocumented origin" if unk else "")
lidc = next(c for c in src["collections"] if c["id"] == "lidc_idri")
for st in data["sets"]:   # overlap with the training data, after "Held-out series."
    o = OV.get(st["id"], {})
    if o.get("same_image"):
        st["description"] += (f" {o['same_image']} of the {o['images']} images also occur in the training data "
                              f"({o['same_image_text_target']} with their text labelled there; see Limitations).")
    elif o.get("same_series_other_image"):
        st["description"] += (f" {o['same_series_other_image']} images belong to a series whose other images are in "
                              f"the training data (one series split by file; see Limitations).")

# training data section
KAG = {k["kaggle"]: k for k in src["kaggle"]}
TMOD = {"OT": "Secondary capture / other (OT)", "NM": "Nuclear medicine (NM)", "CTPT": "CTPT (as in the header)",
        "RF": "Fluoroscopy (RF)", "OP": "Ophthalmic photography (OP)"}
tr = {k: TD[k] for k in ("run", "base_model", "epochs", "iters_per_epoch", "batch", "samples_drawn", "crop",
                         "negative_share", "val_share", "frames", "frames_text_sets", "frames_negatives", "files",
                         "text_boxes", "text_boxes_synthetic", "text_boxes_real", "backgrounds")}
KORDER = {"synthetic": 0, "real": 1, "negative": 2}
tr["sets"] = sorted((dict(x) for x in TD["sets"]), key=lambda x: KORDER[x["kind"]])
for x in tr["sets"]:
    x["modality_keys"] = [{"PT": "PET", "ES": "Endoscopy", "PX": "Dental panoramic"}.get(m, m) for m in x["modalities"]]
tr["by_modality"] = [{"key": m, "name": BM[m]["name"] if m in BM else TMOD.get(m, m), **v}
                     for m, v in TD["by_modality"].items()]
S_ = TD["sources"]
VIA = {"idc": "IDC", "t7": "local collection", "hackathon": "SIIM hackathon"}
tr["sources"] = {
    "collections": [{**c, "via": VIA.get(next(iter(c["via"])), "") if len(c["via"]) == 1 else
                     ", ".join(f"{VIA.get(k, k)} {n:,}" for k, n in sorted(c["via"].items(), key=lambda kv: -kv[1]))}
                    for c in S_["collections"]],
    "kaggle": [{"kaggle": k, "name": KAG[k]["name"] if k in KAG else k, "licence": KAG[k]["licence"] if k in KAG else "",
                "images": n} for k, n in sorted(S_["kaggle"].items(), key=lambda kv: -kv[1])],
    "other": [{"name": "Local image collection, series not found in IDC", "images": S_["local"].get("t7", 0),
               "licence": "not documented", "chip": "licence not documented"},
              {"name": "SIIM hackathon dataset, series not found in IDC", "images": S_["local"].get("hackathon", 0),
               "licence": "MIT; images taken from TCIA keep their TCIA licence", "chip": "SIIM hackathon (MIT / TCIA)"},
              {"name": "Report pages of a brain-MRI volumetry product (sample reports)", "images": S_["local"].get("pages", 0),
               "licence": "not documented", "chip": "licence not documented"}],
    "real_images": S_["real_images"], "idc_version": S_["idc_version"]}
nq_boxes = sum(x["text_boxes"] for x in TD["sets"] if x["id"] == "nq")
frames_notext = sum(x["frames_without_text"] for x in TD["sets"] if x["kind"] != "negative")
bg = TD["backgrounds"]
tr["sub"] = (
    f"The detector is {TD['base_model'].replace('_det_onnx', '').replace('_', '-')} as published by PaddleOCR, "
    f"fine-tuned for {TD['epochs']} epochs on {TD['samples_drawn']:,} crops of {TD['crop']}&nbsp;×&nbsp;{TD['crop']} "
    f"pixels, drawn at random from {TD['frames']:,} frames of {TD['files']:,} images in {len(TD['sets'])} training sets. "
    f"They contain {TD['text_boxes']:,} labelled text regions: {TD['text_boxes_synthetic']:,} drawn by a text generator "
    f"into real images, phantoms, screen captures, report pages and colour renderings, and {TD['text_boxes_real']:,} "
    f"real text regions, reviewed by hand except the {nq_boxes:,} regions of the report pages, whose labels come from "
    f"detections at full page size. Frames without text teach the detector what is not text: "
    f"{TD['frames_negatives']:,} images of the negative set ({100 * TD['negative_share']:.0f}&nbsp;% of every batch) "
    f"and {frames_notext:,} frames of the other sets. Small sets are sampled more often (sampling weight). MIDI-B is not "
    f"used for training: images of patients or series that also occur in MIDI-B were removed by pixel fingerprint. "
    f"{100 * TD['val_share']:.0f}&nbsp;% of the images (by file name) were kept for validation during training and "
    f"are not counted here.")
tr["src_sub"] = (
    f"The {S_['real_images']:,} real images behind the training data (including the backgrounds of generated "
    f"images) by source. Series were looked up in the IDC index ({S_['idc_version']}) by SeriesInstanceUID, also for "
    f"images taken from a local image collection and from the SIIM hackathon dataset (column 'Obtained from'). Synthetic backgrounds made for "
    f"this work: {bg.get('phantom', 0):,} phantom images, {bg.get('screen', 0):,} screen captures, "
    f"{bg.get('page', 0):,} report pages and {bg.get('rendering', 0):,} colour renderings.")
data["training"] = tr
src["routes"] = [
    "<b>NCI Imaging Data Commons (IDC):</b> DICOM files were downloaded from the public cloud buckets of IDC with "
    "the Python package <code>idc-index</code>, selected by SeriesInstanceUID (IDC data release v23 for ultrasound "
    f"set 1, {src['idc_version']} for the other sets). Collection, DOI and licence of every series were taken from "
    f"the IDC index ({src['idc_version']}); the collections are curated and published by The Cancer Imaging Archive "
    "(TCIA).",
    "<b>The Cancer Imaging Archive (TCIA):</b> MIDI-B is not available in IDC. The synthetic validation set was "
    "downloaded from TCIA's NBIA server with the public NBIA v1 API, using the series list of the official manifest "
    "(version 1, 2 May 2025); the reference labels (answer key) were downloaded from TCIA with IBM Aspera.",
    "<b>Kaggle:</b> random samples of public Kaggle datasets were downloaded through Kaggle's MCP server (signed "
    "per-file links) and converted to DICOM Secondary Capture. Licences are those listed on Kaggle; several datasets "
    "are re-uploads, and the terms of the original release then apply.",
    f"<b>Local copy:</b> {lidc['local_images']} LIDC-IDRI images of the X-ray markers set were taken from a local "
    "image collection; their SeriesInstanceUIDs are found in IDC. One further CR image from that collection, whose "
    "source could not be established, was excluded from the test set.",
]
src["set_names"] = SETNAME
data["examples"] = examples
data["factors"] = factors
data["notes"] = notes + [cv_note]
data["limitations"] = limitations
data["sources"] = src
data["meta"] = {"line": "New method: RewritePixel 2 (rewritepixel v13; detector v13_v6s, box threshold 0.2). Previous "
                        "method: RewritePixel upstream master (Tesseract 4.0). Measured on 5 December 2026.",
                "scope_lede": f"The text is on ultrasound images ({us_share:.0f}&nbsp;% of all text regions), "
                              f"endoscopy images, CT and MR captures, radiographs, dental panoramic radiographs and "
                              f"mammograms. The {notext_imgs:,} {noname} images and most CT and MR images contain no "
                              f"burned-in text; they measure how often each method masks image content by mistake.",
                "scope_chart": "CT and MR text comes from the set of CT and MR captures (dose reports, measurement "
                               "labels, 3D renderings, breast-MR maximum-intensity projections, localizer images). "
                               "MIDI-B images contain text only where synthetic patient data was burned in.",
                "mod_note": f"{noname_cap} {'has' if len(noname_list) == 1 else 'have'} no row in the left chart because "
                            f"none of {'its' if len(noname_list) == 1 else 'their'} test images contains burned-in text.",
                "ft_sub": ft_sub,
                "data_train_note": f"The {and_join([PHRASE[i] for i in free_sets])} test sets share no image "
                                   f"or series with the training data; part of the "
                                   f"{and_join([PHRASE[i] for i in ov_sets])} test sets does (see Limitations).",
                "data_note": f"MIDI-B contributes the {noname} images and most CT and MR images, nearly all without "
                             f"burned-in text; the set of CT and MR captures adds {cm['new']['images']} CT and MR "
                             f"images, {cm['new']['images_with_text']} of them with text."}
os.makedirs(out, exist_ok=True)
html = open(f"{W}/template.html").read().replace("__DATA__", json.dumps(data, ensure_ascii=False))
open(f"{out}/index.html", "w").write(html)
json.dump(data, open(f"{out}/data.json", "w"), indent=1, ensure_ascii=False)
print("wrote", f"{out}/index.html")
