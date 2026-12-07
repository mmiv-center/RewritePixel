/*=========================================================================

  Program: Remove rectangular regions in pixel data using gdcm

  Copyright (c) 2020 Hauke Bartsch

  For debugging use:
    cmake -DCMAKE_BUILD_TYPE=Debug .
  to build gdcm.

  https://github.com/tesseract-ocr/tesseract/wiki/APIExample
  To get support for norwegian try to install tesseract-lang
  > brew install tesseract-lang
  export TESSDATA_PREFIX=/usr/local/Cellar/tesseract/4.1.1/share/tessdata

  =========================================================================*/
#include "gdcmAttribute.h"
#include "gdcmDefs.h"
#include "gdcmDirectory.h"
#include "gdcmGlobal.h"
#include "gdcmIconImageGenerator.h"
#include "gdcmImageApplyLookupTable.h"
#include "gdcmImageChangeTransferSyntax.h"
#include "gdcmImageReader.h"
#include "gdcmImageWriter.h"
#include "gdcmReader.h"
#include "gdcmStringFilter.h"
#include "gdcmSystem.h"
#include "gdcmVersion.h"
#include "gdcmWriter.h"
#include "json.hpp"
#include "optionparser.h"
#include <gdcmUIDGenerator.h>

#include <leptonica/allheaders.h>
#include <tesseract/baseapi.h>
#ifdef HAVE_ONNXRUNTIME
#if __has_include(<onnxruntime_cxx_api.h>)
#include <onnxruntime_cxx_api.h>
#else
#include <onnxruntime/onnxruntime_cxx_api.h>
#endif
#endif

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <exception>
#include <fstream>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <sys/types.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <limits.h>
#include <map>
#include <set>
#include <pthread.h>
#include <stdio.h>
#include <vector>

using json = nlohmann::json;

// languages used for OCR, these require eng.traineddata and nor.traineddata in the tessdata directory
static const char *OCR_LANGUAGES = "eng+nor";
// tesseract engine mode (--oem): 0 legacy, 1 LSTM, 2 legacy + LSTM, 3 default (what the language data supports)
static int OCR_ENGINE_MODE = 3;

// How the pixel data is prepared for the text detection and how boxes are masked (--preprocessing)
//   Legacy: the original version (first frame only, fixed scaling of 16-bit data, MONOCHROME2/RGB only, mask with 0)
//   Fixed:  decompress, all frames, min-max scaling per frame, MONOCHROME1/YBR_FULL/PALETTE COLOR, planar
//           configuration 1, mask with the displayed black of the frame, boxes padded (VISION.md step 4.1-4.3)
enum class Preprocessing { Legacy, Fixed };

struct threadparams {
  const char **filenames;
  size_t nfiles;
  std::atomic<size_t> *next; // shared work queue: index of the next file to process
  std::string outputdir;
  std::string debugdir;
  bool detectonly;
  int overlayMode; // OverlayMode
  Preprocessing preprocessing;
  int thread; // number of the thread
  json results; // one entry per input file, merged into the report after all threads finished
};

// remove trailing spaces and \0 padding from DICOM string values
static std::string trim(const std::string &s) {
  size_t end = s.find_last_not_of(std::string(" \t\r\n\0", 5));
  size_t start = s.find_first_not_of(std::string(" \t\r\n\0", 5));
  if (end == std::string::npos)
    return "";
  return s.substr(start, end - start + 1);
}

// make a string usable as part of a file name
static std::string safeFileName(const std::string &s) {
  std::string r = s;
  for (auto &c : r) {
    if (!(isalnum((unsigned char)c) || c == '.' || c == '-' || c == '_'))
      c = '_';
  }
  return r;
}

// The image as it is given to tesseract: an 8-bit RGB(A) image created from the DICOM pixel buffer.
struct Conversion {
  PIX *pix = nullptr;
  std::string branch; // which conversion was used ("unsupported" if the pixel data was not converted)
  int minval = 0;     // range of the 8-bit values in the converted image (all channels)
  int maxval = 0;
};

// Convert the (first frame of the) DICOM pixel buffer into the image used for OCR.
// The conversions are unchanged from the original version (see VISION.md step 4.1 for the planned fixes).
static Conversion convertToPix(const gdcm::Image &gimage, const char *buffer, int WIDTH, int HEIGHT) {
  Conversion c;
  c.pix = pixCreate(WIDTH, HEIGHT, 32); // rgba colors, initialized with 0
  PIX *pixs = c.pix;
  if (gimage.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::RGB) {
    if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT8) { // hopefully always true
      c.branch = "RGB_UINT8";
      unsigned char *ubuffer = (unsigned char *)buffer;
      for (int i = 0; i < HEIGHT; i++) {
        for (int j = 0; j < WIDTH; j++) {
          l_uint32 val;
          l_int32 red = ubuffer[(i * WIDTH + j) * 3 + 0];
          l_int32 green = ubuffer[(i * WIDTH + j) * 3 + 1];
          l_int32 blue = ubuffer[(i * WIDTH + j) * 3 + 2];
          composeRGBPixel(red, green, blue, &val);
          pixSetPixel(pixs, j, i, val);
        }
      }
    } else {
      c.branch = "RGB_unsupported";
      fprintf(stderr, "Error: found color data with non-8bit per channel! Unsupported!\n");
    }
  } else if (gimage.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::MONOCHROME2) {
    // we can have 8bit or 16bit grayscales here
    if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT8) {
      c.branch = "MONOCHROME2_UINT8";
      unsigned char *ubuffer = (unsigned char *)buffer;
      for (int i = 0; i < HEIGHT; i++) {
        for (int j = 0; j < WIDTH; j++) {
          l_uint32 val;
          l_int32 v = ubuffer[i * WIDTH + j];
          composeRGBPixel(v, v, v, &val);
          pixSetPixel(pixs, j, i, val);
        }
      }
    } else if (gimage.GetPixelFormat() == gdcm::PixelFormat::INT16) {
      c.branch = "MONOCHROME2_INT16";
      short *buffer16 = (short *)buffer;
      for (int i = 0; i < HEIGHT; i++) {
        for (int j = 0; j < WIDTH; j++) {
          l_uint32 val;
          // PixelRepresentation is 1, so we have signed values -> 2complement
          l_int32 v = (unsigned char)std::min(255, (32768 + buffer16[i * WIDTH + j]) / 255);
          composeRGBPixel(v, v, v, &val);
          pixSetPixel(pixs, j, i, val);
        }
      }
    } else if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT16) {
      c.branch = "MONOCHROME2_UINT16";
      // pixel representation is 0 -> unsigned short
      unsigned short *buffer16 = (unsigned short *)buffer;
      for (int i = 0; i < HEIGHT; i++) {
        for (int j = 0; j < WIDTH; j++) {
          l_uint32 val;
          l_int32 v = (unsigned char)std::min(255, (buffer16[i * WIDTH + j]) / 255);
          composeRGBPixel(v, v, v, &val);
          pixSetPixel(pixs, j, i, val);
        }
      }
    } else {
      c.branch = "MONOCHROME2_unsupported";
      fprintf(stderr, "unknown pixel format in input... nothing is done\n");
    }
  } else {
    c.branch = "unsupported";
  }

  // range of the converted values
  int mn = 255, mx = 0;
  for (int i = 0; i < HEIGHT; i++) {
    for (int j = 0; j < WIDTH; j++) {
      l_int32 r, g, b;
      pixGetRGBPixel(pixs, j, i, &r, &g, &b);
      mn = std::min(mn, std::min(r, std::min(g, b)));
      mx = std::max(mx, std::max(r, std::max(g, b)));
    }
  }
  c.minval = (WIDTH * HEIGHT > 0) ? mn : 0;
  c.maxval = mx;
  return c;
}

// Mask a box in the pixel buffer with 0. Returns false if the pixel format is not supported for masking.
// With dryRun the buffer is not changed, only the return value is computed.
static bool maskBox(const gdcm::Image &gimage, char *buffer, int WIDTH, int x1, int y1, int x2, int y2, bool dryRun) {
  if (gimage.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::RGB) {
    if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT8) {
      if (dryRun)
        return true;
      unsigned char *ubuffer = (unsigned char *)buffer;
      for (int i = y1; i < y2; i++) {
        for (int j = x1; j < x2; j++) {
          ubuffer[(i * WIDTH + j) * 3 + 0] = 0;
          ubuffer[(i * WIDTH + j) * 3 + 1] = 0;
          ubuffer[(i * WIDTH + j) * 3 + 2] = 0;
        }
      }
      return true;
    }
  } else if (gimage.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::MONOCHROME2) {
    if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT8) {
      if (dryRun)
        return true;
      unsigned char *ubuffer = (unsigned char *)buffer;
      for (int i = y1; i < y2; i++)
        for (int j = x1; j < x2; j++)
          ubuffer[i * WIDTH + j] = 0;
      return true;
    } else if (gimage.GetPixelFormat() == gdcm::PixelFormat::INT16) {
      if (dryRun)
        return true;
      short *buffer16 = (short *)buffer;
      for (int i = y1; i < y2; i++)
        for (int j = x1; j < x2; j++)
          buffer16[i * WIDTH + j] = 0;
      return true;
    } else if (gimage.GetPixelFormat() == gdcm::PixelFormat::UINT16) {
      if (dryRun)
        return true;
      unsigned short *buffer16 = (unsigned short *)buffer;
      for (int i = y1; i < y2; i++)
        for (int j = x1; j < x2; j++)
          buffer16[i * WIDTH + j] = 0;
      return true;
    }
  }
  return false;
}

// ---------------------------------------------------------------------------------------------------------------
// Fixed preprocessing (VISION.md step 4.1-4.3)

// Access to the decoded (uncompressed) pixel buffer of any frame, sample and planar configuration.
struct PixelLayout {
  int W = 0, H = 0, frames = 1, samples = 1, planar = 0;
  int bitsAllocated = 8, bitsStored = 8, pixelRepresentation = 0;
  std::string pi; // photometric interpretation of the buffer

  static PixelLayout from(const gdcm::Image &img) {
    PixelLayout L;
    const gdcm::PixelFormat &pf = img.GetPixelFormat();
    L.W = img.GetDimension(0);
    L.H = img.GetDimension(1);
    L.frames = (img.GetNumberOfDimensions() == 3) ? std::max(1u, img.GetDimension(2)) : 1;
    L.samples = pf.GetSamplesPerPixel();
    L.planar = img.GetPlanarConfiguration();
    L.bitsAllocated = pf.GetBitsAllocated();
    L.bitsStored = pf.GetBitsStored() > 0 ? pf.GetBitsStored() : pf.GetBitsAllocated();
    L.pixelRepresentation = pf.GetPixelRepresentation();
    L.pi = trim(gdcm::PhotometricInterpretation::GetPIString(img.GetPhotometricInterpretation()));
    return L;
  }
  bool supported() const {
    return (bitsAllocated == 8 || bitsAllocated == 16 || bitsAllocated == 32) && (samples == 1 || samples == 3) && W > 0 && H > 0 &&
           bitsStored <= bitsAllocated;
  }
  size_t bufferSize() const { return (size_t)W * H * frames * samples * (bitsAllocated / 8); }
  size_t index(int f, int y, int x, int s) const {
    if (planar == 1 && samples > 1)
      return (((size_t)f * samples + s) * H + y) * W + x;
    return (((size_t)f * H + y) * W + x) * samples + s;
  }
  long long minStored() const { return pixelRepresentation == 1 ? -(1LL << (bitsStored - 1)) : 0; }
  long long maxStored() const { return pixelRepresentation == 1 ? (1LL << (bitsStored - 1)) - 1 : (1LL << bitsStored) - 1; }
  long long get(const char *buf, size_t i) const {
    unsigned long long raw;
    if (bitsAllocated == 8)
      raw = ((const unsigned char *)buf)[i];
    else if (bitsAllocated == 16)
      raw = ((const unsigned short *)buf)[i];
    else
      raw = ((const unsigned int *)buf)[i];
    raw &= (bitsStored >= 64) ? ~0ULL : ((1ULL << bitsStored) - 1); // ignore bits above BitsStored (e.g. overlay bits)
    long long v = (long long)raw;
    if (pixelRepresentation == 1 && (raw >> (bitsStored - 1)) & 1)
      v -= (1LL << bitsStored); // two's complement in BitsStored bits
    return v;
  }
  void set(char *buf, size_t i, long long v) const {
    v = std::max(minStored(), std::min(maxStored(), v));
    if (bitsAllocated == 8)
      ((unsigned char *)buf)[i] = (unsigned char)(v & 0xFF);
    else if (bitsAllocated == 16)
      ((unsigned short *)buf)[i] = (unsigned short)(v & 0xFFFF);
    else
      ((unsigned int *)buf)[i] = (unsigned int)(v & 0xFFFFFFFF);
  }
  bool isGray() const { return samples == 1 && (pi == "MONOCHROME1" || pi == "MONOCHROME2"); }
  // decoded 3-sample buffers that hold RGB values (GDCM's JPEG 2000 decoder returns RGB for YBR_RCT/YBR_ICT)
  bool isRGB() const { return samples == 3 && (pi == "RGB" || pi == "YBR_RCT" || pi == "YBR_ICT"); }
  bool isYBRFull() const { return samples == 3 && pi == "YBR_FULL"; }
};

