# Scripts behind the infographic

These scripts produced every number and example image in `../index.html` (measured 2026-12-05). They are meant to run
from one work directory that holds them together with the data they create (`rep/`, `map/`, `chunks/`, `out_up/`,
`logs/`); the shell scripts use their own directory unless `W` is set. Python: `score.py`, `summarize.py`,
`robustness.py` and `build.py` need only the standard library and numpy; `render.py` and `verify_up.py` need pydicom
with pylibjpeg (the `training/.venv` has both).

1. **Old container** (production until now): upstream `mmiv-center/RewritePixel` master, commit d791078.
   `git -C ../../RewritePixel show origin/master:<file>` for `rewritepixel.cxx json.hpp optionparser.h`, plus
   `CMakeLists.upstream.txt` as `CMakeLists.txt`, then
   `docker buildx build --platform linux/arm64 -f Dockerfile.upstream -t rewritepixel:upstream-master --load .`
2. **Test inputs:** `stage.py <work dir>` hard-links the held-out sets (`training/data/.../heldout_ground_truth.json`)
   into `in/<set>/` and writes `gt_<set>.json`; `chunk.py <src> chunks/<set> 300` splits a set into batches of at most
   300 files (MIDI-B: `testdata/midi-b/synthetic-validation`).
3. **Runs, production settings (`-c 20`):** `run_chunk.sh <set> <chunk>` for the old container (records its boxes with
   `-m`); `retry_each.sh <set>` re-runs the files it failed to read in a batch, one per process; `run_new.sh
   <set>=<input dir> ...` runs `rewritepixel:latest` with `--detect-only --report`.
4. **CT/MR set and published model:** the CT/MR captures live in `testdata/idc-ctmr` (selection, labels and their
   README); `run_ctmr.sh` runs the production container (with detector-input PNGs), PP-OCRv6-small/-medium and
   PP-OCRv4 as published, and the old container over `testdata/idc-ctmr/use` (chunks in `chunks/ctmr`).
   `run_base.sh <set>=<input dir> ...` runs PP-OCRv6-small as published (`training/models/external/
   PP-OCRv6_small_det_onnx`) via `--detector-model` with production settings, writing `rep/base_<set>.json`.
   `TAG=base06 BOX=0.6 run_base.sh ...` repeats it with PaddleOCR's default box threshold (`rep/base06_<set>.json`;
   score as `<set>_b06`, the MIDI-B sample `in/midib_s` as `midib_s_b06`).
   **Excluded images** (`excluded.json`): removed from the ground truth and from the `rep/` reports before
   scoring, so they count nowhere (one T7data image of the markers set whose source could not be established).
5. **Scoring:** `score.py <set> <ground truth> rep/new_<set>.json map/<set>/*.json [--base rep/base_<set>.json]` (both containers, same rules; `--base` adds the published model);
   results are grouped by DICOM modality, except that MG images with `TOMOSYNTHESIS` in ImageType are scored as `DBT`
   (breast tomosynthesis volumes) apart from 2D mammograms (`modality_group` in `score.py`, also used by `summarize.py`);
   `verify_up.py <set>` checks the rebuilt old-container boxes against the files it wrote; `robustness.py`.
6. **Training data:** `train_data.py train_data.json` (run in the work directory; `REPO` as for `sources.py`) rebuilds
   the training items of the default detector from `training/runs/v13_v6s/data.json` exactly as `train_det.py` does
   (and stops if the counts differ from those the run recorded), counts them per training set and modality, traces the
   real images, also the backgrounds of generated images, to their series and looks them up in the IDC index. It also
   counts the test images that occur in the training data (`rep/new_<set>.json`) and writes `gt_<set>_notrain.json`
   for the sets that have such images; score these as `score.py <set>_notrain gt_<set>_notrain.json ...` (same
   arguments as the set itself). `summarize.py` adds `score_<set>_notrain.json` to the set, `build.py` reads
   `train_data.json` next to `summary.json`.
7. **Page:** `render.py examples_render.json ex_out`, `summarize.py summary.json`, `sources.py sources.json`
   (source collection, licence and citation of every test image: idc-index, DataCite, cached in
   `datacite_cache.json`; needs `REPO` when run outside the repository),
   `build.py summary.json ex_out examples_text.json <out dir>`. `build.py` also reads `cv5_summary.json` and `cv5_folds.json` next to `summary.json`:
   copies of `training/data/cv5/summary.json` (`training/cv_summary.py`) and `training/data/cv5/folds.json`, for the
   section "Run-to-run variability" (5-fold cross-validation, see `training/data/cv5/README.md`). `summarize.py` adds the published model wherever a
   set was scored with `--base` (section "Effect of fine-tuning").
