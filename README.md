# Sanitize DICOM image data with text annotations

RewritePixel finds text that is burned into the pixel data of DICOM images (patient names, birth dates, measurement labels, markers) and masks it with black boxes. The default is a text detection network: PaddleOCR's PP-OCRv6-small detector, fine-tuned on burned-in text in medical images and run with ONNX Runtime. Tesseract OCR is still available as an alternative or an extra detector.

**[Infographic: results of the new version compared with the previous Tesseract-based version](https://mmiv-center.github.io/RewritePixel/)**. It covers results by test set and by modality, example images, the technical changes, the effect of fine-tuning, the test data with its licences, the methods and the limitations. On about 26,700 public test images, the share of labelled text regions removed rose from 25.2 % to 98.2 %. The share of images with false-positive masks fell from 41.4 % to 4.0 %. The `infographic/` folder holds the page with its data and images. Its `scripts/` folder holds the scripts behind every number on the page (see [infographic/scripts/README.md](infographic/scripts/README.md)).

Warning: This program does not try to anonymize DICOM tags. Please check out the https://github.com/mmiv-center/DICOMAnonymizer project for a fast tag anonymizer.

Warning: No detector is perfect. Small single letters (e.g. orientation letters on 3D renderings) can be missed, and some image content can be masked. See the limitations in the infographic, and verify the output before you release data.

### What changed

Compared with the previous version (master until commit d791078, Tesseract 4 OCR):

- **Text detection instead of OCR.** A text detection network finds text regions without reading them. Its ONNX model is set with `--detector-model`, and `--detector` chooses `textdet`, `ocr` (Tesseract) or `both`.
- **Fine-tuned model.** `models/textdet_finetuned.onnx` is PP-OCRv6-small fine-tuned on burned-in DICOM text. `models/textdet_finetuned.json` records the training run, the data and the validation results. The PaddleOCR base model (PP-OCRv4, `ppocrv4_det.onnx`) also ships in the Docker image for comparisons.
- **Pixel data handling (`--preprocessing fixed`, the default).**
  - Every frame of multi-frame images is processed, each frame scaled from its minimum to its maximum value.
  - MONOCHROME1, RGB (both planar configurations), YBR_FULL and PALETTE COLOR images are supported.
  - Compressed data is read and written back uncompressed.
  - Masks are padded and filled with the value displayed as black.
  - The original behaviour is still available as `--preprocessing legacy`.
- **Overlays** (group 60xx) are removed by default. Use `--overlay detect` to clear only the text found in them, or `--overlay keep` to leave them unchanged.
- **Reports and debugging.** `--detect-only` finds text without writing any DICOM files. `--report` writes a JSON report with the image properties and every detected box, its confidence and the action taken (`mask`, `skip_low_confidence`, `skip_too_large`, `skip_safelist`, …). `--debug-dir` writes the detector input as PNG, plus a copy with the boxes drawn in.
- **Input.** `--input` accepts a single file or a directory. Sub-directories and symbolic links are searched, and each file is processed once.
- **Confidence default.** `--confidence` now defaults to 0, so every detected box is masked.

### Build

We are using cmake to create a make file for the compilation. The program depends on GDCM, Tesseract/Leptonica and, for the text detector, ONNX Runtime. The program uses the text detector only if it was built with ONNX Runtime (`HAVE_ONNXRUNTIME`); otherwise it falls back to Tesseract. The Dockerfile (Debian 13: Tesseract 5.5, GDCM 3.0.24, ONNX Runtime 1.21) is the reference for how to compile the program.

```
# in the best of all worlds this is sufficient to create the build system
cmake -DCMAKE_BUILD_TYPE=Release .
make
```

Using docker (builds the local source; the `models/` folder with `textdet_finetuned.onnx` and `textdet_finetuned.json` must be present):
```
> docker build -t rewritepixel -f Dockerfile .
# or for both architectures:
> docker buildx build --platform linux/amd64,linux/arm64 -t rewritepixel --load .
...
> docker run -it --rm rewritepixel --help
USAGE: rewritepixel [options]

Options:
  --help                  Rewrite DICOM images to remove text. Read DICOM image
                          series and write out an anonymized version of the
                          image data.
  --input, -i             Input directory or file.
  --output, -o            Output directory (not needed with --detect-only).
  --numthreads, -t        How many threads should be used (default 4).
  --confidence, -c        Confidence threshold (0..100): boxes with a lower
                          confidence are not masked (default 0: mask every box).
  --storemapping, -m      Store the detected boxes as a JSON file.
  --detect-only           Only detect text, do not change or write any DICOM files.
  --report, -r            Write a JSON report with the image properties and all
                          detected boxes (text, confidence, action).
  --debug-dir             Write the detector input as PNG, and a copy with the
                          detected boxes drawn in.
  --overlay               remove (default) | detect | keep
  --preprocessing         fixed (default) | legacy
  --oem                   Tesseract engine mode 0..3 (default 3).
  --detector              textdet (default with ONNX Runtime) | ocr | both
  --detector-model        ONNX model of the text detector (default
                          /usr/local/share/rewritepixel/textdet_finetuned.onnx).
  --max-text-height       Do not mask boxes taller than this fraction of the
                          image height (default 0: no limit).
  --split-tall-regions    on (default) | off
  --pad-input             mean (default) | black | none
  --box-thresh            Text detector box threshold (default 0.2).

Examples:
  rewritepixel --input directory --output directory
  rewritepixel --input directory --detect-only --report report.json --debug-dir debug
  rewritepixel --input directory --output directory --overlay detect
  rewritepixel --help
```
The list above is shortened. `rewritepixel --help` prints the full description of each option.

Notice: Don't forget that docker will not automatically see your system's directories. You need to use the '-v' option to make a folder visible inside the container before you can access data stored on your system. Here is an example. Our data folders 'test_input' and 'test_output' are in the current user's Documents directory.
```
docker run -it -v /home/<user name>/Documents/:/data --rm rewritepixel -i /data/test_input/ -o /data/test_output/
```
The container runs with umask 0000, so the written files can be read and written by everyone on the host. To write them as your own user instead, add `--user $(id -u):$(id -g)`.
