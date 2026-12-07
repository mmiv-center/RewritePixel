# RewritePixel version 2

The folder RewritePixel/ contains a docker version of RewritePixel, a docker container that is used to rewrite regions in images (DICOM format) that contain text. The regions are detected and the corresponding square regions are rewritten with the background color. This usually results in none, one, or many black frames on medical images.

The current version in RewritePixel/ uses an OCR engine (tesseract). On many images it will detect erroneous regions as text (many black frames). On many images it will not detect text that is there.

The render_char_to_28x28/ folder contains source code for a program that can put text into medical images at various locations, with different fonts and different sizes. It can also change the background, font brightness. This program requires a folder with DICOM images.

Create a test dataset by using public resources of DICOM images with burned in image information (text), add generated test images by writing text into varying locations (known regions for text).

Plan on how to improve RewritePixel to become better at detecting text. Measure the current performance of RewritePixel with different types of images (MR with black background, PET with white background, etc.). Test if updating the tesseract software inside the container would improve performance. Suggest additional changes that would improve the detection rate of text on images.


---

# Plan

The plan follows the four requests above: (1) build a test dataset, (2) measure current performance per image type, (3) test whether a tesseract update helps, and (4) suggest further changes. Step 0 is a prerequisite: without it, none of the other steps can be measured.

**Current use and requirements for the new version:**
- **Current use: DERIVED images only.** The existing RewritePixel container has only been used on images with ImageType DERIVED: renderings, reformats, MIPs, screen and secondary captures. Experience with it (missed text, many black frames) therefore comes from this image type. DERIVED images are the first priority in the test dataset and in every results table. ORIGINAL acquisitions (MR, CT, PET, X-ray) are a second category, needed if the new version is also used on them.
- **Overlays (group 60xx) are handled by an option.** `--overlay remove` deletes every overlay (default, safest). `--overlay detect` runs the text detection on every overlay frame and clears the overlay bits inside detected text. `--overlay keep` leaves overlays unchanged. *(Implemented 2026-11-26, see below.)*
- **All frames of multi-frame images must be covered.** Every frame is converted, checked for text and masked independently. Text that only appears on some frames (e.g. a frame counter, or a capture with a different overlay) must not be missed. The report lists boxes per frame.

## Goals and rules (agreed 2026-12-02)

**Goal.** Detect and remove the burned-in text on every image: all modalities, ORIGINAL and DERIVED, and every frame. A detected text box is filled with the displayed black:
- MONOCHROME2: the frame minimum.
- MONOCHROME1: the frame maximum.
- RGB: 0.
- YBR_FULL: Y = 0 with Cb = Cr at mid-range.

The detector box is padded by max(2 px, 20 % of the box height). This padding stays as it is: it is the safety margin for recall.

**Recall first.**
- A missed text region (false negative) is worse than an extra black box (false positive), because missed text can leak patient information.
- Detector confidence is ignored for masking.
- False positives are reduced only by means that are measured to lose no text: training data, colour, location, shape. A confidence threshold is not one of them.
- Keeping orientation markers is a later, opt-in step (step 6). Until then every detected text is masked.

**Detector input.**
- The detector sees the container's 8-bit conversion: linear minimum to maximum per frame, MONOCHROME1 inverted, gray copied to RGB, no window or VOI.
- The training PNGs are the same image. 16-bit, float or multi-window input is not used: text that matters is visible after mapping the intensity range to 8 bits.

**Labelling rules for training and test data.** These apply to every dataset (generated, ultrasound, Kaggle, idc6 X-ray and liver), and every review checks its auto-accepted groups against them.
- Labels are tight boxes around the text, about 1 px margin, so the model learns where text ends.
- **Text (T):**
  - Overlay text, labels, numbers and units.
  - Lead markers on X-rays: L, R, LADC, ROC, "R 23 O", circled (L) and (R), including a large L turned by 45°.
  - Depth digits with their tick.
- **Icon and text in one box is text:**
  - a caliper with its index digit;
  - a focus hourglass with a depth number;
  - the Philips "x2" caliper label;
  - an arrow next to (L).
- **Logos that are mostly letters are text:** OMOM HD, LOGIQ, the GE monogram, the Philips "P" badge, a yellow "q" badge.
- **Pictogram symbols are text, one tight box each (G):** small character-like symbols inside body-marker pictograms, such as the nipple hook "c" and the probe bar.
- **Ignored (A), neither text nor background:**
  - rows of white redaction squares;
  - pixelated (already redacted) blocks;
  - regions too blurred to decide.
- **Not text (N):**
  - pure icons: an hourglass alone, plain crosses, cursors, arrows, toolbar icons, colour Doppler;
  - on X-rays: implants, ECG clips and snaps, coils, wires, connectors and other devices, even when blurred or text-like.
- **A letter next to an implant:** only the letters get a box; the implant is excluded. In the idc6 review these boxes are drawn by hand (`training/data/v7/idc6/review_b/manual.json`).
- **Held-out data.** About 25 % of the series per manufacturer or dataset are held out for testing. A layout that exists in only one series is split by file (`make_us_labels.py --split-series`), so it also appears in training.

## Findings from the current code (`RewritePixel/rewritepixel.cxx`)

Many of the missed text regions and spurious black frames probably come from how the image is prepared before tesseract sees it, not from tesseract itself:

- **Missed text: image conversion before OCR**
  - INT16 is mapped with `(32768+v)/255`: CT values from -1024 to 3000 become gray levels of roughly 124–140, which is nearly flat. UINT16 is mapped with `v/255`: an MR with max around 1000 becomes gray levels 0–4, which is black. The windowed value `v` is computed but never used.
  - MONOCHROME1 (white background, e.g. PET/CR), PALETTE COLOR and YBR images are not converted at all. *(Confirmed by the step 0.4 tests.)*
  - RGB with PlanarConfiguration 1 is read as if interleaved, so tesseract sees a scrambled image and finds nothing. Masking would also hit the wrong pixels. *(Found by the step 0.4 tests.)*
- **Missed text: tesseract usage**
  - Tesseract runs with its default page layout mode, which expects a document page. Images are not upscaled, so 6–12 px text is too small, and only one polarity is tried.
- **Spurious black frames**
  - The OCR confidence is ignored on purpose, to keep false negatives low. The cost is that every word tesseract guesses on anatomy is masked. Any change that reduces false positives must not lower recall (see step 2).
  - Boxes are filled with 0, not the background value. On CT, 0 is water gray; on MONOCHROME1, 0 is white.
  - The `safeList` ("Patient", "Name", "Study", "Protocol") keeps single recognized words. It checks no context. Step 4.7 removes it, so all detected text is masked. Step 6 later adds a configurable, context-checked allow-list (empty by default), e.g. for orientation markers such as "L" and "R" on X-rays.