// range of the stored values of one frame (all samples)
static void frameRange(const PixelLayout &L, const char *buf, int f, long long &mn, long long &mx) {
  mn = L.maxStored();
  mx = L.minStored();
  for (int s = 0; s < L.samples; s++)
    for (int y = 0; y < L.H; y++)
      for (int x = 0; x < L.W; x++) {
        long long v = L.get(buf, L.index(f, y, x, s));
        mn = std::min(mn, v);
        mx = std::max(mx, v);
      }
}

// Convert one frame into the image given to tesseract (32 bit RGB, like the legacy conversion).
//   gray:   linear from the frame minimum to the frame maximum (MONOCHROME1 inverted, so text has the same polarity)
//   rgb:    8-bit values as they are, other bit depths scaled from the frame minimum to maximum
//   ybr_full: converted to RGB (only for the text detection, the pixel data stays YBR_FULL)
static Conversion convertFrameFixed(const PixelLayout &L, const char *buf, int f) {
  Conversion c;
  c.pix = pixCreate(L.W, L.H, 32);
  if (!L.supported() || !(L.isGray() || L.isRGB() || L.isYBRFull())) {
    c.branch = "unsupported";
    return c;
  }
  long long mn, mx;
  frameRange(L, buf, f, mn, mx);
  const double scale = (mx > mn) ? 255.0 / (double)(mx - mn) : 0.0;
  auto to8 = [&](long long v) -> l_int32 {
    if (L.bitsAllocated == 8 && !L.isGray())
      return (l_int32)v; // 8-bit color: unchanged
    return (l_int32)std::lround((double)(v - mn) * scale);
  };
  const bool invert = L.pi == "MONOCHROME1";
  int omin = 255, omax = 0;
  for (int y = 0; y < L.H; y++) {
    for (int x = 0; x < L.W; x++) {
      l_int32 r, g, b;
      if (L.isGray()) {
        r = to8(L.get(buf, L.index(f, y, x, 0)));
        if (invert)
          r = 255 - r;
        g = b = r;
      } else if (L.isRGB()) {
        r = to8(L.get(buf, L.index(f, y, x, 0)));
        g = to8(L.get(buf, L.index(f, y, x, 1)));
        b = to8(L.get(buf, L.index(f, y, x, 2)));
      } else { // YBR_FULL
        double Y = (double)to8(L.get(buf, L.index(f, y, x, 0)));
        double Cb = (double)to8(L.get(buf, L.index(f, y, x, 1))) - 128.0;
        double Cr = (double)to8(L.get(buf, L.index(f, y, x, 2))) - 128.0;
        r = (l_int32)std::lround(std::max(0.0, std::min(255.0, Y + 1.402 * Cr)));
        g = (l_int32)std::lround(std::max(0.0, std::min(255.0, Y - 0.344136 * Cb - 0.714136 * Cr)));
        b = (l_int32)std::lround(std::max(0.0, std::min(255.0, Y + 1.772 * Cb)));
      }
      l_uint32 val;
      composeRGBPixel(r, g, b, &val);
      pixSetPixel(c.pix, x, y, val);
      omin = std::min(omin, (int)std::min(r, std::min(g, b)));
      omax = std::max(omax, (int)std::max(r, std::max(g, b)));
    }
  }
  c.branch = L.isGray() ? (invert ? "gray_inverted" : "gray") : (L.isRGB() ? "rgb" : "ybr_full");
  c.minval = omin;
  c.maxval = omax;
  return c;
}

// Mask a box (x2, y2 exclusive) in one frame with the value displayed as black: the frame minimum for MONOCHROME2,
// the frame maximum for MONOCHROME1, 0 for RGB, Y=0 and Cb=Cr=mid for YBR_FULL.
static bool maskBoxFixed(const PixelLayout &L, char *buf, int f, int x1, int y1, int x2, int y2, long long grayBlack, bool dryRun) {
  if (!L.supported() || !(L.isGray() || L.isRGB() || L.isYBRFull()))
    return false;
  if (dryRun)
    return true;
  x1 = std::max(0, x1);
  y1 = std::max(0, y1);
  x2 = std::min(L.W, x2);
  y2 = std::min(L.H, y2);
  const long long mid = 1LL << (L.bitsStored - 1);
  for (int s = 0; s < L.samples; s++) {
    long long v = L.isGray() ? grayBlack : ((L.isYBRFull() && s > 0) ? mid : 0);
    for (int y = y1; y < y2; y++)
      for (int x = x1; x < x2; x++)
        L.set(buf, L.index(f, y, x, s), v);
  }
  return true;
}

// padding added around a detected word before masking (anti-aliased glyph borders, slightly misplaced boxes)
static int maskPadding(int x1, int y1, int x2, int y2) {
  (void)x1;
  (void)x2;
  return std::max(2, (int)std::lround(0.2 * (y2 - y1)));
}

static void writeDebugImages(const std::string &debugdir, const std::string &name, PIX *pixs, const json &boxes);

// words that are not masked (only with --preprocessing legacy; the fixed version masks every word, an allow list is
// planned for a later step, empty by default, see VISION.md step 6)
static const std::vector<std::string> safeList = {"Patient", "Name", "Study", "Protocol"};

struct OcrWord {
  std::string text;
  float conf;
  int x1, y1, x2, y2;
  bool safe;                     // on the safe list, not masked
  const char *source = "ocr";    // "ocr" (tesseract word) or "textdet" (text detector region, no text)
  std::string language;          // tesseract only: recognition language, dictionary word, numeric (--storemapping)
  bool dictionary = false, numeric = false;
};

// --confidence (as in the original program, -c): boxes with a confidence below this value are not masked (action
// "skip_low_confidence"). Default 0: every box is masked (recall first, VISION.md). The text detector's confidence is
// the box score x 100, so values up to 100 x --box-thresh change nothing.
static float MIN_CONFIDENCE = 0.0f;

// the action for a detected box that is not on the safe list and not too large: "mask" or "skip_low_confidence"
static const char *confidenceAction(const OcrWord &w) { return w.conf < MIN_CONFIDENCE ? "skip_low_confidence" : "mask"; }

// tesseract details of a word in the report (only for tesseract words)
static void addOcrDetails(json &b, const OcrWord &w) {
  if (std::string(w.source) != "ocr")
    return;
  b["language"] = w.language;
  b["dictionary"] = w.dictionary;
  b["numeric"] = w.numeric;
}

// Run tesseract on an image and return all words. api is initialized once per thread (see ReadFilesThread); returns
// false if there is no initialized api. The confidence is reported; it is only used with --confidence above 0 (default:
// every box is masked to keep false negatives low).
static bool runOcr(tesseract::TessBaseAPI *api, PIX *pix, std::vector<OcrWord> &words, bool useSafeList) {
  if (api == NULL)
    return false;
  api->SetImage(pix);
  api->SetSourceResolution(70); // tried several, does not seem to make a different (prevents warning)
  api->Recognize(0);
  tesseract::ResultIterator *ri = api->GetIterator();
  tesseract::PageIteratorLevel level = tesseract::RIL_WORD;
  if (ri != 0) {
    do {
      const char *word = ri->GetUTF8Text(level);
      if (word == NULL)
        continue;
      OcrWord w;
      w.text = word;
      w.conf = ri->Confidence(level);
      const char *lang = ri->WordRecognitionLanguage();
      w.language = lang ? lang : "";
      w.dictionary = ri->WordIsFromDictionary();
      w.numeric = ri->WordIsNumeric();
      ri->BoundingBox(level, &w.x1, &w.y1, &w.x2, &w.y2);
      w.safe = useSafeList && std::find(safeList.begin(), safeList.end(), w.text) != safeList.end();
      words.push_back(w);
      delete[] word;
    } while (ri->Next(level));
    delete ri;
  }
  api->Clear();                   // results and image of this call
  api->ClearAdaptiveClassifier(); // no state carried over to the next image (legacy engine)
  return true;
}

// create and initialize the tesseract api of a thread (NULL if the languages could not be loaded)
static tesseract::TessBaseAPI *createOcr() {
  tesseract::TessBaseAPI *api = new tesseract::TessBaseAPI();
  if (api->Init(NULL, OCR_LANGUAGES, (tesseract::OcrEngineMode)OCR_ENGINE_MODE) != 0) {
    fprintf(stderr, "Error: could not initialize tesseract with languages \"%s\" and engine mode %d\n", OCR_LANGUAGES, OCR_ENGINE_MODE);
    delete api;
    return NULL;
  }
  return api;
}

// ---------------------------------------------------------------------------------------------------------------------
// Text detector (--detector textdet|both): a DB ("differentiable binarization") text detection network in ONNX format,
// by default PP-OCRv6 small detection, fine-tuned (VISION.md step 4.5; training/README.md, run v7_v6s_b). It only finds
// text regions, it does not read the text. The pre-
// and post-processing follow PaddleOCR/RapidOCR (resize to a multiple of 32, ImageNet normalization in BGR order,
// probability threshold, 2x2 dilation, one box per connected region, box score, box expansion by "unclip"), with
// axis-parallel boxes (larger than the rotated boxes of PaddleOCR for slanted text, which is fine for masking).

enum class Detector { Ocr, TextDet, Both };
#ifdef HAVE_ONNXRUNTIME
static Detector DETECTOR = Detector::TextDet; // default: the text detector finds more text than tesseract (VISION.md step 4.5)
#else
static Detector DETECTOR = Detector::Ocr; // built without ONNX Runtime: tesseract only
#endif
static const char *detectorName(Detector d) { return d == Detector::Ocr ? "ocr" : (d == Detector::TextDet ? "textdet" : "both"); }

