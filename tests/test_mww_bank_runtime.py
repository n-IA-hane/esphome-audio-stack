"""Run the production streaming models against Espressif's portable TFLM kernels.

Set MWW_TFLM_SOURCE to the extracted esp-tflite-micro 1.4.1 registry archive.
Optionally set MWW_TEST_MODELS to a search path of directories containing ESPHome
.tflite models. The built-in delay graph requires no audio or downloaded models.
"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

import pytest

COMPONENT = Path(__file__).resolve().parents[1] / "optional/components/micro_wake_word"


def runtime_sources(root):
    lite = root / "tensorflow/lite"
    micro = lite / "micro"
    mlir = root / "tensorflow/compiler/mlir/lite"
    yield mlir / "core/api/error_reporter.cc"
    yield mlir / "schema/schema_utils.cc"
    for name in (
        "kernels/kernel_util", "core/c/common", "core/api/flatbuffer_conversions", "core/api/tensor_utils",
        "kernels/internal/common", "kernels/internal/quantization_util", "kernels/internal/portable_tensor_utils",
        "kernels/internal/tensor_utils", "kernels/internal/tensor_ctypes", "kernels/internal/reference/portable_tensor_utils",
    ):
        yield lite / f"{name}.cc"
    for name in (
        "debug_log", "flatbuffer_utils", "memory_helpers", "micro_allocation_info", "micro_allocator",
        "micro_context", "micro_interpreter_context", "micro_interpreter_graph", "micro_interpreter",
        "micro_log", "micro_op_resolver", "micro_profiler", "micro_resource_variable", "micro_time",
        "micro_utils", "system_setup", "memory_planner/greedy_memory_planner", "memory_planner/linear_memory_planner",
        "arena_allocator/non_persistent_arena_buffer_allocator", "arena_allocator/persistent_arena_buffer_allocator",
        "arena_allocator/single_arena_buffer_allocator", "tflite_bridge/flatbuffer_conversions_bridge",
        "tflite_bridge/micro_error_reporter",
    ):
        yield micro / f"{name}.cc"
    for name in (
        "kernel_util", "call_once", "var_handle", "reshape", "read_variable", "strided_slice", "concatenation",
        "assign_variable", "conv", "mul", "add", "reduce", "fully_connected", "logistic", "quantize",
        "depthwise_conv", "pooling", "pad", "pack", "split_v",
    ):
        yield micro / f"kernels/{name}.cc"
        common = micro / f"kernels/{name}_common.cc"
        if common.is_file():
            yield common


@pytest.fixture(scope="module")
def bank_probe(tmp_path_factory):
    source = os.environ.get("MWW_TFLM_SOURCE")
    if not source:
        pytest.skip("set MWW_TFLM_SOURCE to the extracted esp-tflite-micro 1.4.1 archive")
    vendor = Path(source).resolve()
    tmp = tmp_path_factory.mktemp("mww-bank")
    core = tmp / "esphome/core"
    core.mkdir(parents=True)
    (core / "helpers.h").write_text(HELPERS)
    (core / "log.h").write_text(LOG)
    (core / "preferences.h").touch()
    (tmp / "probe.cpp").write_text(GRAPH + PROBE)
    (tmp / "runtime.h").write_text(
        '#include "tensorflow/lite/micro/micro_interpreter.h"\n'
        '#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"\n'
    )
    flags = [
        "g++", "-std=gnu++17", "-O1", "-fno-rtti", "-fno-exceptions", "-ffunction-sections", "-fdata-sections",
        "-DTF_LITE_STATIC_MEMORY", "-DTF_LITE_DISABLE_X86_NEON", f"-I{vendor}", f"-I{vendor}/third_party/gemmlowp",
        f"-I{vendor}/third_party/flatbuffers/include", f"-I{vendor}/third_party/ruy",
    ]

    def build(*args):
        subprocess.run([*flags, *args], cwd=tmp, check=True, env={**os.environ, "TMPDIR": str(tmp)})

    def compile_source(item):
        index, path = item
        name = f"runtime-{index}.o"
        build("-include", "runtime.h", "-c", path, "-o", name)
        return name

    # Limit parallelism and share the large schema header across the reference kernels.
    build("-x", "c++-header", "runtime.h", "-o", "runtime.h.gch")
    with ThreadPoolExecutor(max_workers=2) as pool:
        objects = list(pool.map(compile_source, enumerate(runtime_sources(vendor))))
    (tmp / "runtime.h.gch").unlink()
    build(
        "-I.", f"-I{COMPONENT}", "-DUSE_ESP32", "-DUSE_MWW_MULTICHANNEL", "-DUSE_MWW_PAUSE_VIEW",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-Wl,--gc-sections",
        COMPONENT / "streaming_model.cpp", COMPONENT / "streaming_bank.cpp", COMPONENT / "model_data.cpp",
        "probe.cpp", *objects, "-o", "bank",
    )
    for name in objects:
        (tmp / name).unlink()
    return tmp / "bank"


@pytest.mark.parametrize("scenario", ["scores", "channels", "reset", "runtime", "unsupported", "allocation"])
def test_streaming_bank(bank_probe, scenario):
    subprocess.run([bank_probe, scenario], check=True, timeout=30)


def test_installed_models_against_independent_interpreters(bank_probe):
    search = os.environ.get("MWW_TEST_MODELS")
    if not search:
        pytest.skip("set MWW_TEST_MODELS to directories with .tflite models")
    models = sorted({path for root in search.split(os.pathsep) if root for path in Path(root).rglob("*.tflite")})
    assert models
    for model in models:
        subprocess.run([bank_probe, "compare", model], check=True, timeout=60)


# Only ESPHome allocation, preferences and logging use host substitutes.
HELPERS = r"""
#pragma once
#include <cinttypes>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