- **Robustness**
  - Processing continues after `reader.Read()` fails.
  - Multi-frame images: only frame 1 is checked. Text on frames 2..n is never detected or masked. The new version must cover all frames (see requirements above).
  - Compressed inputs are written back with uncompressed pixels but the original transfer syntax (to verify).
  - Boxes are not clipped to the image or padded.
  - A new tesseract instance (plus `pixs` and the iterator) is created per file and never freed, which leaks memory.
  - The UINT16 branch prints every non-zero byte.
- **Build (original Ubuntu 18.04 Dockerfile, still in git history)**
  - Ubuntu 18.04 no longer has `libpng12-dev` and `libtiff4-dev`.
  - The second `apt-get install` has no `-y`, so the build stops.
  - The Dockerfile clones from GitHub instead of copying the local source.
  - The CMake file hardcodes `GDCM-2.8.9` and Homebrew `Cellar` paths.
  - Ubuntu 18.04 ships tesseract 4.0.0-beta.
  - **Done:** the `Dockerfile` now builds on Debian 13 (trixie). It is multi-stage, builds the local source, uses the Debian packages (tesseract 5.5.0, leptonica 1.84.1, GDCM 3.0.24). It ran as a non-root user until 2026-12-03; now it runs as root with umask 0000, as upstream did (see "Compatibility with upstream master"). `CMakeLists.txt` uses `find_package(GDCM)` and pkg-config, so the same file works on Debian and with Homebrew.

## Example failure: CBCT volume rendering with too many boxes

Header: SamplesPerPixel 3, PhotometricInterpretation YBR_RCT, PlanarConfiguration 0, 1536×1280, BitsAllocated 8, BitsStored 8, HighBit 7, PixelRepresentation 0, ImageType DERIVED.

Assumed at first: GDCM decodes the JPEG 2000 / YBR_RCT data to RGB, so the 8-bit RGB branch runs, and the extra boxes are false positives of the detection itself.

**Open question (step 0.4 test results):** with a synthetic YBR_RCT JPEG 2000 image, both GDCM 3.0.4 (legacy) and 3.0.24 (Debian 13) report the PhotometricInterpretation as YBR_RCT, also after decoding. The code then takes no conversion branch, tesseract gets a black image and finds no boxes. So the current code cannot produce the many boxes seen on the CBCT image through this path. Next step: run the CBCT image with `--detect-only --report --debug-dir` and check the `conversion` and `photometric_interpretation_gdcm` fields and the debug PNG.

What this case shows:

- **Volume renderings are a worst case for OCR.**
  - Teeth, bone edges and surface shading in a large 1536×1280 image form many small, high-contrast, character-sized shapes.
  - Tesseract's default page layout mode looks for text blocks everywhere.
  - Every guess becomes a black frame, because the confidence is deliberately ignored to keep recall high.
  - So the false positives have to be removed with cues other than confidence (step 4.9), without losing any real text.
- **Renderings still need checking.** Secondary captures and 3D screenshots often do contain real burned-in text: patient name and ID, date, orientation labels, scale bars, toolbar text. Skipping DERIVED color images is not a safe answer.
- **The output file is probably invalid.** Masking writes into the decoded RGB buffer, but the file keeps PhotometricInterpretation YBR_RCT and the JPEG 2000 transfer syntax. The output must be written as RGB with explicit little endian (or recompressed), with the header updated.

## Step 0: Make RewritePixel measurable (prerequisite)

**Status (2026-11-26): done.** Detection behavior is unchanged; only reporting, error handling and memory cleanup were added.
- **0.1:** `Dockerfile.legacy` (Ubuntu 18.04, tesseract 4.0.0-beta.1, leptonica 1.75.3, GDCM 3.0.4). It needed one more fix than expected: GDCM 3.0.4's bundled zlib 1.2.3 exports the standard zlib symbols and replaced the system zlib 1.2.11 for libpng. Tesseract then failed with "libpng error: bad parameters to zlib" and crashed. GDCM is now built with `GDCM_USE_SYSTEM_ZLIB=ON`.
- **0.2, 0.3, 0.5:** new options `--detect-only`, `--report` and `--debug-dir`. Unreadable files are skipped with status `read_error` or `decode_error`.
- **0.4:** `tests/run_tests.sh`. It generates 16 test files and compares the conversion with `tests/expected/conversion.json`. Both images pass on arm64 (tests run on arm64 only during development).
- **Overlay option (added after step 0):** `--overlay remove|detect|keep` covers separate overlays (60xx,3000), all overlay frames, and overlays embedded in unused pixel bits.
  - **GDCM limitations worked around:**
    - `gdcm::ImageWriter` writes overlays from GDCM's own copies, and those keep only the first overlay frame. A 2-frame overlay was truncated even with `keep`.
    - GDCM moves embedded overlay bits out of the decoded pixel buffer.
    - The program therefore reads and writes the overlay elements in the data set itself (embedded bits from the raw Pixel Data) and drops GDCM's copies before writing.
  - **Tests:** `tests/check_overlays.py` covers all three modes on 3 overlay test images, including text only on overlay frame 2. Both images pass.
  - **Recall-first trade-off seen in the tests:** on one overlay frame, tesseract read an ROI circle as "O" and it was cleared.
- **First observation for step 3:** tesseract 4.0-beta misreads "Study 4711" on several test images ("GU Eva", "GI Evan"). Tesseract 5.5 reads it correctly on all of them.

1. **Legacy baseline container.** Restore the old Ubuntu 18.04 Dockerfile from git history as `Dockerfile.legacy`. Apply the smallest fixes that make it build (package names, `-y`, `COPY .` instead of `git clone`) and leave the detector unchanged. Tag it `rewritepixel:legacy` so tesseract 4.0 can be measured as it was. The new Debian 13 container is tagged `rewritepixel:trixie`.
2. **Detect-only mode with JSON output.** Add `--detect-only` and `--report out.json`, writing per image: SOPInstanceUID, Modality, PhotometricInterpretation, BitsStored/PixelRepresentation, and every box with its text and confidence.
3. **Read failures.** Skip and log files that fail to read or have no pixel data (DICOMDIR, structured reports).
4. **Unit test for the pixel conversion.** Feed these images through the conversion and record which branch runs and the min/max of the 8-bit result:
   - 8-bit, 12-bit-stored, 16-bit signed and unsigned
   - MONOCHROME1 and RGB
   - YBR_RCT / YBR_ICT (JPEG 2000) and YBR_FULL / YBR_FULL_422 (JPEG)
   - PlanarConfiguration 0 and 1
5. **Write the converted image to a PNG in debug mode** (`--debug-dir`), so every box can be checked against what tesseract actually saw.

## Step 1: Create a test dataset

