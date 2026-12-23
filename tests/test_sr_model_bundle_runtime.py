"""Exercise the IDF bundle build and registry owner with tiny stand-in models."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "esphome/components/esp_audio_stack/idf_components/audio_stack_nsnet"


@pytest.mark.parametrize(
    ("target", "wake", "noise", "echo", "vad"),
    [
        ("esp32s3", "wn10_hiesp", "", "", ""),
        ("esp32s3", "", "nsnet2", "", ""),
        ("esp32p4", "wn10_hiesp", "nsnet3", "", ""),
        ("esp32s3", "", "", "aecnet1", ""),
        ("esp32p4", "wn10_hiesp", "nsnet3", "aecnet1", "vadnet1_medium"),
    ],
)
def test_shared_model_bundle(tmp_path, target, wake, noise, echo, vad):
    models = tmp_path / "vendor/model"
    for folder, files in {
        "wakenet_model/wn10_hiesp": [
            "wn10_data_p1",
            "wn10_data_p2",
            "_MODEL_INFO_p1",
            "_MODEL_INFO_p2",
        ],
        "nsnet_model/nsnet2": ["nsnet2_data", "nsnet2_index", "_MODEL_INFO_"],
        "nsnet_model/nsnet3": ["nsnet3_data", "nsnet3_index", "_MODEL_INFO_"],
        "aecnet_model/aecnet1": ["aecnet1_model_data_p1", "aecnet1_model_data_p2", "_MODEL_INFO_p1", "_MODEL_INFO_p2"],
        "vadnet_model/vadnet1_medium": ["vadn1_data", "vadn1_index", "_MODEL_INFO_"],
    }.items():
        (models / folder).mkdir(parents=True)
        for filename in files:
            (models / folder / filename).write_text(filename)

    flags = []
    if wake:
        flags.append("CONFIG_SR_WN_" + wake.upper())
    if noise:
        flags.append("CONFIG_SR_NSN_" + noise.upper())
    if echo:
        flags.append("CONFIG_SR_AECN_" + echo.upper())
    if vad:
        flags.append("CONFIG_SR_VADN_" + vad.upper())
    (tmp_path / "sdkconfig").write_text(
        f'CONFIG_IDF_TARGET="{target}"\n' + "".join(f"{key}=y\n" for key in flags)
    )
    (tmp_path / "sdkconfig.h").write_text(
        "".join(f"#define {key} 1\n" for key in flags)
    )
    (models / "pack_model.py").touch()
    (models / "movemodel.py").write_text(r"""
from pathlib import Path
import sys

_, d1, config, d2, sr, d3, build = sys.argv
assert (d1, d2, d3) == ("-d1", "-d2", "-d3")
options = Path(config).read_text().splitlines()
inputs = {}
suffix = "p1" if 'CONFIG_IDF_TARGET="esp32s3"' in options else "p2"
if "CONFIG_SR_WN_WN10_HIESP=y" in options:
    inputs["wn10_hiesp"] = "wakenet_model/wn10_hiesp/wn10_data_" + suffix
for name in ("nsnet2", "nsnet3"):
    if "CONFIG_SR_NSN_" + name.upper() + "=y" in options:
        inputs[name] = f"nsnet_model/{name}/{name}_data"
if "CONFIG_SR_AECN_AECNET1=y" in options:
    inputs["aecnet1"] = "aecnet_model/aecnet1/aecnet1_model_data_" + suffix
if "CONFIG_SR_VADN_VADNET1_MEDIUM=y" in options:
    inputs["vadnet1_medium"] = "vadnet_model/vadnet1_medium/vadn1_data"
payload = "".join((Path(sr) / "model" / path).read_text() for path in inputs.values())
out = Path(build) / "srmodels"
out.mkdir(exist_ok=True)
(out / "srmodels.bin").write_bytes(("|".join(inputs) + ":" + payload + "\0").encode())
""")
    (tmp_path / "CMakeLists.txt").write_text(r"""
cmake_minimum_required(VERSION 3.20)
project(model_table LANGUAGES CXX ASM)
set(SDKCONFIG "${CMAKE_SOURCE_DIR}/sdkconfig")
function(idf_component_register)
  cmake_parse_arguments(ARG "" "" "SRCS;REQUIRES" ${ARGN})
  add_library(bundle STATIC ${ARG_SRCS})
  target_include_directories(bundle PRIVATE "${CMAKE_SOURCE_DIR}")
  set(COMPONENT_LIB bundle PARENT_SCOPE)
endfunction()
function(idf_component_get_property out component prop)
  if(NOT component STREQUAL "espressif__esp-sr" OR NOT prop STREQUAL "COMPONENT_DIR")
    message(FATAL_ERROR "Unexpected IDF component lookup")
  endif()
  set(${out} "${CMAKE_SOURCE_DIR}/vendor" PARENT_SCOPE)
endfunction()
function(idf_build_get_property out prop)
  set(${out} "${PYTHON}" PARENT_SCOPE)