namespace esphome {
using std::make_unique;
template<class T> using RAMUniquePtr = std::unique_ptr<T>;
inline size_t allocations = 0, fail_at = 0;
template<class T> struct RAMAllocator {
  enum Flags { NONE };
  RAMAllocator(Flags = NONE) {}
  T *allocate(size_t n) { return ++allocations == fail_at ? nullptr : new T[n]; }
  T *reallocate(T *, size_t) { return nullptr; }
  void deallocate(T *p, size_t) { delete[] p; }
  RAMUniquePtr<T[]> make_unique_array_for_overwrite(size_t n) { return RAMUniquePtr<T[]>(allocate(n)); }
  RAMUniquePtr<T> make_unique() { return ++allocations == fail_at ? nullptr : std::make_unique<T>(); }
};
inline uint32_t fnv1_hash(const std::string &) { return 0; }
struct ESPPreferenceObject {
  bool load(bool *) { return false; }
  void save(bool *) {}
};
struct Preferences {
  template<class T> ESPPreferenceObject make_preference(uint32_t) { return {}; }
};
inline Preferences preferences;
inline auto *global_preferences = &preferences;
}
"""

LOG = r"""
#define ESPHOME_LOG_TAG(tag, str) static constexpr const char *tag = str
#define ESP_LOGCONFIG(...) ((void) 0)
#define ESP_LOGD(...) ((void) 0)
#define ESP_LOGE(tag, fmt, ...) std::fprintf(stderr, fmt "\n", ##__VA_ARGS__)
#define ESP_LOGW(tag, fmt, ...) std::fprintf(stderr, fmt "\n", ##__VA_ARGS__)
"""

GRAPH = r"""
#include "streaming_model.h"
#include <vector>