**Status (2026-11-26): tools done, real data pending.**
- **1a (public data): downloaded 2026-11-26 (8.8 GB, `testdata/`, see `testdata/README.md`).**
  - MIDI-B synthetic validation set: TCIA DOI 10.7937/cf2p-aw56, 280 series, 23,921 images (CT, MR, PT, US, MG, DX, CR, SR), synthetic PHI including burned-in text. Downloaded via NBIA, because the collection is not in IDC.
  - 25 ultrasound series from IDC: GE, Philips, Siemens, SonoSite, Acuson; single-frame and multi-frame (28–227 frames), RGB, YBR_FULL and MONOCHROME2.
  - Pseudo-PHI-DICOM-Data was skipped: its synthetic PHI is only in the header.
  - Ground truth for MIDI-B is in the validation answer key (downloaded by the user, `testdata/midi-b/answer-key/`, converted to `testdata/midi-b/ground_truth_midi_b.json` by `evaluation/midi_b_ground_truth.py`). Its `<pixels_hidden>` entries give text and box per instance; `<pixels_retained>` entries mark images that must stay unchanged, which gives the negative set.
  - BurnedInAnnotation is "NO" or missing in every MIDI-B image, so the header cannot select the images with text.
  - First run (rewritepixel:trixie, detect-only), see `testdata/results/`:
    - All images decode.
    - MONOCHROME1 CR and YBR_FULL ultrasound get no detection (findings 4.1, 4.9).
    - 16-bit CT/MR/PT/DX images are converted nearly black or flat, so boxes are mostly OCR noise (findings 4.2, 4.3).
    - Multi-frame ultrasound is checked only on frame 1.
    - Single-frame ultrasound text (device, settings, labels) is found, along with many boxes in the anatomy.
- **1b (generated data): pipeline done** in `RewritePixel/evaluation/` (`generate_dataset.sh`, `make_variants.py`, `config/medical_text.json`).
  - Instead of adding MONOCHROME1, RGB and multi-frame output to `render_char_to_28x28` (one large `main()`), the variants are built from the generator's image pair. The pair differs only in the text, so every variant has an exact text mask.
  - Variants: `mono2`, `mono1`, `rgb`, `rgb_planar1`, `ybr_rct_j2k`, `ybr_jpeg`, `multiframe` (text on all, first or last frame). All except `mono2` are DERIVED.
  - Until real text-free sources are downloaded, synthetic phantoms (MR, CT, 8-bit) are used to test the pipeline.
- **Fixes in `render_char_to_28x28`:**
  - The `without_text` image was written before the random contrast change, so the pair differed everywhere. It is now written from the same contrast-adjusted buffer.
  - The contrast change clamped values to 0, which lost negative CT values. It now clamps to the original minimum.
  - The container moved to Debian 13 and builds the local source.
- **Fix in RewritePixel found by the generated data:** `listFiles()` listed files in nested directories many times (6 files were processed 768 times). This also affected the original version. Covered by a new test in `tests/run_tests.sh`.
- **Dataset v2 (2026-11-27): training and test data for the text detector**, `RewritePixel/evaluation/generate_dataset_v2.sh`, in `testdata/generated_v2/` (see `testdata/README.md`).
  - **Generator extensions** (`render_char_to_28x28/text_scene.h`, replaces the 280 × 28 pixel line buffer):
    - Fonts per placement or per line. The image has about 60 fonts: mono, sans, serif, bold, condensed, and the bitmap fonts terminus and X11 misc-fixed. Text is drawn with and without anti-aliasing.
    - Corner text is aligned to the image edge.
    - Orientation markers at the edge midpoints, sometimes mirrored like lead markers, and vertical text.
    - Annotations and measurement boxes over the anatomy.
    - **Blocks of multi-line text:** paragraphs, lists, tables with rules and key/value labels, with headings, frames and backgrounds. These are the panels of analysis software and the report and web pages that are stored as screen captures.
    - The `types` section is implemented: patterns, word lists, and word sequences from a text corpus (names, IDs, dates, technique, measurements, menu items, report text).
    - A minimum contrast to the background.
  - **Generator fixes:**
    - Backgrounds are drawn into both images of a pair, so the pair again differs only in the text.
    - The contrast is chosen for every image.
    - Unsigned 16-bit data is supported.
    - Runs are reproducible: generating DICOM UIDs reseeded `rand()`.
  - **Source images:**
    - `make_phantoms.py --kinds screen page` creates text-free analysis screens (panels, 1–4 viewports, icons, scale bars, plots) and pages (rules, table grids, form fields, thumbnails, plots). Their elements are hard negatives.
    - Medical scenes use text-free MIDI-B CT/MR of at least 256 px, and phantoms. Train and test take MIDI-B images from different series; `sources.json` lists them.
    - On 128 × 128 PET, text in the usual font sizes covers most of the image, so those images were left out.
  - **Splits:**
    - test: 3,033 files, 85,875 text boxes, every format.
    - train: 2,800 files, 86,519 text boxes, one random format per image.
    - 13 fonts are only in the test split.
  - `make_variants.py` boxes are now exclusive in `xmax`/`ymax`; they were one pixel too small before.
- **Open:**
  - The source images of the screens and pages are synthetic. Real text-free screen captures would be better.

**1a. Public DICOM images with burned-in text (real data)**
- **Priority: DERIVED images,** the type the current container is used on: renderings, MIPs/reformats, secondary and screen captures, dose reports, including multi-frame objects (e.g. rotating 3D renderings or cine captures stored as one multi-frame file). Every results table reports DERIVED and ORIGINAL images separately.
- TCIA "Pseudo-PHI-DICOM-Data" and the MIDI-B de-identification challenge data: synthetic patient information, including text in the pixels. Check availability and licenses with the `tcia-query-skill`.
- Ultrasound and secondary-capture series (screenshots, dose reports), which almost always carry text.
- **Color renderings:** volume renderings, maximum intensity projections and 3D screenshots, e.g. dental/CBCT (DERIVED, 3 samples per pixel, often compressed with JPEG 2000 / YBR_RCT). They are a separate category in every results table because they produce the most false-positive boxes. Include renderings with and without text overlays. The CBCT example above is the first case.
- **X-rays (CR/DX) with orientation markers** ("L", "R", "AP", "PA", "LAT"), with and without patient information. This includes both software-burned markers and physical lead markers imaged with the patient.
- Annotate a stratified subset by hand (about 200–500 images) with boxes, e.g. in CVAT or Label Studio. Use the same box format as `render_char_to_28x28` (PASCAL VOC / YOLO).
- Use two label classes: `remove` (patient-related text) and `allowed` (text that may stay once step 6 exists, e.g. isolated orientation markers). Use line-level boxes, so an "R" next to a name is labeled as part of a `remove` line. Labeling both classes now avoids re-annotating later. Until step 6, both classes count as text that must be masked.

**1b. Generated images with known text regions (`render_char_to_28x28`)**
- Source images without text: LIDC-IDRI (CT), public MR collections, PET from TCIA. The ground truth comes from `boundingBoxes.json`.
- Generate a grid of conditions so results can be broken down by each factor:

| Factor | Levels |
|---|---|
| Modality / background | MR (black), CT (gray soft tissue), PET/CR MONOCHROME1 (white), US/RGB |
| Bit depth | 8, 12-stored, 16 signed, 16 unsigned |
| Font size | 6, 8, 11, 12, 15 px |
| Color set | neutral, b/w, w/b (already in `forwardModel.json`) |
| Placement | 4 corners and "somewhere" (over anatomy) |
| Text contrast | text at max value vs. text at about 60% of the range |

- **Required change in `render_char_to_28x28`:** it only accepts MONOCHROME2. Add MONOCHROME1 output (invert the pixels and set the header tag), or the PET white-background case cannot be tested.
- **Required change in `render_char_to_28x28`:** add RGB input and output, with colored pen colors (white, yellow, green, cyan, as used by viewer software). This allows text to be generated on color renderings, with JPEG 2000 / YBR_RCT output as an option.
- **Required change in `render_char_to_28x28`:** multi-frame output. Combine several generated images into one multi-frame DICOM, with text on all frames, on some frames, or only on the last frame. Write the bounding boxes with a frame index.
- **Negative set:** include images without any text, to measure false-positive frames.

**1c. Freeze the dataset** as `testset-v1` (manifest, checksums, random seeds), with a development split and a held-out test split. Never tune on the test split.

## Step 2: Measure current performance

**Status (2026-11-26): evaluation script done** (`RewritePixel/evaluation/evaluate.py`). It works with both ground truth formats (generated data: path keys and text masks; MIDI-B: SOPInstanceUID keys).
- **Metrics:** text boxes found (≥ 50 % covered) and removed (≥ 95 %), text pixels removed, clean images, text frames missed, false-positive images and boxes, image area masked outside text, and removal vs. confidence threshold. Grouped by any report field, `derived`, `multiframe` or `variant`.
- **Baseline, MIDI-B synthetic validation** (23,899 images, 35 burned-in texts in 18 DX, 14 CR and 3 MG images, single-frame; no ultrasound text). Same preprocessing in both images:

  | | legacy (tesseract 4.0-beta) | trixie (tesseract 5.5.0) |
  |---|---|---|
  | texts removed | 25.7 % (9/35) | 8.6 % (3/35) |
  | texts found (≥ 50 %) | 37.1 % | 8.6 % |
  | images without text with masked boxes | 51.6 % | 44.3 % |
  | image area masked outside text | 15.3 % (CT 46 %) | 12.2 % (CT 41 %) |

  - The missed texts are large and high-contrast: technologist initials next to L/R markers, and name/DOB labels. Most are in 16-bit DX/CR images, which the current conversion maps to a narrow, dark range. Two misses are MONOCHROME1, which is not converted.
  - The tesseract update alone lowers recall, so the preprocessing fixes (Step 4.1–4.3) come first, and the 2×2 comparison of Step 3 is needed before choosing the tesseract version.
  - With only 35 texts, the numbers are coarse; the generated data adds volume.
  - On CT, a large share of the image is masked although no CT image has text. This destroys image content; it is the cost side for Step 4.6/4.7.
- **Baseline, generated data** (75 test files from phantoms, trixie): mono2 50.8 % removed, rgb 45.4 %, rgb_planar1 4.6 %, multi-frame 11.1 % (text on later frames missed), mono1/ybr_rct_j2k/ybr_jpeg 0 %.

A Python harness (pydicom + the JSON reports from step 0.2) computes, per condition in the grid above, separately for DERIVED and ORIGINAL images, and per frame for multi-frame files (a file counts as missed if text is missed on any frame):

- **Text-pixel recall** (main de-identification metric): the share of ground-truth text pixels covered by a mask (`remove` and `allowed` boxes, since the allow-list is empty until step 6).
- **Image-level miss rate:** images with any ground-truth box less than 90% covered.
- **Box precision/recall at IoU ≥ 0.3.** The threshold is low because tesseract boxes words, while the ground truth boxes text lines.
- **False-positive load:** spurious boxes per image and the share of non-text pixels masked. On the negative set, every box is a false positive.
- **Leakage check:** run OCR on the output image and count readable characters left.
- **Runtime** per image.
- **Recall vs. false positives across confidence thresholds.** Computed from the JSON reports, which keep every box with its confidence. This shows what ignoring the confidence actually buys: if some threshold removes many false positives without losing any text pixels on the dev split, it can be used. Otherwise the current "mask everything" policy stays.

Deliverable: a results table such as "MR / 16-bit / 8 px / corner: recall X, FP/image Y" for `rewritepixel:legacy`. This is the baseline every later change is compared against.

## Step 3: Test whether updating tesseract improves performance

Use a 2×2 design so the effect of the tesseract version is separated from the preprocessing fixes (step 4.1):

| | Legacy preprocessing | Fixed preprocessing |
|---|---|---|
| Tesseract 4.0-beta (Ubuntu 18.04) | A (baseline) | B |
| Tesseract 5.5.0 (Debian 13 package, `rewritepixel:trixie`) | C | D |

- Also compare `tessdata_fast` with `tessdata_best`, `eng` with `eng+nor`, and page segmentation modes 3 (auto, current) vs. 11/12 (sparse text).
- Same test set and harness for all runs. Report the change in recall and false positives per condition.
- Expectation to test: B vs. A (preprocessing) will matter more than C vs. A (tesseract version). Decide on the upgrade from the measured numbers.

**Status (2026-11-26): first 2×2 measured** (MIDI-B synthetic validation, 35 burned-in texts; generated data, 852 text boxes; share of text boxes removed):

| | Legacy preprocessing | Fixed preprocessing |
|---|---|---|
| Tesseract 4.0-beta (Ubuntu 18.04) | A: MIDI-B 25.7 %, generated 21.7 % | B: MIDI-B 48.6 %, generated 69.7 % |
| Tesseract 5.5.0 (Debian 13) | C: MIDI-B 8.6 %, generated 16.1 % | D: MIDI-B 11.4 %, generated 60.6 % |

- As expected, the preprocessing (B vs. A) matters more than the version. But the Debian 13 build is worse than the old build in both columns, so upgrading alone would lower recall.
- **Language data and engine mode (2026-11-26).** The language data is not the cause: both images ship byte-identical `tessdata_fast` 4.1.0 (`eng`, `nor`). Compared on a MIDI-B subset (all 35 texts, all single-frame DX/CR/MG/US, 100 random CT/MR/PT each; 514 files) and on the generated data, with `evaluation/compare_ocr.sh` and the official 4.1.0 releases of each variant. Share of text boxes removed:

  | | fast (installed) | best | full (`tessdata`), LSTM | full, legacy engine (`--oem 0`) |
  |---|---|---|---|---|
  | 4.0-beta, MIDI-B subset | 48.6 % | **57.1 %** | crash | 22.9 % |
  | 5.5.0, MIDI-B subset | 11.4 % | 11.4 % | 11.4 % | crash |
  | 4.0-beta, generated | 69.7 % | 71.1 % | 69.4 % | 63.1 % |
  | 5.5.0, generated | 60.6 % | 58.9 % | 58.7 % | 59.6 % |

  - With 5.5 the language data makes no difference. With 4.0-beta, `tessdata_best` helps (+8.5 points on MIDI-B), at the cost of more boxes on images without text (masked area 33.9 % vs. 33.0 %).
  - The legacy engine is worse than LSTM. With `eng+nor`, the legacy part of the full data aborts the whole process (tesseract assertion in `unicharset.h`). One image can stop a run, so step 5 needs crash isolation (for example a child process per file, or a retry with `eng` only).
  - Tesseract 5.5 parameters do not close the gap either (35 MIDI-B text images, 60 without text, PSM 3). Removed texts: default 1, inverted image 1, `invert_threshold=1` 1, Sauvola binarization 2, table detection off 1, Leptonica Otsu 0. The difference is in the page layout analysis of 5.x.