static std::string TEXTDET_MODEL = "/usr/local/share/rewritepixel/textdet_finetuned.onnx";
static int TEXTDET_SIDE = 1600;               // longest image side given to the network (larger images are scaled down)
static int TEXTDET_UPSCALE_SIDE = 1024;       // smaller images get a second pass, enlarged to this longest side (small text)
static const float TEXTDET_THRESH = 0.3f;     // probability threshold for text pixels
// minimum mean probability over a region's bounding box (--box-thresh; lower than PaddleOCR's 0.5: recall first). 0.2
// since 2026-12-03 (was 0.3): text touching a logo or a small caliper index forms regions scoring 0.20-0.29
// (training/README.md "Box-score threshold")
static float TEXTDET_BOX_THRESH = 0.2f;
static const float TEXTDET_UNCLIP = 2.0f;     // box expansion (PaddleOCR: 1.5-2.0)
static const int TEXTDET_MAX_CANDIDATES = 1000;
// Network inputs smaller than TEXTDET_PAD_SIDE in width or height are padded at the right and bottom to that size
// (--pad-input): training crops are 640 x 640 with the image in the top left corner, and the detector is only
// reliable on inputs of that size (PP-OCRv6 took whole 128 x 128 PET slices for text). "mean" fills with the mean of
// the image per color channel, so the mean of the input does not change; "black" fills with 0.
static const int TEXTDET_PAD_SIDE = 640;
enum class PadInput { None, Mean, Black };
static PadInput PAD_INPUT = PadInput::Mean;
static const char *padInputName(PadInput p) { return p == PadInput::None ? "none" : p == PadInput::Mean ? "mean" : "black"; }
// boxes taller than this fraction of the image height are not masked (--max-text-height). No limit by default: the
// limit hid large false regions from the scores, and text could be skipped with them (training/README.md "No height
// limit in the scores"). Exception with a limit: boxes at least TEXT_LINE_ASPECT times as tall as wide are vertical
// text lines and are masked (large anatomy boxes are nearly square, height/width 1.0-1.8 on MIDI-B; vertical text
// lines 5-13).
static double MAX_TEXT_HEIGHT = 0.0;
static const double TEXT_LINE_ASPECT = 3.0;
static bool tooTall(int y1, int y2, int x1, int x2, int H) {
  return MAX_TEXT_HEIGHT > 0 && (y2 - y1) > MAX_TEXT_HEIGHT * H && (y2 - y1) < TEXT_LINE_ASPECT * (x2 - x1);
}
// A region taller than MAX_TEXT_HEIGHT can be stacked text lines joined by the detector (a column of ultrasound
// settings, the "L / initials / O" of a radiograph marker). Such a region is split into its lines, which are then
// masked, instead of being skipped (--split-tall-regions, training/README.md "Tall regions"). Stacked lines: at least
// SPLIT_MIN_LINES row bands whose highest probability is above SPLIT_LINE_ON, separated by rows whose highest
// probability is below SPLIT_LINE_OFF, and at least SPLIT_MIN_CORE of the region's pixels above SPLIT_CORE_PROB. Text
// columns have 0.26-0.42 of their pixels above 0.9; the anatomy on MIDI-B taken for text has at most 0.15 when it shows
// two or more bands. The region is cut at the lowest row between two bands; each band's box is the box of its pixels
// above SPLIT_BOX_PROB (unclipped like any region) and is masked unless it is too tall itself.
static bool SPLIT_TALL = true;
static const float SPLIT_LINE_ON = 0.7f, SPLIT_LINE_OFF = 0.6f, SPLIT_BOX_PROB = 0.5f, SPLIT_CORE_PROB = 0.9f;
static const int SPLIT_MIN_LINES = 2;
static const double SPLIT_MIN_CORE = 0.2;

#ifdef HAVE_ONNXRUNTIME
class TextDetector {
public:
  TextDetector(const std::string &model)
      : env(ORT_LOGGING_LEVEL_WARNING, "rewritepixel"), session(nullptr) {
    Ort::SessionOptions so;
    so.SetIntraOpNumThreads(1); // rewritepixel runs one image per thread
    so.SetInterOpNumThreads(1);
    so.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
    session = Ort::Session(env, model.c_str(), so);
    Ort::AllocatorWithDefaultOptions alloc;
    inputName = session.GetInputNameAllocated(0, alloc).get();
    outputName = session.GetOutputNameAllocated(0, alloc).get();
  }

  // Detect text regions in an 8-bit RGB image (32 bpp PIX); boxes in image coordinates (x2, y2 inclusive).
  // Images larger than TEXTDET_SIDE are scaled down. Images smaller than TEXTDET_UPSCALE_SIDE are run twice, at their
  // size and enlarged, and the boxes of both passes are combined: text only a few pixels high (e.g. 7 px on a 512 x 512
  // CT) is found much more often when enlarged (VISION.md step 4.5).
  // Session::Run is thread safe, one detector is shared by all threads.
  bool detect(PIX *pix, std::vector<OcrWord> &words) const {
    const int W = pixGetWidth(pix), H = pixGetHeight(pix);
    if (pixGetDepth(pix) != 32 || W < 1 || H < 1)
      return false;
    const int side = std::max(W, H);
    if (!detectPass(pix, side > TEXTDET_SIDE ? (double)TEXTDET_SIDE / side : 1.0, words))
      return false;
    if (side < TEXTDET_UPSCALE_SIDE && !detectPass(pix, (double)TEXTDET_UPSCALE_SIDE / side, words))
      return false;
    return true;
  }

private:
  bool detectPass(PIX *pix, double ratio, std::vector<OcrWord> &words) const {
    const int W = pixGetWidth(pix), H = pixGetHeight(pix);
    const int rw = std::max(32, (int)std::lround((int)(W * ratio) / 32.0) * 32);
    const int rh = std::max(32, (int)std::lround((int)(H * ratio) / 32.0) * 32);

    const bool pad = PAD_INPUT != PadInput::None;
    const int pw = pad ? std::max(rw, TEXTDET_PAD_SIDE) : rw, ph = pad ? std::max(rh, TEXTDET_PAD_SIDE) : rh; // input size

    // bilinear resize (pixel centers aligned, like cv2.resize) and normalization; channel order B, G, R
    std::vector<float> input((size_t)3 * pw * ph);
    const l_uint32 *data = pixGetData(pix);
    const int wpl = pixGetWpl(pix);
    const float mean[3] = {0.485f, 0.456f, 0.406f}, stdv[3] = {0.229f, 0.224f, 0.225f};
    const double sx = (double)W / rw, sy = (double)H / rh;
    const size_t plane = (size_t)pw * ph;
    double channelSum[3] = {0, 0, 0};
    for (int y = 0; y < rh; y++) {
      double fy = std::max(0.0, (y + 0.5) * sy - 0.5);
      int y0 = std::min(H - 1, (int)fy), y1 = std::min(H - 1, y0 + 1);
      double wy = std::min(1.0, fy - y0);
      for (int x = 0; x < rw; x++) {
        double fx = std::max(0.0, (x + 0.5) * sx - 0.5);
        int x0 = std::min(W - 1, (int)fx), x1 = std::min(W - 1, x0 + 1);
        double wx = std::min(1.0, fx - x0);
        double acc[3] = {0, 0, 0};
        const l_uint32 p[4] = {data[y0 * wpl + x0], data[y0 * wpl + x1], data[y1 * wpl + x0], data[y1 * wpl + x1]};
        const double w4[4] = {(1 - wx) * (1 - wy), wx * (1 - wy), (1 - wx) * wy, wx * wy};
        for (int k = 0; k < 4; k++) {
          l_int32 r, g, b;
          extractRGBValues(p[k], &r, &g, &b);
          acc[0] += w4[k] * b;
          acc[1] += w4[k] * g;
          acc[2] += w4[k] * r;
        }
        for (int c = 0; c < 3; c++) {
          double v = std::round(acc[c]); // cv2 rounds to 8 bit
          channelSum[c] += v;
          input[c * plane + (size_t)y * pw + x] = (float)((v / 255.0 - mean[c]) / stdv[c]);
        }
      }
    }
    if (pw > rw || ph > rh)
      for (int c = 0; c < 3; c++) {
        const double v = PAD_INPUT == PadInput::Mean ? channelSum[c] / ((double)rw * rh) : 0.0;
        const float fill = (float)((v / 255.0 - mean[c]) / stdv[c]);
        for (int y = 0; y < ph; y++) {
          float *row = input.data() + c * plane + (size_t)y * pw;
          std::fill(row + (y < rh ? rw : 0), row + pw, fill);
        }
      }

    Ort::MemoryInfo mem = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    const int64_t shape[4] = {1, 3, ph, pw};
    Ort::Value tensor = Ort::Value::CreateTensor<float>(mem, input.data(), input.size(), shape, 4);
    const char *inNames[1] = {inputName.c_str()};
    const char *outNames[1] = {outputName.c_str()};
    std::vector<Ort::Value> out;
    try {
      out = session.Run(Ort::RunOptions{nullptr}, inNames, &tensor, 1, outNames, 1);
    } catch (const Ort::Exception &e) {
      fprintf(stderr, "Error: text detector failed: %s\n", e.what());
      return false;
    }
    auto oshape = out[0].GetTensorTypeAndShapeInfo().GetShape();
    if (oshape.size() != 4 || oshape[2] != ph || oshape[3] != pw) {
      fprintf(stderr, "Error: text detector returned an unexpected shape\n");
      return false;
    }
    const float *prob = out[0].GetTensorData<float>();
    std::vector<float> unpadded; // the probability map of the image, without the padding
    if (pw > rw || ph > rh) {
      unpadded.resize((size_t)rw * rh);
      for (int y = 0; y < rh; y++)
        std::copy(prob + (size_t)y * pw, prob + (size_t)y * pw + rw, unpadded.begin() + (size_t)y * rw);
      prob = unpadded.data();
    }

    // text pixels, dilated with a 2x2 kernel (a pixel is set if it or its left/upper neighbors are above threshold)
    PIX *bin = pixCreate(rw, rh, 1);
    l_uint32 *bdata = pixGetData(bin);
    const int bwpl = pixGetWpl(bin);
    for (int y = 0; y < rh; y++)
      for (int x = 0; x < rw; x++) {
        bool on = false;
        for (int dy = 0; dy <= 1 && !on; dy++)
          for (int dx = 0; dx <= 1 && !on; dx++) {
            int yy = y - dy, xx = x - dx;
            on = yy >= 0 && xx >= 0 && prob[(size_t)yy * rw + xx] > TEXTDET_THRESH;
          }
        if (on)
          SET_DATA_BIT(bdata + y * bwpl, x);
      }
    PIXA *pixa = NULL; // the regions, each clipped to its bounding box (needed to split tall regions)
    BOXA *boxa = pixConnComp(bin, &pixa, 8);
    pixDestroy(&bin);

    // a region's box in image coordinates (x2, y2 inclusive), from its bounding box in network coordinates
    auto makeWord = [&](int bx, int by, int bw, int bh, OcrWord &word) -> bool {
      // the region's rectangle through the outer pixel centers (like cv2.minAreaRect of the contour)
      const double w = bw - 1, h = bh - 1;
      if (std::min(w, h) < 3)
        return false;
      double sum = 0;
      for (int y = by; y < by + bh; y++)
        for (int x = bx; x < bx + bw; x++)
          sum += prob[(size_t)y * rw + x];
      const double score = sum / ((double)bw * bh);
      if (score < TEXTDET_BOX_THRESH)
        return false;
      const double d = (w * h) * TEXTDET_UNCLIP / (2.0 * (w + h)); // unclip distance
      if (std::min(w, h) + 2 * d < 3 + 2)
        return false;
      auto toX = [&](double v) { return (int)std::min<double>(W - 1, std::max(0.0, std::round(v / rw * W))); };
      auto toY = [&](double v) { return (int)std::min<double>(H - 1, std::max(0.0, std::round(v / rh * H))); };
      word.x1 = toX(bx - d);
      word.y1 = toY(by - d);
      word.x2 = toX(bx + w + d);
      word.y2 = toY(by + h + d);
      if (word.x2 - word.x1 <= 3 || word.y2 - word.y1 <= 3)
        return false;
      word.conf = (float)(100.0 * score);
      word.safe = false;
      word.source = "textdet";
      return true;
    };

    const int n = boxa ? std::min(boxaGetCount(boxa), TEXTDET_MAX_CANDIDATES) : 0;
    for (int i = 0; i < n; i++) {
      l_int32 bx, by, bw, bh;
      boxaGetBoxGeometry(boxa, i, &bx, &by, &bw, &bh);
      OcrWord word;
      if (!makeWord(bx, by, bw, bh, word))
        continue;
      if (SPLIT_TALL && tooTall(word.y1, word.y2, word.x1, word.x2, H)) {
        PIX *comp = pixaGetPix(pixa, i, L_CLONE);
        const bool split = comp && splitLines(prob, rw, comp, bx, by, bw, bh, makeWord, words);
        pixDestroy(&comp);
        if (split)
          continue;
      }
      words.push_back(word);
    }
    boxaDestroy(&boxa);
    pixaDestroy(&pixa);
    return true;
  }