// The output is the previous stride's mean. CALL_ONCE seeds it with a non-zero probability.
// An alternate assignment shape uses the same byte count, valid in TFLM but unsupported for swapping.
std::vector<uint8_t> delay_graph(int stride, bool mismatched = false) {
  using namespace tflite;
  using flatbuffers::Offset;
  using Vec = std::vector<int32_t>;
  flatbuffers::DefaultAllocator allocator;
  flatbuffers::FlatBufferBuilder b(2048, &allocator);
  std::vector<Offset<OperatorCode>> codes;
  for (auto op : {BuiltinOperator_CALL_ONCE, BuiltinOperator_VAR_HANDLE, BuiltinOperator_READ_VARIABLE,
                  BuiltinOperator_MEAN, BuiltinOperator_ASSIGN_VARIABLE})
    codes.push_back(CreateOperatorCode(b, std::min(int(op), 127), 0, 1, op));
  std::vector<uint8_t> axes{1, 0, 0, 0, 2, 0, 0, 0}, seed{165};
  std::vector<Offset<Buffer>> buffers{CreateBuffer(b), CreateBufferDirect(b, &axes), CreateBufferDirect(b, &seed)};
  std::vector<float> scales{1.0f / 256};
  std::vector<int64_t> zeros{-128};
  auto q = CreateQuantizationParametersDirect(b, nullptr, nullptr, &scales, &zeros);
  Vec in{1, stride, 40}, scalar{1, 1}, assigned = mismatched ? Vec{1} : scalar, shape{2}, empty;
  auto handle = CreateTensorDirect(b, &empty, TensorType_RESOURCE);
  std::vector<Offset<Tensor>> tensors{CreateTensorDirect(b, &in, TensorType_INT8, 0, "input", q),
                                      handle, CreateTensorDirect(b, &scalar, TensorType_INT8, 0, "output", q),
                                      CreateTensorDirect(b, &shape, TensorType_INT32, 1),
                                      CreateTensorDirect(b, &assigned, TensorType_INT8, 0, "mean", q)};
  std::vector<Offset<Tensor>> initial{handle, CreateTensorDirect(b, &scalar, TensorType_INT8, 2, "seed", q)};
  Vec input{0}, output{2}, variable{1}, reduce{0,3}, mean{4}, update{1,4}, init{0,1};
  auto options = CreateVarHandleOptionsDirect(b, "", "previous").Union();
  std::vector<Offset<Operator>> ops{
    CreateOperatorDirect(b, 0, &empty, &empty, BuiltinOptions_CallOnceOptions, CreateCallOnceOptions(b, 1).Union()),
    CreateOperatorDirect(b, 1, &empty, &variable, BuiltinOptions_VarHandleOptions, options),
    CreateOperatorDirect(b, 2, &variable, &output),
    CreateOperatorDirect(b, 3, &reduce, &mean, BuiltinOptions_ReducerOptions, CreateReducerOptions(b, false).Union()),
    CreateOperatorDirect(b, 4, &update, &empty)};
  std::vector<Offset<Operator>> setup{
    CreateOperatorDirect(b, 1, &empty, &input, BuiltinOptions_VarHandleOptions, options),
    CreateOperatorDirect(b, 4, &init, &empty)};
  std::vector<Offset<SubGraph>> graphs{CreateSubGraphDirect(b, &tensors, &input, &output, &ops),
                                       CreateSubGraphDirect(b, &initial, &empty, &empty, &setup)};
  FinishModelBuffer(b, CreateModelDirect(b, TFLITE_SCHEMA_VERSION, &codes, &graphs, "delay", &buffers));
  return {b.GetBufferPointer(), b.GetBufferPointer() + b.GetSize()};
}
"""

PROBE = r"""
#include <array>
#include <cassert>
#include <fstream>
#include <iterator>
#include <random>

using namespace esphome;
using namespace esphome::micro_wake_word;

using Bytes = std::vector<uint8_t>;
using Features = std::array<int8_t, 3 * PREPROCESSOR_FEATURE_SIZE>;
constexpr size_t HOST_ARENA = 120000;