- **Decision (2026-11-27):** (a) as a short-term baseline, (c) as the main path. Options were (a) tesseract 4.1 built from source on Debian 13, (b) tesseract 5.5 with sparse-text segmentation plus a box-size filter, (c) a dedicated text detector (4.5) with tesseract only as a second opinion.
- **(a) Tesseract 4.1.3 on Debian 13** (`Dockerfile.tess4`, image `rewritepixel:tess4`; tesseract 4.1.3 and leptonica 1.82.0 from source, both pinned by checksum, `tessdata_best`). Test suite passes. It does not keep the 4.0-beta recall. Measured on the MIDI-B subset with `evaluation/letter_coverage.py`, a text counts as removed if ≥ 99 % of its letter pixels are masked (see below):

  | | texts removed | without boxes > 25 % of the height or > 10 % of the area |
  |---|---|---|
  | 4.0-beta + best (`legacy` image) | 23/35 | 11/35 |
  | 4.1.3 + best (`tess4`) | 9/35 | 8/35 |
  | 5.5.0 + fast (`trixie`) | 6/35 | 5/35 |
  | PP-OCRv4 text detector (below) | 33/35 (visual check: 35/35) | – |

  The lead of 4.0-beta comes mostly from "word" boxes that cover large parts of the image or the whole image; this is also why it masks a third of the area of images without text. No tesseract version is a usable main detector.
- **Why a letter measure.** The MIDI-B rectangles often enclose two text lines and the empty area next to the shorter line, so "95 % of the rectangle masked" (`evaluate.py`) fails tight boxes that mask every letter. `letter_coverage.py` estimates the letters inside each rectangle (Otsu threshold, smaller class) on the OCR input image. It fails where the background behind the text changes from bright to dark; the two detector "misses" above are such cases, and the images show all letters masked.
- **(c) First result with a pre-trained detector** (PP-OCRv4 DB text detection, ONNX, 4.7 MB, Apache 2.0, run via RapidOCR 1.3.24 in `evaluation/detect_textdet.py` on the same OCR input images; detection only, no recognition, boxes padded like rewritepixel):

  | | MIDI-B texts removed (letters) | MIDI-B found (≥ 50 % of rectangle) | MIDI-B images without text that get boxes | masked area outside text | generated data: text boxes removed | text pixels removed |
  |---|---|---|---|---|---|---|
  | detector, longest side 960, box threshold 0.5 | 29/35 | 91.4 % | 49.9 % | 7.3 % | 75.3 % | 90.4 % |
  | detector, 1600, 0.5 | 33/35 | 100 % | 50.3 % | 6.7 % | 75.3 % | 90.4 % |
  | detector, 1600, 0.3, unclip 2.0 | 33/35 | 100 % | 52.4 % | 8.3 % | **82.9 %** | **92.7 %** |
  | tesseract 4.0-beta + best | 23/35 | 71.4 % | 82.2 % | 33.9 % | 71.1 % | 84.3 % |
  | tesseract 5.5 + fast | 6/35 | 22.9 % | 75.2 % | 19.0 % | 60.6 % | 77.0 % |

  - Generated data per variant (detector 1600/0.3/2.0 vs. tesseract 4.0-beta + best): MONOCHROME1/2 84 % vs. 77 %, RGB 84 % vs. 72 %, JPEG 83 % vs. 75 %, multi-frame 74 % vs. 42 %.
  - The detector also boxes the "R"/"L" orientation markers (allow list, step 6).
  - Inference takes about 0.03–0.1 s per frame on one CPU thread, compared with 0.3–13 s per image for tesseract.
  - Debian 13 packages ONNX Runtime 1.21 (`libonnxruntime-dev`) and OpenCV DNN 4.10, so the detector can run in the C++ program with distribution packages.
- Cost of the fixed preprocessing: more image area is masked on images without text (MIDI-B, B: 29.6 %, D: 22.0 %; before: 15.3 %, 12.2 %). On CT, about 60 % of the image area is masked by a few very large "word" boxes. See step 4.6/4.7.
- **Page segmentation experiment** (tesseract 5.5 command line on the fixed-preprocessing images; 35 MIDI-B text images, 60 images without text):

  | Setting | Texts removed | Images without text that get boxes | Area masked on them |
  |---|---|---|---|
  | PSM 3 (current) | 1/35 | 17/60 | 1.2 % |
  | PSM 11 (sparse text) | 10/35 | 48/60 | 7.6 % |
  | PSM 11, downscaled to 1000 px | 12/35 | 46/60 | 9.0 % |
  | PSM 11, original + 1000 px | 13/35 | 48/60 | 9.3 % |

  - Running OCR on the inverted image adds nothing; tesseract 5 already tries inverted lines.
  - After the preprocessing fix, the texts are clearly readable in the OCR input, yet even PSM 11 misses most of them. The rest of the gap: very large letters (70–100 px) next to anatomy, short initials (2–3 letters), and mirrored or rotated markers ("NKF", "CMS", "ACO").
  - This supports a text detector instead of OCR (4.5) and the series-consistency cue (4.4).

## Step 4: Additional changes to improve the detection rate

Ranked by expected impact per effort. Re-run the step 2 harness after each change and keep the results table up to date.

