cmake_minimum_required(VERSION 3.10)

project(rewritepixel CXX)

# tesseract 5 headers require C++17
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# GDCM: uses the GDCMConfig.cmake shipped with the system package
# (Debian: libgdcm-dev, Homebrew: gdcm). Set GDCM_DIR for a custom build.
find_package(GDCM REQUIRED)
include(${GDCM_USE_FILE})

# Tesseract and Leptonica via pkg-config (tesseract.pc, lept.pc)
find_package(PkgConfig REQUIRED)
pkg_check_modules(TESSERACT REQUIRED IMPORTED_TARGET tesseract)
pkg_check_modules(LEPTONICA REQUIRED IMPORTED_TARGET lept)

find_package(Threads REQUIRED)

message(STATUS "GDCM version: ${GDCM_VERSION}")
message(STATUS "Tesseract version: ${TESSERACT_VERSION}")
message(STATUS "Leptonica version: ${LEPTONICA_VERSION}")

add_executable(rewritepixel rewritepixel.cxx)
target_link_libraries(rewritepixel PRIVATE
  gdcmMSFF gdcmDSED gdcmDICT gdcmIOD gdcmCommon
  PkgConfig::TESSERACT PkgConfig::LEPTONICA
  Threads::Threads)

# Optional: ONNX Runtime for the text detector (--detector textdet|both). Debian: libonnxruntime-dev.
find_package(onnxruntime CONFIG QUIET)
if(onnxruntime_FOUND)
  message(STATUS "ONNX Runtime found: text detector enabled")
  target_compile_definitions(rewritepixel PRIVATE HAVE_ONNXRUNTIME=1)
  if(TARGET onnxruntime::onnxruntime)
    target_link_libraries(rewritepixel PRIVATE onnxruntime::onnxruntime)
  else()
    target_link_libraries(rewritepixel PRIVATE onnxruntime)
  endif()
else()
  message(STATUS "ONNX Runtime not found: only --detector ocr is available")
endif()

install(TARGETS rewritepixel RUNTIME DESTINATION bin)