void compare(const Bytes &fb, int channels, bool vad) {
  auto *graph = tflite::GetModel(fb.data())->subgraphs()->Get(0);
  const int stride = graph->tensors()->Get(graph->inputs()->Get(0))->shape()->Get(1);
  auto create = [&]() -> std::unique_ptr<StreamingModel> {
    if (vad)
      return std::make_unique<VADModel>(fb.data(), fb.size(), 120, 11, HOST_ARENA);
    return std::make_unique<WakeWordModel>("host", fb.data(), fb.size(), 125, 7, "host", HOST_ARENA, true, false);
  };
  auto multi = create();
  auto refs = std::array{create(), create(), create()};
  Features features{};
  std::mt19937 gen(31);
  int count = 0;
  for (int t = 0; t < 1100; ++t) {
    if (t == 302 || t == 600) {
      multi->reset_multichannel();
      for (auto &ref : refs)
        ref->unload_model();
      count = 0;
    }
    if (t == 188 || t == 399 || t == 650) {
      multi->reset_all_probabilities();
      for (auto &ref : refs)
        ref->reset_probabilities();
    }
    const bool shared = t >= 600 && t <= 702;
    for (auto &x : features)
      x = static_cast<int8_t>(gen());
    if (shared) {
      for (int i = 1; i < channels; ++i)
        std::memcpy(features.data() + i * PREPROCESSOR_FEATURE_SIZE, features.data(), PREPROCESSOR_FEATURE_SIZE);
    }
    bool fresh[3]{};
    DetectionEvent events[3]{};
    const auto old = allocations;
    assert(multi->perform_streaming_inference_multi(features.data(), channels, fresh, events, shared));
    assert(multi->multichannel_count() == channels);
    if (count || (channels > 1 && t > 0))
      assert(old == allocations);
    ++count;
    for (int i = 0; i < channels; ++i) {
      auto &ref = refs[i];
      assert(ref->perform_streaming_inference(features.data() + PREPROCESSOR_FEATURE_SIZE * i));
      assert(fresh[i] == ((i == 0 || !shared) && count % stride == 0));
      assert(ref->last_probability(0) == multi->last_probability(i));
      if (ref->get_unprocessed_probability_status()) {
        auto event = ref->determine_detected();
        if (i == 0 || !shared) {
          assert(event.detected == events[i].detected);
          assert(event.average_probability == events[i].average_probability);
          assert(event.max_probability == events[i].max_probability);
        }
      } else {
        assert(!fresh[i] && !events[i].detected);
      }
    }
  }
}

void check_cooldown() {
  auto fb = delay_graph(3);
  WakeWordModel model("word", fb.data(), fb.size(), 247, 5, "word", HOST_ARENA, true, false);
  Features features{};
  DetectionEvent events[3]{};
  bool fresh[3]{};
  for (int t = 1; t <= 120; ++t) {
    // The delay graph returns the previous stride's mean. Only lane 1 has
    // four high outputs (99..108), then 240 at 111 and zero at 114.
    features.fill(-128);
    if (t >= 94 && t <= 108)
      std::fill_n(features.data() + 40, 40, t <= 105 ? 127 : 112);
    assert(model.perform_streaming_inference_multi(features.data(), 3, fresh, events));
    for (int i = 0; i < 3; ++i) {
      assert(fresh[i] == (t % 3 == 0));
      assert(events[i].detected == (t == 112 && i == 1));
    }
    if (t == 112) {
      assert(events[1].average_probability == 252 && events[1].max_probability == 255);
      assert(model.last_probability(0) == 0 && model.last_probability(1) == 240);
    }
  }
}