  // Split a tall region (comp: its pixels within its bounding box bx, by, bw, bh) into stacked text lines, see
  // SPLIT_TALL; adds the lines' boxes to words and returns true, or returns false if the region is not stacked lines.
  template <class MakeWord>
  static bool splitLines(const float *prob, int rw, PIX *comp, int bx, int by, int bw, int bh, MakeWord &makeWord,
                         std::vector<OcrWord> &words) {
    const l_uint32 *cdata = pixGetData(comp);
    const int cwpl = pixGetWpl(comp);
    auto in = [&](int x, int y) { return GET_DATA_BIT(cdata + y * cwpl, x) != 0; }; // region coordinates
    auto p = [&](int x, int y) { return prob[(size_t)(by + y) * rw + bx + x]; };
    std::vector<float> rowmax(bh, 0.0f);
    long long count = 0, core = 0;
    for (int y = 0; y < bh; y++)
      for (int x = 0; x < bw; x++)
        if (in(x, y)) {
          count++;
          core += p(x, y) > SPLIT_CORE_PROB;
          rowmax[y] = std::max(rowmax[y], p(x, y));
        }
    if (count == 0 || core < SPLIT_MIN_CORE * count)
      return false;
    std::vector<std::pair<int, int>> lines; // row bands [start, end)
    bool on = false;
    int start = 0;
    for (int y = 0; y < bh; y++) {
      if (!on && rowmax[y] > SPLIT_LINE_ON) {
        on = true;
        start = y;
      } else if (on && rowmax[y] < SPLIT_LINE_OFF) {
        on = false;
        lines.push_back({start, y});
      }
    }
    if (on)
      lines.push_back({start, bh});
    if ((int)lines.size() < SPLIT_MIN_LINES)
      return false;
    std::vector<int> cuts; // the lowest row between two bands
    for (size_t k = 0; k + 1 < lines.size(); k++) {
      int best = lines[k].second;
      for (int y = lines[k].second; y < lines[k + 1].first; y++)
        if (rowmax[y] < rowmax[best])
          best = y;
      cuts.push_back(best);
    }
    for (size_t k = 0; k <= cuts.size(); k++) {
      const int y0 = k == 0 ? 0 : cuts[k - 1] + 1, y1 = k == cuts.size() ? bh : cuts[k];
      int xmin = bw, xmax = -1, ymin = bh, ymax = -1;
      for (int y = y0; y < y1; y++)
        for (int x = 0; x < bw; x++)
          if (in(x, y) && p(x, y) > SPLIT_BOX_PROB) {
            xmin = std::min(xmin, x);
            xmax = std::max(xmax, x);
            ymin = std::min(ymin, y);
            ymax = std::max(ymax, y);
          }
      OcrWord word;
      if (xmax >= 0 && makeWord(bx + xmin, by + ymin, xmax - xmin + 1, ymax - ymin + 1, word)) {
        word.source = "textdet_split";
        words.push_back(word);
      }
    }
    return true;
  }

  Ort::Env env;
  mutable Ort::Session session; // Run() is not const in the C++ API, but thread safe
  std::string inputName, outputName;
};
#else
class TextDetector {
public:
  bool detect(PIX *, std::vector<OcrWord> &) const { return false; }
};
#endif

static TextDetector *TEXTDET = nullptr; // created in main(), shared by all threads

static bool detectorUsesOcr() { return DETECTOR != Detector::TextDet; }
static bool detectorUsesTextDet() { return DETECTOR != Detector::Ocr; }

// Find text with the selected detector(s) (--detector); with "both" the boxes of tesseract and the text detector are
// combined. Returns false if a selected detector is not available or fails.
static bool detectWords(tesseract::TessBaseAPI *api, PIX *pix, std::vector<OcrWord> &words, bool useSafeList) {
  if (detectorUsesOcr() && !runOcr(api, pix, words, useSafeList))
    return false;
  if (detectorUsesTextDet() && (TEXTDET == nullptr || !TEXTDET->detect(pix, words)))
    return false;
  return true;
}

// What to do with overlays (group 60xx), see --overlay
enum class OverlayMode { Remove, Detect, Keep };

static const char *overlayModeName(OverlayMode m) { return m == OverlayMode::Remove ? "remove" : (m == OverlayMode::Detect ? "detect" : "keep"); }

// read a US/SS value (little endian) from the data set, return def if not present
static int readShort(const gdcm::DataSet &ds, const gdcm::Tag &t, int def, int index = 0, bool isSigned = false) {
  if (!ds.FindDataElement(t))
    return def;
  const gdcm::ByteValue *bv = ds.GetDataElement(t).GetByteValue();
  if (!bv || bv->GetLength() < (uint32_t)(2 * (index + 1)))
    return def;
  const unsigned char *p = (const unsigned char *)bv->GetPointer() + 2 * index;
  unsigned short v = (unsigned short)(p[0] | (p[1] << 8));
  return isSigned ? (int)(short)v : (int)v;
}

// read an IS value from the data set, return def if not present
static int readIS(const gdcm::DataSet &ds, const gdcm::Tag &t, int def) {
  if (!ds.FindDataElement(t))
    return def;
  const gdcm::ByteValue *bv = ds.GetDataElement(t).GetByteValue();
  if (!bv || bv->GetLength() == 0)
    return def;
  std::string s(bv->GetPointer(), bv->GetLength());
  int v = atoi(trim(s).c_str());
  return v > 0 ? v : def;
}

// Process all overlays of the image (groups 0x6000-0x601E, separate Overlay Data or embedded in unused bits of the
// pixel data). All overlay frames are handled.
//   Remove: delete the overlay (all elements of the group, and the overlay bits in the pixel data if embedded)
//   Detect: run the text detection on each overlay frame and clear the overlay bits inside the detected boxes
//   Keep:   leave the overlay as it is (only reported)
// With detectonly nothing is changed. Returns one report entry per overlay; sets ocrError if tesseract failed.
//
// GDCM notes: GDCM moves embedded overlay bits out of the decoded pixel buffer into its own Overlay objects, and
// gdcm::ImageWriter writes overlays from these objects (only the first overlay frame). Therefore the overlays are read
// from the data set here (embedded ones from the raw Pixel Data), the data set elements are changed directly, and the
// caller removes all overlays from the Pixmap before writing. Embedded overlays that are kept are returned in
// embeddedRestore and must be written back into the pixel buffer after the text detection on the image.
struct EmbeddedOverlay {
  int bitPosition;
  std::vector<unsigned char> bits; // one byte per pixel, all frames
};
static json processOverlays(tesseract::TessBaseAPI *api, gdcm::DataSet &ds, const gdcm::Image &gimage, char *buffer,
                            size_t bufferLength, OverlayMode mode, bool detectonly, bool useSafeList, const std::string &debugdir,
                            const std::string &name, bool &ocrError, std::vector<EmbeddedOverlay> &embeddedRestore) {
  json result = json::array();
  const gdcm::PixelFormat &pf = gimage.GetPixelFormat();
  const int imageRows = gimage.GetDimension(1);
  const int imageCols = gimage.GetDimension(0);
  const int imageFrames = (gimage.GetNumberOfDimensions() == 3) ? gimage.GetDimension(2) : 1;

  for (unsigned short g = 0x6000; g <= 0x601E; g += 2) {
    const bool separate = ds.FindDataElement(gdcm::Tag(g, 0x3000));
    if (!separate && !ds.FindDataElement(gdcm::Tag(g, 0x0010)))
      continue;

    json ov;
    char groupString[8];
    snprintf(groupString, sizeof(groupString), "%04X", g);
    ov["group"] = groupString;
    int rows = readShort(ds, gdcm::Tag(g, 0x0010), 0);
    int cols = readShort(ds, gdcm::Tag(g, 0x0011), 0);
    int originRow = readShort(ds, gdcm::Tag(g, 0x0050), 1, 0, true);
    int originCol = readShort(ds, gdcm::Tag(g, 0x0050), 1, 1, true);
    int bitPosition = readShort(ds, gdcm::Tag(g, 0x0102), 0);
    int frames = readIS(ds, gdcm::Tag(g, 0x0015), 1); // Number of Frames in Overlay
    bool embedded = !separate;
    if (embedded) {
      // overlay in the unused bits of the pixel data (retired, but still found in older data)
      rows = imageRows;
      cols = imageCols;
      frames = imageFrames;
    }
    ov["embedded"] = embedded;
    ov["type"] = ds.FindDataElement(gdcm::Tag(g, 0x0040)) && ds.GetDataElement(gdcm::Tag(g, 0x0040)).GetByteValue()
                     ? trim(std::string(ds.GetDataElement(gdcm::Tag(g, 0x0040)).GetByteValue()->GetPointer(),
                                        ds.GetDataElement(gdcm::Tag(g, 0x0040)).GetByteValue()->GetLength()))
                     : std::string("");
    ov["rows"] = rows;
    ov["columns"] = cols;
    ov["frames"] = frames;
    ov["origin"] = {originRow, originCol};
    if (embedded)
      ov["bit_position"] = bitPosition;

    // unpack the overlay bits into one byte per pixel (all frames)
    const size_t frameSize = (size_t)rows * cols;
    std::vector<unsigned char> bits;
    std::vector<char> packed;
    bool usable = rows > 0 && cols > 0;
    if (usable && separate) {
      const gdcm::ByteValue *bv = ds.GetDataElement(gdcm::Tag(g, 0x3000)).GetByteValue();
      if (!bv) {
        usable = false;
      } else {
        packed.assign(bv->GetPointer(), bv->GetPointer() + bv->GetLength());
        size_t available = packed.size() * 8 / frameSize;
        if ((size_t)frames > available)
          frames = (int)available;
        bits.resize(frameSize * frames);
        for (size_t i = 0; i < bits.size(); i++)
          bits[i] = (packed[i / 8] >> (i % 8)) & 1;
      }
    } else if (usable && embedded) {
      // the raw (uncompressed) Pixel Data still contains the overlay bits
      const gdcm::ByteValue *pbv =
          ds.FindDataElement(gdcm::Tag(0x7fe0, 0x0010)) ? ds.GetDataElement(gdcm::Tag(0x7fe0, 0x0010)).GetByteValue() : NULL;
      if (pf.GetBitsAllocated() != 16 || bitPosition < 1 || bitPosition > 15 || bufferLength < frameSize * frames * 2 || !pbv ||
          pbv->GetLength() < frameSize * frames * 2) {
        usable = false;
      } else {
        const unsigned char *raw = (const unsigned char *)pbv->GetPointer();
        bits.resize(frameSize * frames);
        for (size_t i = 0; i < bits.size(); i++) {
          unsigned short v = (unsigned short)(raw[2 * i] | (raw[2 * i + 1] << 8)); // little endian
          bits[i] = (v >> bitPosition) & 1;
        }
      }
    }
    if (!usable) {
      fprintf(stderr, "Warning: overlay %s could not be read, it will be removed unless --overlay keep is used\n", groupString);
    }
    size_t setBefore = 0;
    for (auto b : bits)
      setBefore += b;
    ov["set_pixels"] = setBefore;

    if (mode == OverlayMode::Keep) {
      ov["action"] = "keep";
      if (embedded && usable && !detectonly)
        embeddedRestore.push_back({bitPosition, bits});
    } else if (mode == OverlayMode::Remove || !usable) {
      ov["action"] = "remove";
      if (!detectonly) {
        if (embedded && usable) {
          unsigned short *buffer16 = (unsigned short *)buffer;
          for (size_t i = 0; i < frameSize * frames; i++)
            buffer16[i] &= (unsigned short)~(1u << bitPosition);
        }
        std::vector<gdcm::Tag> tags;
        for (gdcm::DataSet::ConstIterator it = ds.Begin(); it != ds.End(); ++it)
          if (it->GetTag().GetGroup() == g)
            tags.push_back(it->GetTag());
        for (auto &t : tags)
          ds.Remove(t);
      }
    } else { // Detect
      ov["action"] = "detect";
      json boxes = json::array();
      for (int f = 0; f < frames; f++) {
        // dark text on white background for OCR
        PIX *pix = pixCreate(cols, rows, 32);
        for (int y = 0; y < rows; y++) {
          for (int x = 0; x < cols; x++) {
            l_uint32 val;
            l_int32 v = bits[f * frameSize + (size_t)y * cols + x] ? 0 : 255;
            composeRGBPixel(v, v, v, &val);
            pixSetPixel(pix, x, y, val);
          }
        }
        std::vector<OcrWord> words;
        if (!(useSafeList ? runOcr(api, pix, words, true) : detectWords(api, pix, words, false))) {
          ocrError = true;
          pixDestroy(&pix);
          break;
        }
        json frameBoxes = json::array();
        for (auto &w : words) {
          json b;
          b["frame"] = f;
          b["text"] = w.text;
          b["confidence"] = w.conf;
          b["source"] = w.source;
          b["box"] = {w.x1, w.y1, w.x2, w.y2}; // in overlay coordinates, the overlay starts at "origin" (1-based) in the image
          addOcrDetails(b, w);
          const std::string action = w.safe ? "skip_safelist" : confidenceAction(w);
          b["action"] = action;
          printf("overlay %s frame %d %s: '%s'; \tconf: %.2f; BoundingBox: %d,%d,%d,%d;\n", groupString, f, action == "mask" ? "word" : "skip-word",
                 w.text.c_str(), w.conf, w.x1, w.y1, w.x2, w.y2);
          if (action == "mask") {
            for (int y = std::max(0, w.y1); y < std::min(rows, w.y2); y++)
              for (int x = std::max(0, w.x1); x < std::min(cols, w.x2); x++)
                bits[f * frameSize + (size_t)y * cols + x] = 0;
          }
          boxes.push_back(b);
          frameBoxes.push_back(b);
        }
        if (debugdir != "")
          writeDebugImages(debugdir, name + "_overlay" + groupString + "_frame" + std::to_string(f), pix, frameBoxes);
        pixDestroy(&pix);
      }
      ov["boxes"] = boxes;
      if (!detectonly) {
        if (separate) {
          // pack the bits again, keep the original length (padding)
          std::fill(packed.begin(), packed.end(), 0);
          for (size_t i = 0; i < bits.size(); i++)
            if (bits[i])
              packed[i / 8] |= (char)(1 << (i % 8));
          gdcm::DataElement de = ds.GetDataElement(gdcm::Tag(g, 0x3000));
          de.SetByteValue(&packed[0], (uint32_t)packed.size());
          ds.Replace(de);
        } else {
          embeddedRestore.push_back({bitPosition, bits});
        }
      }
    }
    size_t setAfter = 0;
    for (auto b : bits)
      setAfter += b;
    if (mode == OverlayMode::Detect)
      ov["set_pixels_after"] = setAfter;
    result.push_back(ov);
  }
  return result;
}