1. **Fix the preprocessing.** **Done 2026-11-26** as `--preprocessing fixed` (new default; `legacy` is kept for the comparisons).
   - Decompress with GDCM first; the masked image is written uncompressed (this also fixes writing JPEG/JPEG 2000 input). Palette color is converted to RGB.
   - Every frame is processed; boxes carry a `frame` field.
   - Pixel access through BitsStored, PixelRepresentation and PlanarConfiguration. Gray frames are scaled linearly from minimum to maximum; MONOCHROME1 is inverted for OCR. YBR_FULL is converted for OCR only, and its pixel data stays YBR_FULL.
   - Masking: boxes padded by max(2 px, 20 % of the box height), filled with the displayed black (MONOCHROME2: frame minimum; MONOCHROME1: frame maximum; RGB 0; YBR_FULL Y=0, Cb=Cr=mid). The safe list is not used (4.7).
   - One tesseract engine per thread, and a shared work queue. On MIDI-B: 0.2–0.4 s per CT/MR/US frame, 3–7 s per large DX/CR/MG image.
   - Tests: `tests/check_written.py` writes all test images and checks the output (uncompressed, text masked with the displayed black in every frame, rest unchanged). The conversion expectations are now kept per mode.
   - A percentile window was not added: min–max keeps burned-in text, usually at the extreme value, at full contrast. Upscaling and sparse-text page segmentation were measured separately (see step 3) and are not yet enabled.
   - Results: step 3 table (cells B and D).
   - Dispatch on `GetScalarType()` and PhotometricInterpretation.
   - Percentile window per image (e.g. 1st–99.5th).
   - Convert MONOCHROME1, PALETTE COLOR and YBR properly, and handle PlanarConfiguration 1 (for conversion and masking).
   - Upscale 2–3×, use sparse-text page segmentation.
   - **All frames:** convert, detect and mask every frame of a multi-frame image, at the right offset in the pixel buffer (frame size × frame index, also for PlanarConfiguration 1). The report gets a `frame` field per box. Test: a multi-frame test image with different text on each frame, including text that only appears on the last frame.
   - Keep masking every box regardless of confidence, unless step 2 finds a threshold that loses no text. Confidence is still written to the report for triage.