// A withheld secondary group must leave TFLM state and the probability
// window untouched. Compare with two independent interpreters. The
// primary consumes every group, the second consumes just retained groups.
void check_pauses(int stride, int window) {
  auto fb = delay_graph(stride);
  auto create = [&]() {
    return std::make_unique<WakeWordModel>("word", fb.data(), fb.size(), 247, window, "word", HOST_ARENA, true, false);
  };
  auto model = create(), primary = create(), secondary = create();
  Features f{};
  PauseView view;
  bool fresh[2]{};
  DetectionEvent events[2]{};
  std::array<int8_t,40> activity{};
  std::vector<int8_t> rows(stride * 40);
  int skipped = 0;
  for (int group = 0; group < 220; ++group) {
    for (int step = 0; step < stride; ++step) {
      auto slice = group * stride + step;
      activity.fill(slice % 34 < 7 ? 100 : -128);
      view.update(activity.data(), 10, false);
      model->set_pause_view(view, 10);
      std::fill_n(f.data(), 40, int8_t(slice % 120 - 120));
      std::fill_n(f.data() + 40, 40, int8_t(slice % 97 - 50));
      std::copy_n(f.data() + 40, 40, rows.data() + step * 40);
      assert(primary->perform_streaming_inference(f.data()));
      assert(model->perform_streaming_inference_multi(f.data(), 2, fresh, events));
      bool complete = step + 1 == stride;
      bool pause = complete && view.hold(stride * 10);
      assert(fresh[0] == complete && fresh[1] == (complete && !pause));
      if (pause)
        ++skipped;
      if (complete && !pause)
        for (int k = 0; k < stride; ++k)
          assert(secondary->perform_streaming_inference(rows.data() + k * 40));
      assert(model->last_probability(0) == primary->last_probability(0));
      assert(model->last_probability(1) == secondary->last_probability(0));
      if (group > 160 && complete && !pause) {
        auto check = secondary->determine_detected();
        assert(events[1].average_probability == check.average_probability);
        assert(events[1].max_probability == check.max_probability);
      }
    }
  }
  assert(skipped > 0);
}

void check_reset() {
  auto fb = delay_graph(1);
  WakeWordModel model("word", fb.data(), fb.size(), 120, 3, "word", HOST_ARENA, true, false);
  Features features{};
  bool fresh[3]{};
  DetectionEvent events[3]{};
  auto step = [&]() {
    assert(model.perform_streaming_inference_multi(features.data(), 3, fresh, events));
    assert(fresh[0] && fresh[1] && fresh[2]);
  };
  features.fill(-128);
  step();
  for (int i = 0; i < 3; ++i)
    assert(model.last_probability(i) == 37);
  for (int i = 1; i < 100; ++i)
    step();
  std::fill_n(features.data() + 40, 40, 0);
  std::fill_n(features.data() + 80, 40, 127);
  for (int i = 0; i < 4; ++i)
    step();
  assert(model.last_probability(0) == 0 && model.last_probability(1) == 128 && model.last_probability(2) == 255);
  assert(!events[0].detected && events[1].detected && events[2].detected);
  model.reset_all_probabilities();
  for (int i = 0; i < 150; ++i) {
    step();
    assert(!events[1].detected && !events[2].detected && model.last_probability(2) == 255);
  }
  model.reset_multichannel();
  step();
  for (int i = 0; i < 3; ++i)
    assert(model.last_probability(i) == 37);
}

void check_channels() {
  auto fb = delay_graph(3);
  WakeWordModel model("word", fb.data(), fb.size(), 120, 3, "word", HOST_ARENA, true, false);
  Features features{};
  std::fill_n(features.data(), 40, -128);
  std::fill_n(features.data() + 80, 40, 127);
  bool fresh[3]{};
  DetectionEvent events[3]{};
  auto step = [&](int count, bool shared = false) {
    assert(model.perform_streaming_inference_multi(features.data(), count, fresh, events, shared));
    assert(model.multichannel_count() == count);
  };
  // Add channels before the first CALL_ONCE. Each history must start with the actual initializer.
  step(1);
  step(3);
  step(3);
  for (int i = 0; i < 3; ++i)
    assert(fresh[i] && model.last_probability(i) == 37);
  for (int i = 0; i < 3; ++i)
    step(3);
  assert(model.last_probability(0) == 0 && model.last_probability(1) == 85 && model.last_probability(2) == 170);
  // Reopen after one shared slice. Preserve the primary history and the partially staged features.
  const auto old = allocations;
  step(3, true);
  step(3);
  step(3);
  for (int i = 0; i < 3; ++i)
    assert(fresh[i] && model.last_probability(i) == 0);
  for (int i = 0; i < 3; ++i)
    step(3);
  assert(model.last_probability(0) == 0 && model.last_probability(1) == 85 && model.last_probability(2) == 170);
  assert(old == allocations);
}