// Save the image given to the text detection, and a copy with the detected boxes drawn in
// (red: masked, green: kept because of the safe list, yellow: not masked, too large or the format is unsupported).
static void writeDebugImages(const std::string &debugdir, const std::string &name, PIX *pixs, const json &boxes) {
  std::string fn = debugdir + "/" + name + ".png";
  if (pixWrite(fn.c_str(), pixs, IFF_PNG) != 0)
    fprintf(stderr, "Warning: could not write debug image %s\n", fn.c_str());
  PIX *dbg = pixCopy(NULL, pixs);
  for (auto &b : boxes) {
    int x1 = b["box"][0], y1 = b["box"][1], x2 = b["box"][2], y2 = b["box"][3];
    BOX *box = boxCreate(x1, y1, std::max(1, x2 - x1), std::max(1, y2 - y1));
    std::string action = b["action"];
    if (action == "mask")
      pixRenderBoxArb(dbg, box, 2, 255, 0, 0);
    else if (action == "skip_safelist")
      pixRenderBoxArb(dbg, box, 2, 0, 255, 0);
    else
      pixRenderBoxArb(dbg, box, 2, 255, 255, 0);
    boxDestroy(&box);
  }
  fn = debugdir + "/" + name + "_boxes.png";
  if (pixWrite(fn.c_str(), dbg, IFF_PNG) != 0)
    fprintf(stderr, "Warning: could not write debug image %s\n", fn.c_str());
  pixDestroy(&dbg);
}

// Text detection and masking of the image (not the overlays). Fills entry["boxes"] etc.; returns false on OCR errors.
static bool detectAndMask(tesseract::TessBaseAPI *api, threadparams *params, const gdcm::Image &work, char *buffer, json &entry,
                          const std::string &debugName) {
  const int WIDTH = work.GetDimension(0);
  const int HEIGHT = work.GetDimension(1);
  json boxes = json::array();

  if (params->preprocessing == Preprocessing::Legacy) {
    // the original version: first frame only
    Conversion conv = convertToPix(work, buffer, WIDTH, HEIGHT);
    entry["conversion"] = conv.branch;
    entry["converted_range"] = {conv.minval, conv.maxval};
    entry["frames_processed"] = 1;
    std::vector<OcrWord> words;
    if (!runOcr(api, conv.pix, words, true)) {
      pixDestroy(&conv.pix);
      return false;
    }
    for (auto &w : words) {
      json b;
      b["frame"] = 0;
      b["text"] = w.text;
      b["confidence"] = w.conf;
      b["box"] = {w.x1, w.y1, w.x2, w.y2};
      b["mask_box"] = {w.x1, w.y1, w.x2, w.y2};
      addOcrDetails(b, w);
      if (w.safe)
        b["action"] = "skip_safelist";
      else if (std::string(confidenceAction(w)) != "mask")
        b["action"] = confidenceAction(w);
      else
        b["action"] = maskBox(work, buffer, WIDTH, w.x1, w.y1, w.x2, w.y2, params->detectonly) ? "mask" : "unsupported_format";
      boxes.push_back(b);
    }
    if (params->debugdir != "")
      writeDebugImages(params->debugdir, debugName, conv.pix, boxes);
    pixDestroy(&conv.pix);
    entry["boxes"] = boxes;
    return true;
  }

  // fixed preprocessing: every frame
  PixelLayout L = PixelLayout::from(work);
  json conversions = json::array();
  std::string branch;
  int omin = 255, omax = 0;
  for (int f = 0; f < L.frames; f++) {
    Conversion conv = convertFrameFixed(L, buffer, f);
    branch = conv.branch;
    if (conv.branch == "unsupported") { // same for all frames
      pixDestroy(&conv.pix);
      break;
    }
    omin = std::min(omin, conv.minval);
    omax = std::max(omax, conv.maxval);
    long long mn = 0, mx = 0;
    if (L.isGray())
      frameRange(L, buffer, f, mn, mx);
    const long long grayBlack = (L.pi == "MONOCHROME1") ? mx : mn;
    std::vector<OcrWord> words;
    if (!detectWords(api, conv.pix, words, false)) {
      pixDestroy(&conv.pix);
      return false;
    }
    json frameBoxes = json::array();
    for (auto &w : words) {
      int pad = maskPadding(w.x1, w.y1, w.x2, w.y2);
      int m[4] = {std::max(0, w.x1 - pad), std::max(0, w.y1 - pad), std::min(L.W, w.x2 + pad + 1), std::min(L.H, w.y2 + pad + 1)};
      json b;
      b["frame"] = f;
      b["text"] = w.text;
      b["confidence"] = w.conf;
      b["source"] = w.source;
      b["box"] = {w.x1, w.y1, w.x2, w.y2};
      b["mask_box"] = {m[0], m[1], m[2], m[3]}; // masked region, x2/y2 exclusive
      addOcrDetails(b, w);
      if (w.safe)
        b["action"] = "skip_safelist";
      else if (tooTall(w.y1, w.y2, w.x1, w.x2, L.H))
        b["action"] = "skip_too_large";
      else if (std::string(confidenceAction(w)) != "mask")
        b["action"] = confidenceAction(w);
      else
        b["action"] = maskBoxFixed(L, buffer, f, m[0], m[1], m[2], m[3], grayBlack, params->detectonly) ? "mask" : "unsupported_format";
      boxes.push_back(b);
      frameBoxes.push_back(b);
    }
    if (params->debugdir != "")
      writeDebugImages(params->debugdir, L.frames > 1 ? debugName + "_frame" + std::to_string(f) : debugName, conv.pix, frameBoxes);
    pixDestroy(&conv.pix);
  }
  entry["conversion"] = branch;
  entry["converted_range"] = {branch == "unsupported" ? 0 : omin, branch == "unsupported" ? 0 : omax};
  entry["frames_processed"] = branch == "unsupported" ? 0 : L.frames;
  entry["boxes"] = boxes;
  return true;
}