2. **Several passes, combined.** Run OCR on the windowed image, the inverted image, and a near-max-intensity view. Burned-in text is usually drawn at the extreme pixel value. Combine the boxes from all passes.
3. **Classical candidate detector.** Connected components on saturated or constant-value pixels, plus filters for text shape (stroke width/MSER, height 5–30 px, horizontal alignment). It's cheap, high-recall, and needs no OCR.
4. **Consistency across the series.** Burned-in text is identical across all slices of a series, or all frames of a multi-frame image, while anatomy changes. Pixels with near-zero variance across the slices or frames, at an extreme value, are strong text candidates. This is likely the most effective cue for MR/CT and for multi-frame renderings (rotating 3D views, cine). Candidates found this way are masked on every frame. This adds to the per-frame detection and does not replace it, since some text changes from frame to frame.
5. **Detect text instead of recognizing it.** De-identification only needs to know where text is, and tesseract is built for document pages. **Main path since 2026-11-27**: a pre-trained PP-OCRv4 DB detector already beats every tesseract version (step 3). Next: run it in rewritepixel with ONNX Runtime, then fine-tune or train on the step 1b data if the remaining misses need it.
   - **Status 2026-11-27: in rewritepixel, default** (`--detector textdet`; `ocr` and `both` remain; builds without ONNX Runtime, such as `Dockerfile.legacy`, fall back to `ocr`).
     - PP-OCRv4 DB detection (ONNX, from the pinned RapidOCR 1.3.24 wheel on PyPI, checksums verified in the Docker build), run with Debian's ONNX Runtime 1.21. Pre- and post-processing follow PaddleOCR (resize to a multiple of 32, longest side at most 1600; probability threshold 0.3, box threshold 0.3, unclip 2.0), with connected components from leptonica and axis-parallel boxes. The C++ version gives the same results as the Python reference.
     - Images with a longest side under 1024 pixels get a second pass enlarged to 1024, and the boxes of both passes are combined. On the generated data, text under 8 px high or with 1–3 characters was the main miss; removed text boxes rose from 82.9 % to 89.5 %.
     - `--max-text-height` (default 0.2 of the image height): taller boxes are not masked and are reported as `skip_too_large`. The detector takes bowel gas on CT for text (regions over half the image high). The tallest real text region was 10.4 % ("ROC" merged with a neighbor; at a limit of 0.10 that text would be lost). On the MIDI-B subset this lowers the masked area outside text from 12.7 % to 3.5 % without losing text.
       - **Exception since 2026-11-27:** boxes at least 3 times as tall as wide are always masked, because they are vertical text lines. On MIDI-B the large anatomy boxes are nearly square (height/width 1.0–1.8), and only 7 of 21,053 skipped boxes change (FP images 37.34 % → 37.36 %).
       - A first version that masked every box narrower than 0.2 of the image width also masked 1,493 anatomy boxes in 1,040 images, mostly PET and CT. It was dropped.
     - Debian's ONNX Runtime prints hundreds of "Schema error: ... already registered" lines when a session is created (the shared `libonnx` registers the operator schemas twice); stderr is muted while the model loads.
     - Tests: the written-output check runs for `textdet`, `ocr` and `both`; overlays (`--overlay detect`) use the selected detector.
   - **Results, full MIDI-B validation set** (23,921 images, 35 burned-in texts):

     | | texts found (≥ 50 %) | texts removed (letters) | images without text that get boxes | masked area outside text |
     |---|---|---|---|---|
     | original program (tesseract 4.0-beta, legacy preprocessing) | 37.1 % | – | 51.6 % | 15.3 % |
     | tesseract 4.0-beta, fixed preprocessing | 62.9 % | 23/35 | 65.7 % | 29.6 % |
     | tesseract 5.5, fixed preprocessing | 22.9 % | 6/35 | 55.3 % | 22.0 % |
     | **text detector (new default)** | **100 %** | **33/35 (visual check: 35/35)** | 37.3 % | **2.0 %** |

     Generated data: 89.5 % of text boxes and 95.5 % of text pixels removed (tesseract 4.0-beta + best: 71.1 %, 84.3 %; tesseract 5.5: 60.6 %, 77.0 %). Masked area outside text 5.2 %. Many of the remaining "images without text that get boxes" are images with real text that is not PHI and therefore not in the answer key: orientation markers on DX/CR/MG, measurements on US.
   - Time: about 0.3 s CPU per frame for 512 × 512 CT/MR (two passes) and 0.03–0.1 s per frame for large radiographs (one pass, scaled down). MIDI-B subset (514 files, 8 threads): 22 s, compared with 271 s for tesseract 5.5.
   - **Results on the dataset v2 test split** (step 1b: 3,033 files, 85,875 text boxes; `testdata/results/generated_v2/`; `evaluation/box_breakdown.py` for the per-box breakdown).
     - **Overall:** text boxes removed 96.0 %, text pixels removed 98.5 %, masked area outside text 13.9 %.
     - **By scene:** medical 95.1 %, screen captures of analysis software 96.9 %, report and web pages 96.7 %.
     - **Fonts:** held-out fonts 96.5 %, other fonts 95.8 %. The detector was not trained on any of them, so this split only becomes meaningful after fine-tuning.
     - **By text height:** under 6 px 83.0 %, 6–7 px 94.0 %, 8 px and more 95–97 %.
     - **By orientation:**
       - Before the aspect exception: vertical text 59–62 %, mirrored text 71 %.
       - Now: rot270 88.3 %, rot90 74.9 %, mirrored 68.1 %.
     - **By text kind:** tables and labels 98 %, paragraphs 95.7 %, lines 95.0 %, lists 89.0 %.
       - The list number is low mostly because of the metric: the leading "-" or "1." lies outside the detected box, so coverage stays between 80 and 95 %.
     - **Medical images by size:** on 128 × 144 PET with text in the usual sizes, removal was 66–77 %, because corner blocks merge into regions taller than the height limit. These images are no longer sources (see step 1b). On images of 256 px and more, removal is 96–97 %.
   - **Main remaining miss: single characters.** Isolated orientation markers (A, P, H, F, L, R, V, I), plain, mirrored or rotated, are often not detected at all. The DB detector was trained on words.
   - **Next:**
     - Fine-tune the detector on the dataset v2 training split. Its targets: single characters and markers, mirrored and rotated text, text under 6 px.
     - Compare held-out and seen fonts afterwards.
     - Series consistency (4.4) can turn the `skip_too_large` boxes on CT into a review list.
   - **Compatibility with upstream master (2026-12-03):** this version was built from an older checkout; upstream `mmiv-center/RewritePixel` master (2021) has 32 later commits. Taken over: `-c/--confidence` (boxes below the value are not masked; text detector confidence = box score x 100, so `-c 20` changes nothing), `-m/--storemapping` (same JSON format), the icon image replaced by one of the masked image (removed for color images), symbolic links followed, root with umask 0000 in the container. Tested in `tests/check_compat.py`.
   - **Status 2026-12-03 (later): `--box-thresh 0.2` is the default** (was 0.3): held-out text boxes not found 29 instead of 55, more images with small masks outside text (MIDI-B 3.0 instead of 2.4 %); `training/README.md`, "Box-score threshold 0.2".
   - **Status 2026-12-03: the default is now run v13_v6s** (PP-OCRv6 small, labels corrected with the rules in "Goals and rules"; held-out text boxes not found 55 instead of 1,060 with v7_v6s_b, more false masks; `training/README.md`, "Corrected labels").
   - **Status 2026-12-01: the default is now PP-OCRv6 small, run v7_v6s_b**, with mean padding (`--pad-input mean`) and no height limit (`--max-text-height 0`); reasons, results and open points: `training/README.md`, "Default model". The items below describe the previous default v5_e.
   - **Status 2026-11-28: fine-tuned detector is the default** (`RewritePixel/models/textdet_finetuned.onnx`, run v5_e; `textdet_finetuned.json` records the run, the data and the results). The PaddleOCR base model stays in the image (`--detector-model /usr/local/share/rewritepixel/ppocrv4_det.onnx`). Training code, data and the run history: `training/README.md`.
     - Fine-tuned in PyTorch from the PP-OCRv4 detector weights, exported back to ONNX; the C++ pre- and post-processing are unchanged.
     - **MIDI-B is not used in training** (since dataset v5). It is kept for validation and testing. Backgrounds and negatives come from T7data, the hackathon data and IDC collections without burned-in PHI. Images that also occur in MIDI-B (same patient or series, found by pixel fingerprints) were removed.
     - **Training data of v5_e:**
       - generated text (dataset v5: medical images, report pages, screen captures), with tilted text;
       - real lead markers and technologist initials on CR/DX, reviewed on contact sheets;
       - the NQ report pages;
       - the colour set (`testdata/generated_v6c`: colour volume renderings and viewer graphics, see 4.9);
       - ultrasound overlay text from IDC (`training/data/us`, see 4.7).
     - **Labels:**
       - single letters are ignored, not targets (they do not identify anyone);
       - text found by a detector but not reviewed is an ignore region, so the model is not taught to suppress real text.
     - **Lessons from the earlier runs:**
       - Plain negatives taken from MIDI-B (v3_a) taught the model that real non-PHI text is background. It then lost the technologist initials (MIDI-B removed 71 % → 57 %).
       - Unlabelled markers in the background images (v4, v5_b) did the same: held-out real markers found by base 97 %, v4 73 %, v5_b 80 %. Reviewed marker labels fixed this (v5_c).
   - **Results, base vs. fine-tuned default** (all test data held out from training):

     | test set | metric | base | **v5_e** |
     |---|---|---|---|
     | dataset v5 test (3,069 images, 94,100 boxes) | text boxes removed / images clean | 91.5 % / 41.1 % | **98.4 % / 80.4 %** |
     | tilted text (2,439 images) | text boxes removed / images clean | 85.1 % / 23.2 % | **97.7 % / 75.9 %** |
     | colour set (2,000 images, 4 formats) | text boxes removed | 84.3 % | **96.4 %** |
     | colour set | images without text that get boxes | 87.2 % | **25.2 %** |
     | NQ report pages (4 pages, 2,502 boxes) | text boxes removed | 87.8 % | **99.6 %** |
     | real CR/DX markers, held out (143) | found | 97 % | **98.6 %** |
     | ultrasound, held-out series (382 frames, 5,762 boxes) | found / removed | 91.3 % / 80.7 % | **99.7 % / 99.1 %** |
     | MIDI-B, full validation set (23,899 images, 35 texts) | found / removed | 100 % / 71.4 % | 100 % / 71.4 % |
     | MIDI-B, tight answer key (2026-12-03: name/DOB blocks split into one tight box per line, 45 boxes) | found / removed | - | - (v7_v6s_b, v12_v6s and v13_v6s: 100 % / 100 %) |
     | MIDI-B | images without text that get boxes | 37.3 % | **2.3 %** |
     | MIDI-B | masked area outside text | 2.0 % | **0.1 %** |

     - **MIDI-B removal:** the 10 texts counted as not removed are all found, but the mask covers 50–95 % of their answer-key box (removed means ≥ 95 %). The answer-key boxes are larger than the letters: for the base detector, the visual check (table above) found all letters masked; for v5_e it has not been repeated. Base, v5_c, v5_d and v5_e all remove 25 of the 35.
     - **Ultrasound:** the held-out ultrasound labels were made from the base, v4 and v5_c detections, so text missed by all three is absent; the scores of these three models are optimistic there, v5_e's less so (its detections were not used).
     - **Remaining false positives:** mostly real text that the MIDI-B answer key does not mark (radiograph markers, ultrasound settings and measurements), plus ultrasound icons and calipers: v5_e masks outside text on 42 % of the held-out ultrasound frames (v5_c 72 %).
   - Option: the DB/EAST detector via OpenCV DNN (`TextDetectionModel_DB`).
   - Better option: train a small YOLOv8 detector on the step 1b data. `render_char_to_28x28` already writes YOLOv8-compatible labels. Export it to ONNX and run it in C++ (ONNX Runtime or OpenCV DNN).
   - Keep tesseract as an optional second opinion.