endfunction()
function(target_add_binary_data target file type)
  cmake_parse_arguments(ARG "" "RENAME_TO;ALIGN" "" ${ARGN})
  if(NOT type STREQUAL "BINARY" OR NOT ARG_ALIGN EQUAL 16)
    message(FATAL_ERROR "Expected 16-byte aligned model data")
  endif()
  set(asm "${CMAKE_CURRENT_BINARY_DIR}/models.S")
  set(symbol "_binary_${ARG_RENAME_TO}_start")
  file(WRITE "${asm}" ".section .rodata\n.balign ${ARG_ALIGN}\n.globl ${symbol}\n${symbol}:\n.incbin \"${file}\"\n")
  file(APPEND "${asm}" ".section .note.GNU-stack,\"\",@progbits\n")
  set_source_files_properties("${asm}" PROPERTIES OBJECT_DEPENDS "${file}")
  target_sources(${target} PRIVATE "${asm}")
endfunction()
add_subdirectory("${BUNDLE}" models)
add_executable(probe probe.cpp)
target_link_libraries(probe PRIVATE bundle)
""")
    (tmp_path / "model_path.h").write_text("""
struct srmodel_list_t { int num; char *model_name[4]; };
srmodel_list_t *get_static_srmodels();
srmodel_list_t *srmodel_load(const void *);
int esp_srmodel_exists(srmodel_list_t *, char *);
""")
    (tmp_path / "probe.cpp").write_text("""
#include <cassert>
#include <cstdint>
#include <cstring>
#include "sdkconfig.h"
extern "C" {
#include "model_path.h"
srmodel_list_t *audio_stack_sr_models();
char *audio_stack_tx_model();
extern const unsigned char _binary_audio_stack_models_start[];
}
static srmodel_list_t external, bundled, *active;
static char data[128];
srmodel_list_t *get_static_srmodels() { return active; }
srmodel_list_t *srmodel_load(const void *p) {
  assert(!active && p == _binary_audio_stack_models_start);
  assert(reinterpret_cast<uintptr_t>(p) % 16 == 0);
  const auto *bytes = static_cast<const char *>(p);
  const size_t names = std::strcspn(bytes, ":");
  assert(names < sizeof(data));
  std::memcpy(data, bytes, names);
  for (char *name = std::strtok(data, "|"); name; name = std::strtok(nullptr, "|")) {
    assert(bundled.num < 4);
    bundled.model_name[bundled.num++] = name;
  }
  return active = &bundled;
}
int esp_srmodel_exists(srmodel_list_t *m, char *name) {
  for (int i = 0; i < m->num; ++i)
    if (!std::strcmp(name, m->model_name[i])) return i;
  return -1;
}
int main(int argc, char **argv) {
  assert(argc == 3);
  active = &external;
  assert(audio_stack_sr_models() == &external);
#if defined(CONFIG_SR_NSN_NSNET2) || defined(CONFIG_SR_NSN_NSNET3)
  assert(!audio_stack_tx_model());
#endif
  active = nullptr;
#ifdef CONFIG_SR_NSN_NSNET2
  assert(audio_stack_tx_model());
#endif
  assert(audio_stack_sr_models() == &bundled);
  assert(audio_stack_sr_models() == &bundled);
#ifdef CONFIG_SR_AECN_AECNET1
  char echo[] = "aecnet1";
  assert(esp_srmodel_exists(audio_stack_sr_models(), echo) >= 0);
#endif
  assert(!std::strcmp(reinterpret_cast<const char *>(_binary_audio_stack_models_start), argv[1]));
#if defined(CONFIG_SR_NSN_NSNET2) || defined(CONFIG_SR_NSN_NSNET3)
  char *model = audio_stack_tx_model();
  assert(model && !std::strcmp(model, argv[2]));
#endif
}
""")
    build = tmp_path / "build"
    subprocess.run(
        [
            "cmake",
            "-S",
            tmp_path,
            "-B",
            build,
            f"-DBUNDLE={BUNDLE}",
            f"-DPYTHON={sys.executable}",
        ],
        check=True,
    )
    selected = []
    suffix = "p1" if target == "esp32s3" else "p2"
    if wake:
        selected.append(models / "wakenet_model" / wake / f"wn10_data_{suffix}")
    if noise:
        selected.append(models / "nsnet_model" / noise / f"{noise}_data")
    if echo:
        selected.append(models / "aecnet_model" / echo / f"aecnet1_model_data_{suffix}")
    if vad:
        selected.append(models / "vadnet_model" / vad / "vadn1_data")
    names = "|".join(filter(None, (wake, noise, echo, vad)))
    for changed in [None, *selected]:
        if changed:
            changed.write_text(changed.name + "_updated")
        subprocess.run(["cmake", "--build", build], check=True)
        payload = "".join(path.read_text() for path in selected)
        subprocess.run([build / "probe", f"{names}:{payload}", noise], check=True)
    symbols = subprocess.check_output(["nm", build / "probe"], text=True)
    assert ("audio_stack_tx_model" in symbols) is bool(noise)