void *ReadFilesThread(void *voidparams) {
  threadparams *params = static_cast<threadparams *>(voidparams);
  // one OCR engine per thread, reused for all images and frames (not needed for --detector textdet with fixed preprocessing)
  const bool needOcr = params->preprocessing == Preprocessing::Legacy || detectorUsesOcr();
  tesseract::TessBaseAPI *api = needOcr ? createOcr() : NULL;

  while (true) {
    const size_t file = params->next->fetch_add(1);
    if (file >= params->nfiles)
      break;
    const char *filename = params->filenames[file];
    const auto start = std::chrono::steady_clock::now();
    json entry;
    entry["file"] = filename;
    auto finish = [&](const char *status) {
      entry["status"] = status;
      entry["seconds"] = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
      params->results.push_back(entry);
    };

    gdcm::ImageReader reader;
    reader.SetFileName(filename);
    bool readOk = false;
    try {
      readOk = reader.Read();
    } catch (...) {
      readOk = false;
    }
    if (!readOk) {
      // not a DICOM file, or a DICOM file without image data (DICOMDIR, structured report, ...)
      std::cerr << "Failed to read: \"" << filename << "\" in thread " << params->thread << ", skipped" << std::endl;
      finish("read_error");
      continue;
    }

    gdcm::File &fileToAnon = reader.GetFile();
    gdcm::StringFilter sf;
    sf.SetFile(fileToAnon);

    std::string seriesdirname = trim(sf.ToString(gdcm::Tag(0x0020, 0x000E))); // Series Instance UID, always store by series
    std::string filenamestring = trim(sf.ToString(gdcm::Tag(0x0008, 0x0018))); // SOP Instance UID

    int HEIGHT = atoi(sf.ToString(gdcm::Tag(0x0028, 0x0010)).c_str());
    int WIDTH = atoi(sf.ToString(gdcm::Tag(0x0028, 0x0011)).c_str());
    // the image that is processed and written (its icon image is rewritten before writing, see below)
    gdcm::Image work = reader.GetImage();
    const gdcm::PixelFormat &pf = work.GetPixelFormat();

    entry["sop_instance_uid"] = filenamestring;
    entry["series_instance_uid"] = seriesdirname;
    entry["study_instance_uid"] = trim(sf.ToString(gdcm::Tag(0x0020, 0x000D)));
    // only for --storemapping (as in the original program), removed from the report
    entry["_series_description"] = trim(sf.ToString(gdcm::Tag(0x0008, 0x103E)));
    entry["_study_description"] = trim(sf.ToString(gdcm::Tag(0x0008, 0x1030)));
    // icon image (0088,0200): rewritten from the masked image when the file is written, so it cannot show the text
    const bool hadIcon = fileToAnon.GetDataSet().FindDataElement(gdcm::Tag(0x0088, 0x0200)) || !reader.GetImage().GetIconImage().IsEmpty();
    entry["icon"] = hadIcon ? "present" : "none";
    entry["modality"] = trim(sf.ToString(gdcm::Tag(0x0008, 0x0060)));
    entry["image_type"] = trim(sf.ToString(gdcm::Tag(0x0008, 0x0008)));
    entry["manufacturer"] = trim(sf.ToString(gdcm::Tag(0x0008, 0x0070)));
    entry["burned_in_annotation"] = trim(sf.ToString(gdcm::Tag(0x0028, 0x0301)));
    entry["transfer_syntax"] = gdcm::TransferSyntax::GetTSString(work.GetTransferSyntax());
    entry["photometric_interpretation_header"] = trim(sf.ToString(gdcm::Tag(0x0028, 0x0004)));
    entry["photometric_interpretation_gdcm"] = gdcm::PhotometricInterpretation::GetPIString(work.GetPhotometricInterpretation());
    entry["rows"] = HEIGHT;
    entry["columns"] = WIDTH;
    entry["frames"] = (work.GetNumberOfDimensions() == 3) ? work.GetDimension(2) : 1;
    entry["samples_per_pixel"] = pf.GetSamplesPerPixel();
    entry["bits_allocated"] = pf.GetBitsAllocated();
    entry["bits_stored"] = pf.GetBitsStored();
    entry["high_bit"] = pf.GetHighBit();
    entry["pixel_representation"] = pf.GetPixelRepresentation();
    entry["planar_configuration"] = work.GetPlanarConfiguration();
    entry["scalar_type"] = pf.GetScalarTypeAsString();
    entry["preprocessing"] = params->preprocessing == Preprocessing::Legacy ? "legacy" : "fixed";

    if (params->preprocessing == Preprocessing::Fixed) {
      // work on uncompressed data: the masked pixel data is written uncompressed (Explicit VR Little Endian)
      if (work.GetTransferSyntax().IsEncapsulated()) {
        gdcm::ImageChangeTransferSyntax change;
        change.SetTransferSyntax(gdcm::TransferSyntax::ExplicitVRLittleEndian);
        // GDCM filters keep their input in a SmartPointer: give them a heap copy that a SmartPointer owns
        // (a stack object would be deleted by the filter)
        gdcm::SmartPointer<gdcm::Image> input = new gdcm::Image(work);
        change.SetInput(*input);
        bool ok = false;
        try {
          ok = change.Change();
        } catch (...) {
          ok = false;
        }
        if (!ok) {
          fprintf(stderr, "Could not decompress \"%s\", skipped\n", filename);
          finish("decode_error");
          continue;
        }
        work = change.GetOutput();
        entry["decompressed"] = true;
      }
      // palette color: apply the lookup table, the written image is RGB
      if (work.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::PALETTE_COLOR) {
        gdcm::ImageApplyLookupTable lut;
        gdcm::SmartPointer<gdcm::Image> input = new gdcm::Image(work);
        lut.SetInput(*input);
        if (lut.Apply()) {
          work = lut.GetOutput();
          entry["palette_applied"] = true;
        }
      }
      // JPEG 2000 decoders return RGB values; YBR_RCT/YBR_ICT are only valid for compressed data
      if (!work.GetTransferSyntax().IsEncapsulated() &&
          (work.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::YBR_RCT ||
           work.GetPhotometricInterpretation() == gdcm::PhotometricInterpretation::YBR_ICT))
        work.SetPhotometricInterpretation(gdcm::PhotometricInterpretation::RGB);
      entry["photometric_interpretation_processed"] = trim(gdcm::PhotometricInterpretation::GetPIString(work.GetPhotometricInterpretation()));
      entry["planar_configuration_processed"] = work.GetPlanarConfiguration();
    }

    std::vector<char> vbuffer;
    vbuffer.resize(work.GetBufferLength());
    char *buffer = vbuffer.size() ? &vbuffer[0] : NULL;
    if (!buffer || !work.GetBuffer(buffer)) {
      fprintf(stderr, "Could not get buffer for image data in \"%s\", skipped\n", filename);
      finish("decode_error");
      continue;
    }
    const size_t length = vbuffer.size();

    std::string debugName = safeFileName(filenamestring != "" ? filenamestring : std::to_string(params->thread) + "_" + std::to_string(file));

    // overlays: removed, checked for text, or kept (--overlay). Done before the conversion, so that
    // overlay bits removed from the pixel data are not seen by the text detection on the image.
    bool ocrError = needOcr && api == NULL;
    std::vector<EmbeddedOverlay> embeddedRestore;
    entry["overlay_mode"] = overlayModeName((OverlayMode)params->overlayMode);
    if (!ocrError)
      entry["overlays"] = processOverlays(api, fileToAnon.GetDataSet(), work, buffer, length, (OverlayMode)params->overlayMode,
                                          params->detectonly, params->preprocessing == Preprocessing::Legacy, params->debugdir,
                                          debugName, ocrError, embeddedRestore);
    if (ocrError || !detectAndMask(api, params, work, buffer, entry, debugName)) {
      finish("ocr_init_error");
      continue;
    }
    fprintf(stdout, "[%d] %s: conversion %s, %d boxes\n", params->thread, filename, entry["conversion"].get<std::string>().c_str(),
            (int)entry["boxes"].size());

    if (params->detectonly) {
      finish("ok");
      continue;
    }

    // embedded overlays that are kept go back into the unused bits of the pixel data (after the masking of the image,
    // so "keep" really keeps them); the overlay copies GDCM holds are dropped, so that the writer does not replace the
    // overlay elements of the data set (it would write only the first overlay frame)
    for (auto &eo : embeddedRestore) {
      unsigned short *buffer16 = (unsigned short *)buffer;
      for (size_t i = 0; i < eo.bits.size() && i * 2 + 1 < length; i++)
        buffer16[i] = (unsigned short)((buffer16[i] & ~(1u << eo.bitPosition)) | ((unsigned)eo.bits[i] << eo.bitPosition));
    }
    while (work.GetNumberOfOverlays() > 0)
      work.RemoveOverlay(0);

    // we need to set the pixel data again that we write, in fileToAnon  (good example
    // https://github.com/malaterre/GDCM/blob/master/Applications/Cxx/gdcmimg.cxx)
    gdcm::DataElement pixeldata(gdcm::Tag(0x7fe0, 0x0010));
    pixeldata.SetByteValue(buffer, (uint32_t)length);
    work.SetDataElement(pixeldata);

    // ok save the file again
    if (filenamestring == "") {
      fprintf(stderr, "Error: cannot read image instance uid from %s\n", filename);
      gdcm::UIDGenerator gen;
      filenamestring = gen.Generate();
      fprintf(stderr, "Created a random image instance uid: %s\n", filenamestring.c_str());
    }
    // always store results by series directory, use the series instance uid as a directory name
    std::string dn = params->outputdir + "/" + seriesdirname;
    struct stat st;
    if (!(stat(dn.c_str(), &st) == 0)) {
      mkdir(dn.c_str(), 0777); // readable by all (with the container's umask 0000, as in the original program)
    }
    std::string fn = params->outputdir + "/" + seriesdirname + "/" + filenamestring + ".dcm";

    fprintf(stdout, "[%d] write to file: %s\n", params->thread, fn.c_str());
    entry["output"] = fn;

    // the writer keeps the image in a SmartPointer: give it a heap copy (declared before the writer, so it outlives it)
    gdcm::SmartPointer<gdcm::Image> outImage = new gdcm::Image(work);

    // icon image: an icon of the original image would still show the burned-in text. It is replaced by a 64 x 64 icon
    // of the masked image (as in the original program), or removed if that is not possible (color images, constant
    // images, errors). Files without an icon get none.
    fileToAnon.GetDataSet().Remove(gdcm::Tag(0x0088, 0x0200));
    gdcm::SmartPointer<gdcm::IconImage> noIcon = new gdcm::IconImage; // SetIconImage keeps a SmartPointer to its argument
    outImage->SetIconImage(*noIcon);
    if (hadIcon) {
      std::string iconStatus = "removed";
      PixelLayout IL = PixelLayout::from(*outImage);
      long long imn = 0, imx = 0;
      const bool gray = IL.isGray() && IL.supported() && length >= IL.bufferSize();
      if (gray)
        frameRange(IL, buffer, 0, imn, imx);
      if (gray && imx > imn) {
        gdcm::IconImageGenerator iig;
        iig.AutoPixelMinMax(true);
        iig.SetPixmap(*outImage);
        const unsigned int idims[2] = {64, 64};
        iig.SetOutputDimensions(idims);
        bool generated = false;
        try {
          generated = iig.Generate();
        } catch (...) {
          generated = false;
        }
        if (generated && !iig.GetIconImage().IsEmpty()) {
          outImage->SetIconImage(iig.GetIconImage()); // the generator's icon is reference counted, it outlives iig
          iconStatus = "regenerated";
        }
      }
      entry["icon"] = iconStatus;
    }
    gdcm::ImageWriter writer;
    writer.SetFile(fileToAnon);
    writer.SetImage(*outImage);
    writer.SetFileName(fn.c_str());
    const char *status = "ok";
    try {
      if (!writer.Write()) {
        fprintf(stderr, "Error [#file: %d, thread: %d] writing file \"%s\" to \"%s\".\n", (int)file, params->thread, filename, fn.c_str());
        status = "write_error";
      }
    } catch (const std::exception &ex) {
      std::cout << "Caught exception \"" << ex.what() << "\"\n";
      status = "write_error";
    }
    finish(status);
  }
  if (api) {
    api->End();
    delete api;
  }
  return voidparams;
}

// process all files with numthreads threads (shared work queue), returns one report entry per file, sorted by file
json ReadFiles(size_t nfiles, const char *filenames[], const std::string &outputdir, const std::string &debugdir, bool detectonly,
               OverlayMode overlayMode, Preprocessing preprocessing, int numthreads) {
  if (numthreads < 1)
    numthreads = 1;
  if ((size_t)numthreads > nfiles)
    numthreads = (int)std::max<size_t>(1, nfiles);

  const unsigned int nthreads = numthreads;
  std::atomic<size_t> next(0);
  std::vector<threadparams> params(nthreads);
  std::vector<pthread_t> pthread(nthreads);
  for (unsigned int thread = 0; thread < nthreads; ++thread) {
    params[thread].filenames = filenames;
    params[thread].nfiles = nfiles;
    params[thread].next = &next;
    params[thread].outputdir = outputdir;
    params[thread].debugdir = debugdir;
    params[thread].detectonly = detectonly;
    params[thread].overlayMode = (int)overlayMode;
    params[thread].preprocessing = preprocessing;
    params[thread].thread = thread;
    params[thread].results = json::array();
    int res = pthread_create(&pthread[thread], NULL, ReadFilesThread, &params[thread]);
    if (res) {
      std::cerr << "Unable to start a new thread, pthread returned: " << res << std::endl;
      exit(-1);
    }
  }

  std::vector<json> all;
  for (unsigned int thread = 0; thread < nthreads; thread++) {
    pthread_join(pthread[thread], NULL);
    for (auto &e : params[thread].results)
      all.push_back(e);
  }
  std::sort(all.begin(), all.end(), [](const json &a, const json &b) { return a["file"].get<std::string>() < b["file"].get<std::string>(); });
  json results = json::array();
  for (auto &e : all)
    results.push_back(e);
  return results;
}

