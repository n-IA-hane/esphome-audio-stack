"""Verify ESP-SR model selection with the production gate and static archives."""

from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "esphome/components/esp_afe/idf_components/esp_sr_model_selection"


@pytest.mark.parametrize(
    ("webrtc", "selection"),
    [
        (True, ""),
        (False, ""),
        (True, "CONFIG_SR_WN_WN9_HIESP=y"),
        (False, "CONFIG_SR_WN_WN10S_HILEXIN=y"),
        (True, "CONFIG_MODEL_IN_SDCARD=y"),
        (True, "CONFIG_ESP_SR_EXTERNAL_MODEL_PATH=models"),
    ],
)
def test_wakenet_link_selection(tmp_path, webrtc, selection):
    (tmp_path / "esp_wn_models.h").write_text("""
typedef struct { int version; } esp_wn_iface_t;
const esp_wn_iface_t *esp_wn_handle_from_name(const char *name);
char *esp_wn_wakeword_from_name(const char *name);
""")
    (tmp_path / "esp_nsn_models.h").write_text("""
typedef struct { int version; } esp_nsn_iface_t;
const esp_nsn_iface_t *esp_nsnet_handle_from_name(char *name);
""")
    (tmp_path / "vendor.c").write_text("""
#include <string.h>
#include "esp_wn_models.h"
#include "esp_nsn_models.h"
extern const esp_wn_iface_t wake_engine;
extern const esp_nsn_iface_t noise_engine;
const esp_wn_iface_t *esp_wn_handle_from_name(const char *name) {
  return name && !strcmp(name, "wn") ? &wake_engine : NULL;
}
char *esp_wn_wakeword_from_name(const char *name) {
  return name ? "word" : NULL;
}
const esp_nsn_iface_t *esp_nsnet_handle_from_name(char *name) {
  return name ? &noise_engine : NULL;
}
""")
    (tmp_path / "engines.c").write_text("""
#include "esp_wn_models.h"
#include "esp_nsn_models.h"
const esp_wn_iface_t wake_engine = {9};
const esp_nsn_iface_t noise_engine = {3};
""")
    (tmp_path / "afe.c").write_text("""
#include <assert.h>
#include <string.h>
#include "esp_wn_models.h"
#include "esp_nsn_models.h"
void check_afe(void) {
  assert(esp_wn_handle_from_name(NULL) == NULL);
  assert(esp_wn_handle_from_name("unknown") == NULL);
  assert((esp_wn_handle_from_name("wn") != NULL) == EXPECT_WAKE);
  assert((esp_nsnet_handle_from_name("nsnet3") != NULL) == EXPECT_NOISE);
  assert(!strcmp(esp_wn_wakeword_from_name("wn"), "word"));
}
""")
    (tmp_path / "main.c").write_text(
        "void check_afe(void);\nint main(void) { check_afe(); }\n"
    )
    (tmp_path / "CMakeLists.txt").write_text(f"""
cmake_minimum_required(VERSION 3.20)
project(wakenet_link LANGUAGES C)
set(CONFIG_SR_NSN_WEBRTC {"ON" if webrtc else "OFF"})
set(CONFIG_SR_WN_WN9S_HIESP "")
set(CONFIG_SR_WN_WN9_HILEXIN n)
set(CONFIG_SR_VADN_VADNET1_MEDIUM y)
function(idf_component_register)
  cmake_parse_arguments(ARG "" "" "SRCS;REQUIRES" ${{ARGN}})
  if(ARG_SRCS)
    add_library(gate STATIC ${{ARG_SRCS}})
    target_include_directories(gate PRIVATE "${{CMAKE_CURRENT_SOURCE_DIR}}")
  else()
    add_library(gate INTERFACE)
  endif()
  set(COMPONENT_LIB gate PARENT_SCOPE)
endfunction()
include("{ADAPTER}/CMakeLists.txt")
add_library(afe STATIC afe.c)
target_compile_definitions(afe PRIVATE EXPECT_WAKE={int(bool(selection))} EXPECT_NOISE={int(not webrtc)})
add_library(vendor STATIC vendor.c engines.c)
target_compile_options(vendor PRIVATE -ffunction-sections -fdata-sections)
add_executable(probe main.c)
target_link_options(probe PRIVATE -Wl,--gc-sections)
target_link_libraries(probe PRIVATE gate afe vendor)
""")
    build = tmp_path / "build"
    options = [f"-D{selection}"] if selection else []
    subprocess.run(["cmake", "-S", tmp_path, "-B", build, *options], check=True)
    subprocess.run(["cmake", "--build", build], check=True)
    symbols = subprocess.check_output(["nm", build / "probe"], text=True)
    assert ("wake_engine" in symbols) is bool(selection)
    assert ("noise_engine" in symbols) is not webrtc
    subprocess.run([build / "probe"], check=True)