6. **Use the DICOM header as a prior.** Be more sensitive when BurnedInAnnotation (0028,0301) is YES, for Secondary Capture and DERIVED images, and for US. Optionally match recognized text against the header's PatientName, IDs and dates.
7. **Safer masking.** Padding, the displayed-black fill, and removing the safe list are done in `--preprocessing fixed` (2026-11-26). Still open: Pixel Padding Value, ultrasound corner bands, and a size limit for implausibly large "word" boxes (CT: about 60 % of the area masked without any text).
   - Pad boxes by 2–4 px and clip them to the image.
   - Fill with the background value for the modality (Pixel Padding Value, or the min/max depending on photometric interpretation), not 0.
   - Optional fixed corner bands for known ultrasound layouts.
   - **Ultrasound, 2026-11-28: learned instead of fixed bands.** 669 IDC ultrasound files (851 frames, 25 series, GE, Philips, Siemens, Acuson, SonoSite) were labelled from the detections of base, v4 and v5_c, reviewed on contact sheets: overlay text is a target, icons, logos, calipers and colour Doppler are background, icon-and-text boxes are ignored. A search for bright blobs on the black border that no detector found turned up only icons and 2 texts. 25 % of the series per manufacturer are held out. Trained in v5_e (results in 4.5).
   - Remove the hard-coded `safeList`, so every detected word is masked. A configurable allow-list, empty by default, follows in step 6.
8. **Self-check and review queue.** Run detection again on the output. Images that still contain text, or had low-confidence boxes, go to a `review.csv` for manual inspection.
9. **A profile for color renderings** (DERIVED images with 3 samples per pixel, or Secondary Capture). Use the cues that separate overlay text from a rendered surface:
   - **Color.** Overlay text uses a few saturated or pure colors (white, yellow, green) with exactly repeated pixel values. Surface shading has smooth gradients.
   - **Location.** Text usually sits on the uniform background outside the rendered object. Segment the object first, then mask every candidate on the background and image border, regardless of confidence (masking there costs no image information).
   - **Shape.** A plausible text line has consistent character height, horizontal baseline alignment and regular spacing. Inside the object, flag boxes that fail these checks or the color check, e.g. recognized "words" that are a single repeated glyph such as `IIII`, `|||` or `mmm`.
   - **Policy for flagged boxes.** An option `--rendering-policy mask|review` decides what happens to them. The default `mask` keeps today's recall-first behavior. `review` leaves the pixels intact and lists the boxes in `review.csv`, so no candidate is dropped silently.
   - **Fixed layouts.** Known viewer layouts (corner text blocks of a given vendor/software, taken from the Manufacturer and SoftwareVersions tags) can be masked as fixed regions.
   - **Measurement.** On the rendering negative set, measure false-positive boxes per image before and after this profile.
   - **Status 2026-11-28: training data instead of a rule-based profile.** The colour set (`testdata/generated_v6c`) has colour volume renderings of procedural phantoms and gray images with viewer graphics (arrows, rulers, crosshairs, colour bars) and text in viewer colours, written as RGB, RGB planar 1, YBR_RCT JPEG 2000 and YBR JPEG. Trained from v5_d on. On its test split, images without text that get boxes fell from 87 % (base) and 79 % (v5_c) to 25 % (v5_e), with more text removed (84 % → 96 %). The two CBCT screen captures with an arrow (`CBCT_Rendering.png`, `CBCT_Rendering_02.png`) get no boxes from v5_c, v5_d or v5_e. `--rendering-policy` and fixed layouts are not needed for now.
## Step 5: Engineering and release

- Multi-stage Debian 13 Dockerfile with the system GDCM package, and a cleaned-up CMake file (done). Still open: pin the base image by digest for reproducible builds.
- Multi-architecture images (2026-11-28): `docker buildx build --platform linux/amd64,linux/arm64 -t rewritepixel:trixie --load .` and the same with `--target eval -t rewritepixel-eval`. Both architectures carry the fine-tuned default model (same checksum) and pass `tests/run_tests.sh` (`PLATFORMS="linux/arm64 linux/amd64"`; amd64 emulated on an arm64 host).
- Write output as uncompressed explicit little endian, with the lossy-compression flag set correctly.
- Add the De-identification Method tag (0012,0063). Decide whether to generate new UIDs.
- One tesseract instance per thread, freed properly, and quieter logging.
- Continuous integration that runs a small regression subset of `testset-v1` and fails if recall drops.
- Document what is out of scope: the program does not anonymize the header (overlays: see `--overlay` below).

## Step 6 (later): Allow-list for text that may stay

Until this step, the allow-list is empty and every detected text region is masked. This step adds the option to keep useful text that carries no patient information. The main example is "L" and "R" on X-rays: they mark patient orientation, and removing them can cause left/right errors in later use of the images.

**Implementation.** The allow-list is **empty by default**. Users enable it explicitly with `--allow-list allow.json`. Text is kept only under strict conditions, so the allow-list cannot become a leak:
- **Configured vocabulary per modality.** E.g. CR/DX/XA: `L, R, AP, PA, LAT, LAO, RAO, ...`; MR/CT: `A, P, S, I, L, R, H, F`. Entries are matched case-sensitively against the whole token. An example file ships with the container but is not active. The old `safeList` words can become optional entries in it.
- **Isolation.** A token is kept only if it is the only text on its line and no other candidate box lies within a margin (e.g. 2 character heights). In "R. Smith" or "L 12.03.1965" the "R" or "L" is part of a line with removable text, so the whole line is masked.
- **Confidence in the safe direction.** Keeping text requires high OCR confidence (threshold set on the dev split so that no `remove` text is kept). A low-confidence "R" is masked. Confidence here only ever leads to more masking.
- **Plausible size and position.** Single-character markers are expected near the image edges or edge midpoints, at a typical marker size. An "L" in the middle of a text block is masked.
- **Audit trail.** Every kept token goes into the JSON report with its box and the rule that allowed it, so reviewers can check what was left on the image.
- **Physical lead markers.** On X-rays the "L"/"R" is often a lead marker imaged with the patient, not burned-in text. They are treated the same way: detected, then kept if the rules match.

**Test data for this step** (extends `testset-v1`):
- **Changes in `render_char_to_28x28`:**
  - Add an "Orientation" text type (L, R, A, P, S, I, H, F, AP, PA, LAT, LAO, RAO, ...) and a "mid-edges" placement.
  - Write a class label (`remove` / `allowed`) into `boundingBoxes.json` and the PASCAL VOC / YOLO output. This extends the existing `--multiclass` option.
- **Three generated conditions:**
  - no allowed text
  - isolated orientation markers at the edge midpoints
  - markers placed next to removable text (adversarial cases)

**Measurement:**
- **Recall stays first.** With the allow-list enabled, recall on `remove` text must be unchanged compared to the empty list, including the adversarial cases.
- **New measure: allowed-text preservation,** the share of `allowed` boxes left unmasked. It is a secondary goal and must never be bought with lower recall.

## Decision points

- **After step 2:** is recall on white-background (MONOCHROME1) PET above zero? If not, the conversion fix (4.1) is confirmed as the top priority.
- **After step 3:** upgrade tesseract, and to which version and training data.
- **After steps 4.1–4.4:** if text-pixel recall on the test split is still below target (e.g. 99%), move on to the learned detector (4.5).