struct Arg : public option::Arg {
  static option::ArgStatus Required(const option::Option &option, bool) { return option.arg == 0 ? option::ARG_ILLEGAL : option::ARG_OK; }
  static option::ArgStatus Empty(const option::Option &option, bool) { return (option.arg == 0 || option.arg[0] == 0) ? option::ARG_OK : option::ARG_IGNORE; }
};

enum optionIndex { UNKNOWN, HELP, INPUT, OUTPUT, NUMTHREADS, DETECTONLY, REPORT, DEBUGDIR, OVERLAY, PREPROCESSING, OEM, DETECTOROPT, MODEL, MAXHEIGHT, SPLITTALL, PADINPUT, BOXTHRESH, CONFIDENCE, STOREMAPPING };
const option::Descriptor usage[] = {
    {UNKNOWN, 0, "", "", option::Arg::None,
     "USAGE: rewritepixel [options]\n\n"
     "Options:"},
    {HELP, 0, "", "help", Arg::None,
     "  --help  \tRewrite DICOM images to remove text. Read DICOM image series and write "
     "out an anonymized version of the image data."},
    {INPUT, 0, "i", "input", Arg::Required, "  --input, -i  \tInput directory or file."},
    {OUTPUT, 0, "o", "output", Arg::Required, "  --output, -o  \tOutput directory (not needed with --detect-only)."},
    {NUMTHREADS, 0, "t", "numthreads", Arg::Required, "  --numthreads, -t  \tHow many threads should be used (default 4)."},
    {CONFIDENCE, 0, "c", "confidence", Arg::Required,
     "  --confidence, -c  \tConfidence threshold (0..100): boxes with a lower confidence are not masked and are reported with "
     "the action \"skip_low_confidence\" (default 0: mask every box). Tesseract: the word confidence. Text detector: the "
     "mean text probability over the box x 100, at least 100 x --box-thresh (20) for every box, so values up to that "
     "change nothing."},
    {STOREMAPPING, 0, "m", "storemapping", Arg::Required,
     "  --storemapping, -m  \tStore the detected boxes (text, confidence, bounding box, UIDs, descriptions, file) as a JSON "
     "file, one entry per box with the key <SOPInstanceUID>_<number> (format of the original program)."},
    {DETECTONLY, 0, "", "detect-only", Arg::None, "  --detect-only  \tOnly detect text, do not change or write any DICOM files."},
    {REPORT, 0, "r", "report", Arg::Required,
     "  --report, -r  \tWrite a JSON report with the image properties and all detected boxes (text, confidence, action)."},
    {DEBUGDIR, 0, "", "debug-dir", Arg::Required,
     "  --debug-dir  \tWrite the image given to the OCR engine as PNG, and a copy with the detected boxes drawn in."},
    {OVERLAY, 0, "", "overlay", Arg::Required,
     "  --overlay  \tWhat to do with overlays (group 60xx, separate or embedded in the pixel data, all frames): "
     "\"remove\" deletes every overlay (default), \"detect\" runs the text detection on each overlay and clears the "
     "overlay bits inside detected text, \"keep\" leaves overlays unchanged."},
    {PREPROCESSING, 0, "", "preprocessing", Arg::Required,
     "  --preprocessing  \tHow the pixel data is prepared for the text detection: \"fixed\" (default) processes all frames, "
     "scales each frame from its minimum to its maximum, supports MONOCHROME1, RGB (both planar configurations), YBR_FULL, "
     "PALETTE COLOR and compressed data (written uncompressed), and masks padded boxes with the displayed black; "
     "\"legacy\" is the original version (first frame only, MONOCHROME2 and RGB only), kept for comparisons."},
    {OEM, 0, "", "oem", Arg::Required,
     "  --oem  \tTesseract engine mode: 0 legacy, 1 LSTM, 2 legacy and LSTM, 3 default (depends on the language data). "
     "The language data is read from TESSDATA_PREFIX (default: the data installed with tesseract)."},
    {DETECTOROPT, 0, "", "detector", Arg::Required,
     "  --detector  \tHow text is found (with --preprocessing fixed): \"textdet\" (default if built with ONNX Runtime) a "
     "text detection network (finds text regions, does not read them), \"ocr\" tesseract (default otherwise, and always "
     "with --preprocessing legacy), \"both\" the combined boxes of both."},
    {MODEL, 0, "", "detector-model", Arg::Required,
     "  --detector-model  \tONNX model of the text detector (default /usr/local/share/rewritepixel/textdet_finetuned.onnx; the PaddleOCR base model is ppocrv4_det.onnx)."},
    {MAXHEIGHT, 0, "", "max-text-height", Arg::Required,
     "  --max-text-height  \tBoxes taller than this fraction of the image height are not masked and are reported with the "
     "action \"skip_too_large\" (default 0: no limit, mask all boxes; with --preprocessing fixed). Boxes at least 3 times "
     "as tall as wide (vertical text lines) are masked."},
    {SPLITTALL, 0, "", "split-tall-regions", Arg::Required,
     "  --split-tall-regions  \t\"on\" (default): a text detector region taller than --max-text-height that is made of "
     "stacked text lines is split into the lines, which are masked (reported with the source \"textdet_split\"); "
     "\"off\": such regions are skipped like other tall regions."},
    {PADINPUT, 0, "", "pad-input", Arg::Required,
     "  --pad-input  \tText detector inputs smaller than 640 pixels in width or height are padded at the right and bottom "
     "to 640: with the \"mean\" of the image per color channel (default), with \"black\", or not (\"none\")."},
    {BOXTHRESH, 0, "", "box-thresh", Arg::Required,
     "  --box-thresh  \tText detector: a region is masked if the mean text probability over its bounding box is at "
     "least this value (default 0.2; lower finds more text and masks more non-text)."},
    {UNKNOWN, 0, "", "", Arg::None,
     "\nExamples:\n"
     "  rewritepixel --input directory --output directory\n"
     "  rewritepixel --input directory --detect-only --report report.json --debug-dir debug\n"
     "  rewritepixel --input directory --output directory --overlay detect\n"
     "  rewritepixel --help\n"},
    {0, 0, 0, 0, 0, 0}};

// get all files in all sub-directories (appended to files)
// (the previous version passed the list into the recursion by value and appended the result again, so files in
// nested directories were listed and processed many times)
// Symbolic links are followed: links to files are listed (by their link path), links to directories are searched;
// every directory is searched once (by its real path), so link loops end.
void listFiles(const std::string &path, std::vector<std::string> &files, std::set<std::string> &visited) {
  char real[PATH_MAX];
  if (realpath(path.c_str(), real) != NULL && !visited.insert(real).second)
    return; // already searched (a link loop or two links to the same directory)
  if (auto dir = opendir(path.c_str())) {
    while (auto f = readdir(dir)) {
      // check for '.' and '..', but allow other names that start with a dot
      if (((strlen(f->d_name) == 1) && (f->d_name[0] == '.')) || ((strlen(f->d_name) == 2) && (f->d_name[0] == '.') && (f->d_name[1] == '.')))
        continue;
      std::string p = (path.size() > 0 && path.back() == '/') ? path + f->d_name : path + "/" + f->d_name;
      unsigned char type = f->d_type;
      if (type == DT_UNKNOWN || type == DT_LNK) { // some file systems do not report the type; links: their target
        struct stat st;
        type = DT_UNKNOWN;
        if (stat(p.c_str(), &st) == 0)
          type = S_ISDIR(st.st_mode) ? DT_DIR : (S_ISREG(st.st_mode) ? DT_REG : DT_UNKNOWN);
      }
      if (type == DT_DIR)
        listFiles(p, files, visited);
      else if (type == DT_REG)
        files.push_back(p);
    }
    closedir(dir);
  }
}

