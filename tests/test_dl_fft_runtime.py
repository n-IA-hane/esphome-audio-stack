"""Exercise the IDF target adapter against an unmodified dl_fft registry archive."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "esphome/components/esp_audio_stack/idf_components/esp_dl_compat"


@pytest.fixture
def fft_project(tmp_path):
    source = os.environ.get("DL_FFT_SOURCE")
    if not source:
        pytest.skip("set DL_FFT_SOURCE to the extracted espressif/dl_fft 0.8.0 archive")
    vendor = tmp_path / "vendor"
    shutil.copytree(source, vendor)
    (tmp_path / "CMakeLists.txt").write_text(r"""
cmake_minimum_required(VERSION 3.20)
project(fft LANGUAGES C)
function(idf_build_get_property)
endfunction()
function(idf_component_register)
  cmake_parse_arguments(ARG "" "" "SRCS;INCLUDE_DIRS;REQUIRES" ${ARGN})
  if(ARG_SRCS)
    foreach(src IN LISTS ARG_SRCS)
      list(APPEND files "${CMAKE_CURRENT_SOURCE_DIR}/${src}")
    endforeach()
    add_library(fft STATIC ${files})
    target_include_directories(fft PUBLIC ${ARG_INCLUDE_DIRS} "${PROJECT_SOURCE_DIR}")
  endif()
endfunction()
function(component_compile_options)
  target_compile_options(fft PRIVATE ${ARGV})
endfunction()
function(idf_component_get_property out component prop)
  set(${out} fft PARENT_SCOPE)
endfunction()
add_subdirectory(vendor)
include("${ADAPTER}/CMakeLists.txt")
add_executable(probe "${PROBE}")
target_link_libraries(probe PRIVATE fft m pthread)
""")
    for name in ("esp_attr.h", "esp_idf_version.h"):
        (tmp_path / name).touch()
    (tmp_path / "esp_err.h").write_text("typedef int esp_err_t; enum { ESP_OK=0, ESP_FAIL=-1 };\n")
    (tmp_path / "esp_log.h").write_text("#define ESP_LOGE(...) ((void)0)\n")
    (tmp_path / "esp_heap_caps.h").write_text("""
#pragma once
#include <stdlib.h>
#include <stdint.h>
#define MALLOC_CAP_8BIT 4
void *heap_caps_malloc(size_t, uint32_t);
void *heap_caps_aligned_alloc(size_t, size_t, uint32_t);
void heap_caps_free(void *);
""")
    (tmp_path / "sys").mkdir()
    (tmp_path / "sys/lock.h").write_text("""
#include <pthread.h>
typedef pthread_mutex_t _lock_t;
#define _lock_init(p) pthread_mutex_init(p, NULL)
#define _lock_acquire pthread_mutex_lock
#define _lock_release pthread_mutex_unlock
""")
    return vendor


def configure(vendor):
    return subprocess.run(
        ["cmake", "-S", vendor.parent, "-B", vendor.parent / "build",
         f"-DADAPTER={ADAPTER}", f"-DPROBE={ROOT}/tests/fixtures/dl_fft.c"],
        capture_output=True, text=True,
    )


def test_fft_source_guard_and_upstream_release(fft_project):
    source = fft_project / "dl_rfft_f32.c"
    source.write_text(source.read_text() + "\n/* changed */\n")
    result = configure(fft_project)
    assert result.returncode and "Unexpected dl_fft 0.8.0 source" in result.stderr
    (fft_project / "idf_component.yml").write_text("version: 0.9.0\n")
    result = configure(fft_project)
    assert result.returncode == 0, result.stderr
    assert not (fft_project.parent / "build/dl_fft_080").exists()


def test_fft_tables_and_numerics(fft_project):
    def hashes():
        return {p: hashlib.sha256(p.read_bytes()).digest() for p in fft_project.rglob("*") if p.is_file()}

    before = hashes()
    result = configure(fft_project)
    assert result.returncode == 0, result.stderr
    build = fft_project.parent / "build"
    subprocess.run(["cmake", "--build", build], check=True)
    subprocess.run([build / "probe"], check=True)
    assert hashes() == before