void check_runtime() {
  auto fb = delay_graph(3);
  auto data = std::make_shared<ModelData>();
  assert(data->allocate(fb.size()));
  std::memcpy(data->get_write_pointer(), fb.data(), fb.size());
  assert(data->validate_and_mark_ready());
  std::weak_ptr<ModelData> owner = data;
  {
    WakeWordModel model("runtime", std::move(data), 150, 12, "runtime", {"en"}, HOST_ARENA);
    Features features{};
    bool fresh[3]{};
    DetectionEvent events[3]{};
    auto step = [&]() { assert(model.perform_streaming_inference_multi(features.data(), 2, fresh, events)); };
    step();
    assert(!model.multichannel_count() && !fresh[0]);
    model.enable();
    step();
    step();
    assert(!fresh[0] && !fresh[1]);
    model.disable();
    step();
    assert(!model.multichannel_count() && !owner.expired());
    model.enable();
    for (int t = 1; t <= 3; ++t) {
      step();
      assert(model.multichannel_count() == 2 && fresh[0] == (t == 3) && fresh[0] == fresh[1]);
    }
  }
  assert(owner.expired());
}

void check_fallback(size_t failure) {
  // Start with a partial stride. Reject a shape mismatch or fail a bank allocation.
  auto fb = delay_graph(3, failure == 0);
  WakeWordModel model("word", fb.data(), fb.size(), 120, 3, "word", HOST_ARENA, true, false);
  Features features{};
  features.fill(127);
  bool fresh[3]{};
  DetectionEvent events[3]{};
  assert(model.perform_streaming_inference(features.data()));
  fail_at = failure ? allocations + failure : 0;
  for (int t = 2; t <= 12; ++t) {
    const auto old = allocations;
    assert(model.perform_streaming_inference_multi(features.data(), 3, fresh, events));
    assert(model.multichannel_count() == 1);
    assert(fresh[0] == (t % 3 == 0) && !fresh[1] && !fresh[2]);
    if (fresh[0])
      assert(model.last_probability(0) == (t == 3 ? 37 : 255));
    if (t != 2)
      assert(old == allocations);
  }
  fail_at = 0;
  model.unload_model();
  model.unload_model();
  assert(!model.multichannel_count());
}

int main(int argc, char **argv) {
  const std::string mode = argv[1];
  if (mode == "scores") {
    for (int stride : {1, 2, 3, 5, 257})
      for (int channels : {1, 2, 3})
        compare(delay_graph(stride), channels, false);
    compare(delay_graph(3), 3, true);
  } else if (mode == "channels") {
    check_channels();
  } else if (mode == "reset") {
    check_reset();
    check_cooldown();
    for (int stride : {1, 3, 5})
      for (int window : {1, 5, 12})
        check_pauses(stride, window);
  } else if (mode == "runtime") {
    check_runtime();
  } else if (mode == "unsupported") {
    check_fallback(0);
  } else if (mode == "allocation") {
    check_fallback(1);
    check_fallback(2);
  } else {
    assert(mode == "compare" && argc == 3);
    std::ifstream in(argv[2], std::ios::binary);
    Bytes bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    assert(!bytes.empty());
    compare(bytes, 3, std::string(argv[2]).find("vad.tflite") != std::string::npos);
  }
}
"""