int main(int argc, char *argv[]) {

  argc -= (argc > 0);
  argv += (argc > 0); // skip program name argv[0] if present

  option::Stats stats(usage, argc, argv);
  std::vector<option::Option> options(stats.options_max);
  std::vector<option::Option> buffer(stats.buffer_max);
  option::Parser parse(usage, argc, argv, &options[0], &buffer[0]);

  if (parse.error())
    return 1;

  if (options[HELP] || argc == 0) {
    option::printUsage(std::cout, usage);
    return 0;
  }

  for (option::Option *opt = options[UNKNOWN]; opt; opt = opt->next())
    std::cout << "Unknown option: " << std::string(opt->name, opt->namelen) << "\n";

  std::string input;
  std::string output;
  std::string report;
  std::string debugdir;
  bool detectonly = false;
  OverlayMode overlayMode = OverlayMode::Remove;
  Preprocessing preprocessing = Preprocessing::Fixed;
  int numthreads = 4;
  std::string storemapping;
  for (int i = 0; i < parse.optionsCount(); ++i) {
    option::Option &opt = buffer[i];
    switch (opt.index()) {
      case INPUT:
        fprintf(stdout, "--input '%s'\n", opt.arg);
        input = opt.arg;
        break;
      case OUTPUT:
        fprintf(stdout, "--output '%s'\n", opt.arg);
        output = opt.arg;
        break;
      case NUMTHREADS:
        fprintf(stdout, "--numthreads %d\n", atoi(opt.arg));
        numthreads = atoi(opt.arg);
        break;
      case DETECTONLY:
        fprintf(stdout, "--detect-only\n");
        detectonly = true;
        break;
      case REPORT:
        fprintf(stdout, "--report '%s'\n", opt.arg);
        report = opt.arg;
        break;
      case DEBUGDIR:
        fprintf(stdout, "--debug-dir '%s'\n", opt.arg);
        debugdir = opt.arg;
        break;
      case OVERLAY:
        fprintf(stdout, "--overlay '%s'\n", opt.arg);
        if (std::string(opt.arg) == "remove")
          overlayMode = OverlayMode::Remove;
        else if (std::string(opt.arg) == "detect")
          overlayMode = OverlayMode::Detect;
        else if (std::string(opt.arg) == "keep")
          overlayMode = OverlayMode::Keep;
        else {
          fprintf(stderr, "Error: --overlay must be one of remove, detect, keep\n");
          return 1;
        }
        break;
      case OEM:
        OCR_ENGINE_MODE = atoi(opt.arg);
        fprintf(stdout, "--oem %d\n", OCR_ENGINE_MODE);
        if (OCR_ENGINE_MODE < 0 || OCR_ENGINE_MODE > 3) {
          fprintf(stderr, "Error: --oem must be 0, 1, 2 or 3\n");
          return 1;
        }
        break;
      case DETECTOROPT:
        fprintf(stdout, "--detector '%s'\n", opt.arg);
        if (std::string(opt.arg) == "ocr")
          DETECTOR = Detector::Ocr;
        else if (std::string(opt.arg) == "textdet")
          DETECTOR = Detector::TextDet;
        else if (std::string(opt.arg) == "both")
          DETECTOR = Detector::Both;
        else {
          fprintf(stderr, "Error: --detector must be one of textdet, ocr, both\n");
          return 1;
        }
        break;
      case MAXHEIGHT:
        MAX_TEXT_HEIGHT = atof(opt.arg);
        fprintf(stdout, "--max-text-height %g\n", MAX_TEXT_HEIGHT);
        if (MAX_TEXT_HEIGHT < 0 || MAX_TEXT_HEIGHT > 1) {
          fprintf(stderr, "Error: --max-text-height must be between 0 and 1\n");
          return 1;
        }
        break;
      case CONFIDENCE:
        MIN_CONFIDENCE = (float)atof(opt.arg);
        fprintf(stdout, "--confidence %g\n", MIN_CONFIDENCE);
        if (MIN_CONFIDENCE < 0 || MIN_CONFIDENCE > 100) {
          fprintf(stderr, "Error: --confidence must be between 0 and 100\n");
          return 1;
        }
        break;
      case STOREMAPPING:
        fprintf(stdout, "--storemapping '%s'\n", opt.arg);
        storemapping = opt.arg;
        break;
      case BOXTHRESH:
        TEXTDET_BOX_THRESH = (float)atof(opt.arg);
        fprintf(stdout, "--box-thresh %g\n", TEXTDET_BOX_THRESH);
        if (TEXTDET_BOX_THRESH <= 0 || TEXTDET_BOX_THRESH >= 1) {
          fprintf(stderr, "Error: --box-thresh must be between 0 and 1\n");
          return 1;
        }
        break;
      case PADINPUT:
        fprintf(stdout, "--pad-input '%s'\n", opt.arg);
        if (std::string(opt.arg) == "none")
          PAD_INPUT = PadInput::None;
        else if (std::string(opt.arg) == "mean")
          PAD_INPUT = PadInput::Mean;
        else if (std::string(opt.arg) == "black")
          PAD_INPUT = PadInput::Black;
        else {
          fprintf(stderr, "Error: --pad-input must be none, mean or black\n");
          return 1;
        }
        break;
      case SPLITTALL:
        fprintf(stdout, "--split-tall-regions '%s'\n", opt.arg);
        if (std::string(opt.arg) == "on")
          SPLIT_TALL = true;
        else if (std::string(opt.arg) == "off")
          SPLIT_TALL = false;
        else {
          fprintf(stderr, "Error: --split-tall-regions must be on or off\n");
          return 1;
        }
        break;
      case MODEL:
        fprintf(stdout, "--detector-model '%s'\n", opt.arg);
        TEXTDET_MODEL = opt.arg;
        break;
      case PREPROCESSING:
        fprintf(stdout, "--preprocessing '%s'\n", opt.arg);
        if (std::string(opt.arg) == "fixed")
          preprocessing = Preprocessing::Fixed;
        else if (std::string(opt.arg) == "legacy")
          preprocessing = Preprocessing::Legacy;
        else {
          fprintf(stderr, "Error: --preprocessing must be one of fixed, legacy\n");
          return 1;
        }
        break;
      default:
        break;
    }
  }

  if (input == "") {
    fprintf(stderr, "Error: --input is required\n");
    return 1;
  }
  if (!detectonly && output == "") {
    fprintf(stderr, "Error: --output is required (or use --detect-only)\n");
    return 1;
  }
  if (!detectonly && !gdcm::System::FileIsDirectory(output.c_str()) && !gdcm::System::MakeDirectory(output.c_str())) {
    fprintf(stderr, "Error: could not create output directory \"%s\"\n", output.c_str());
    return 1;
  }
  if (preprocessing == Preprocessing::Legacy) {
    if (options[DETECTOROPT] && DETECTOR != Detector::Ocr) {
      fprintf(stderr, "Error: --preprocessing legacy only supports --detector ocr\n");
      return 1;
    }
    DETECTOR = Detector::Ocr;
  }
  json textdetInfo;
  if (preprocessing == Preprocessing::Fixed && detectorUsesTextDet()) {
#ifdef HAVE_ONNXRUNTIME
    struct stat st;
    if (stat(TEXTDET_MODEL.c_str(), &st) != 0) {
      fprintf(stderr, "Error: text detector model \"%s\" not found (--detector-model)\n", TEXTDET_MODEL.c_str());
      return 1;
    }
    // Debian's ONNX Runtime (shared libonnx) registers the ONNX operator schemas twice when the first session is
    // created and prints a "Schema error: ... already registered" line for each of them. Harmless, but hundreds of
    // lines: stderr is muted while the model is loaded (single threaded here; errors arrive as exceptions).
    fflush(stderr);
    std::cerr.flush();
    int savedStderr = dup(STDERR_FILENO);
    int devnull = open("/dev/null", O_WRONLY);
    if (savedStderr >= 0 && devnull >= 0)
      dup2(devnull, STDERR_FILENO);
    std::string loadError;
    try {
      TEXTDET = new TextDetector(TEXTDET_MODEL);
    } catch (const std::exception &e) {
      loadError = e.what();
    }
    std::cerr.flush();
    if (savedStderr >= 0 && devnull >= 0)
      dup2(savedStderr, STDERR_FILENO);
    if (devnull >= 0)
      close(devnull);
    if (savedStderr >= 0)
      close(savedStderr);
    if (TEXTDET == nullptr) {
      fprintf(stderr, "Error: could not load the text detector model \"%s\": %s\n", TEXTDET_MODEL.c_str(), loadError.c_str());
      return 1;
    }
    textdetInfo = {{"model", TEXTDET_MODEL}, {"model_size", (long long)st.st_size}, {"onnxruntime", OrtGetApiBase()->GetVersionString()},
                   {"max_side", TEXTDET_SIDE}, {"upscale_side", TEXTDET_UPSCALE_SIDE}, {"thresh", TEXTDET_THRESH}, {"box_thresh", TEXTDET_BOX_THRESH},
                   {"unclip_ratio", TEXTDET_UNCLIP}};
#else
    fprintf(stderr, "Error: this build has no text detector (built without ONNX Runtime), use --detector ocr\n");
    return 1;
#endif
  }
  if (debugdir != "" && !gdcm::System::FileIsDirectory(debugdir.c_str()) && !gdcm::System::MakeDirectory(debugdir.c_str())) {
    fprintf(stderr, "Error: could not create debug directory \"%s\"\n", debugdir.c_str());
    return 1;
  }

  std::vector<std::string> files;
  if (gdcm::System::FileIsDirectory(input.c_str())) {
    // parse all files in all sub-directories
    std::set<std::string> visited;
    listFiles(input, files, visited);
  } else if (gdcm::System::FileExists(input.c_str())) {
    files.push_back(input);
  } else {
    fprintf(stderr, "Error: input \"%s\" does not exist\n", input.c_str());
    return 1;
  }
  if (files.size() == 0) {
    fprintf(stderr, "Error: no files found in \"%s\"\n", input.c_str());
    return 1;
  }
  std::sort(files.begin(), files.end());

  const size_t nfiles = files.size();
  std::vector<const char *> filenames(nfiles);
  for (size_t i = 0; i < nfiles; ++i)
    filenames[i] = files[i].c_str();
  json results = ReadFiles(nfiles, &filenames[0], output, debugdir, detectonly, overlayMode, preprocessing, numthreads);

  std::map<std::string, int> statusCount;
  for (auto &e : results)
    statusCount[e["status"].get<std::string>()]++;
  fprintf(stdout, "Processed %ld file%s:", (long)nfiles, nfiles == 1 ? "" : "s");
  for (auto &s : statusCount)
    fprintf(stdout, " %s: %d", s.first.c_str(), s.second);
  fprintf(stdout, "\n");

  // --storemapping: the boxes in the format of the original program, one entry per box, key <SOPInstanceUID>_<number>
  if (storemapping != "") {
    json mapping = json::object();
    for (auto &e : results) {
      if (!e.contains("boxes"))
        continue;
      const std::string sop = e.value("sop_instance_uid", std::string(""));
      int counter = 0;
      auto add = [&](const json &b, const json &bb, const char *what) {
        char num[16];
        snprintf(num, sizeof(num), "%04d", counter++);
        json info = json::object();
        info["word"] = b.value("text", std::string(""));
        info["confidence"] = b.value("confidence", 0.0);
        info["word_recognition_language"] = b.value("language", std::string(""));
        info["word_is_from_dictionary"] = b.value("dictionary", false);
        info["word_is_number"] = b.value("numeric", false);
        info["bounding_box"] = {{"x1", bb[0]}, {"y1", bb[1]}, {"x2", bb[2]}, {"y2", bb[3]}};
        info["SOPInstanceUID"] = sop;
        info["SeriesInstanceUID"] = e.value("series_instance_uid", std::string(""));
        info["StudyInstanceUID"] = e.value("study_instance_uid", std::string(""));
        info["SeriesDescription"] = e.value("_series_description", std::string(""));
        info["StudyDescription"] = e.value("_study_description", std::string(""));
        info["filename"] = e.value("file", std::string(""));
        // not in the original program: frame, source (ocr, textdet, overlay), action
        info["frame"] = b.value("frame", 0);
        info["source"] = what ? std::string(what) : b.value("source", std::string("ocr"));
        info["action"] = b.value("action", std::string(""));
        mapping[sop + "_" + num] = info;
      };
      for (auto &b : e["boxes"])
        add(b, b.contains("mask_box") ? b["mask_box"] : b["box"], nullptr);
      if (e.contains("overlays"))
        for (auto &ov : e["overlays"])
          if (ov.contains("boxes"))
            for (auto &b : ov["boxes"])
              add(b, b["box"], "overlay");
    }
    std::ofstream mf(storemapping);
    if (!mf) {
      fprintf(stderr, "Error: could not write --storemapping file \"%s\"\n", storemapping.c_str());
      return 1;
    }
    mf << mapping.dump();
    mf.close();
    fprintf(stdout, "Mapping written to %s (%d boxes)\n", storemapping.c_str(), (int)mapping.size());
  }
  for (auto &e : results) { // internal fields, only for the mapping
    e.erase("_series_description");
    e.erase("_study_description");
  }

  if (report != "") {
    char *leptVersion = getLeptonicaVersion();
    json r;
    r["program"] = "rewritepixel";
    // the language data used (directory and size of each traineddata file, to tell fast/best/full data apart)
    json tessdata;
    if (tesseract::TessBaseAPI *probe = (preprocessing == Preprocessing::Legacy || detectorUsesOcr()) ? createOcr() : NULL) {
      std::string dir = probe->GetDatapath() ? probe->GetDatapath() : "";
      tessdata["path"] = dir;
      std::string langs = OCR_LANGUAGES;
      size_t pos = 0;
      while (pos <= langs.size()) {
        size_t end = langs.find('+', pos);
        if (end == std::string::npos)
          end = langs.size();
        std::string lang = langs.substr(pos, end - pos);
        struct stat st;
        std::string f = dir + "/" + lang + ".traineddata";
        if (stat(f.c_str(), &st) != 0)
          f = dir + lang + ".traineddata";
        tessdata[lang + ".traineddata"] = (stat(f.c_str(), &st) == 0) ? (long long)st.st_size : -1;
        pos = end + 1;
      }
      probe->End();
      delete probe;
    }
    r["tessdata"] = tessdata;
    if (!textdetInfo.is_null())
      r["textdet"] = textdetInfo;
    r["versions"] = {{"tesseract", tesseract::TessBaseAPI::Version()},
                     {"leptonica", leptVersion ? std::string(leptVersion) : std::string("")},
                     {"gdcm", gdcm::Version::GetVersion()}};
    free(leptVersion);
    r["options"] = {{"input", input}, {"output", output}, {"detect_only", detectonly}, {"overlay", overlayModeName(overlayMode)}, {"preprocessing", preprocessing == Preprocessing::Legacy ? "legacy" : "fixed"}, {"languages", OCR_LANGUAGES}, {"oem", OCR_ENGINE_MODE}, {"detector", detectorName(DETECTOR)}, {"max_text_height", MAX_TEXT_HEIGHT}, {"split_tall_regions", SPLIT_TALL}, {"pad_input", padInputName(PAD_INPUT)}, {"box_thresh", TEXTDET_BOX_THRESH}, {"confidence", MIN_CONFIDENCE}, {"numthreads", numthreads}};
    r["status_count"] = statusCount;
    r["images"] = results;
    FILE *fp = fopen(report.c_str(), "w");
    if (!fp) {
      fprintf(stderr, "Error: could not write report to \"%s\"\n", report.c_str());
      return 1;
    }
    std::string s = r.dump(2);
    fwrite(s.c_str(), 1, s.size(), fp);
    fclose(fp);
    fprintf(stdout, "Report written to %s\n", report.c_str());
  }

  delete TEXTDET;
  return 0;
}
