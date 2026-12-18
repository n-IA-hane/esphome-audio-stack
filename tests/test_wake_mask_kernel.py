"""Check the production wake mask network against an independent arithmetic oracle."""

from pathlib import Path
import subprocess

import pytest

COMPONENT = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"


@pytest.mark.parametrize("s3", [False, True], ids=["scalar", "s3-dispatch"])
def test_wake_mask_logits(tmp_path, s3):
    core = tmp_path / "esphome/core"
    core.mkdir(parents=True)
    (core / "defines.h").touch()
    flags = ["-DUSE_ESP_AUDIO_STACK_WAKE_MASK"]
    if s3:
        flags.append("-DCONFIG_IDF_TARGET_ESP32S3=1")
        (tmp_path / "esp_nn.h").touch()
        (tmp_path / "common_functions.h").write_text(MAC_STUB)
    source = tmp_path / "probe.cpp"
    source.write_text(PROBE)
    binary = tmp_path / "probe"
    subprocess.run(
        [
            "g++", "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror",
            "-ffp-contract=off", "-fsanitize=address,undefined,float-cast-overflow", "-fno-sanitize-recover=all",
            *flags, "-I", tmp_path, "-I", COMPONENT, source, "-o", binary,
        ],
        check=True,
    )
    subprocess.run([binary], cwd=tmp_path, check=True, timeout=10)


# Exercise the S3 ABI and dispatch conditions on the host. The stub checks
# the operand contract that the hardware MAC requires, including the tail.
MAC_STUB = r"""
static int calls;
static const int *expected_codes;
static int32_t esp_nn_saturate8(int32_t v) {
  return v < -128 ? -128 : (v > 127 ? 127 : v);
}
static int32_t esp_nn_dot_s8_aligned_esp32s3(const int8_t *x, const int8_t *w, int32_t n) {
  assert(((uintptr_t(x) | uintptr_t(w)) & 15u) == 0);
  assert(n == 384 || n == 32);
  if (n == 384) {
    for (int i = 0; i < 372; ++i)
      assert(x[i] == expected_codes[i]);
    for (int i = 372; i < n; ++i)
      assert(x[i] == 0 && w[i] == 0);
  }
  ++calls;
  int32_t result = 0;
  for (int i = 0; i < n; ++i)
    result += int(x[i]) * int(w[i]);
  return result;
}
"""

PROBE = r"""
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <numeric>
#include "wake_mask_kernel.h"

using Kernel = esphome::esp_audio_stack::BandQ8<372, 32, 31>;
static_assert(Kernel::INPUT_STRIDE == 384 && Kernel::HIDDEN_STRIDE == 32);

void check(Kernel &kernel, const Kernel::Weights &w, const float *x, bool aligned) {
  // Compute unpadded dense products in double precision. Round to integer
  // codes at each quantization boundary using the standard library.
  int codes[372];
  for (int i = 0; i < 372; ++i) {
    double centered = i < 93 ? double(x[i]) - 16.0 : double(x[i]);
    codes[i] = std::clamp(std::lround(8.0 * centered), -128L, 127L);
  }
  double relu[32];
  for (int j = 0; j < 32; ++j) {
    double sum = std::inner_product(codes, codes + 372, w.w1 + 384*j, 0.0);
    relu[j] = std::max(0.0, sum * w.s1[j] + w.b1[j]);
  }
  double peak = *std::max_element(relu, relu + 32);
  int hidden[32];
  for (int j = 0; j < 32; ++j)
    hidden[j] = peak == 0 ? 0 : std::lround(127.0 * relu[j] / peak);

  float out[31];
#ifdef CONFIG_IDF_TARGET_ESP32S3
  calls = 0;
  expected_codes = codes;
#else
  (void) aligned;
#endif
  kernel.run(x, w, out);
#ifdef CONFIG_IDF_TARGET_ESP32S3
  expected_codes = nullptr;
  if (peak > 0)
    assert(calls == (aligned ? 63 : 0));
#endif
  for (int j = 0; j < 31; ++j) {
    double sum = std::inner_product(hidden, hidden + 32, w.w2 + j*32, 0.0);
    double expected = sum * w.s2[j] * peak / 127.0 + w.b2[j];
    assert(std::abs(out[j] - expected) < 1e-5 * (1.0 + std::abs(expected)));
    if (peak == 0)
      assert(out[j] == w.b2[j]);
  }
}

int main() {
  Kernel kernel;
  alignas(16) int8_t first[32*384+1]{}, second[31*32+1]{};
  float x[372]{}, b1[32]{}, s1[32]{}, b2[31]{}, s2[31]{};
  for (int offset : {0, 1}) {
    // Offset both matrices by one byte to require the bounded scalar fallback.
    int8_t *a = first + offset, *c = second + offset;
    std::fill_n(a, 32*384, 0);
    Kernel::Weights weights{a, b1, s1, c, b2, s2};
    for (int j = 0; j < 32; ++j) {
      b1[j] = (j-8)*0.5f;
      s1[j] = float(1 << (j % 3)) / 32768.0f;
      for (int i = 0; i < 372; ++i)
        a[j*384+i] = (i*7+j*11)%23 - 11;
    }
    for (int j = 0; j < 31; ++j) {
      b2[j] = (j-17)*0.25f;
      s2[j] = (j+1)/2048.0f;
      for (int i = 0; i < 32; ++i)
        c[j*32+i] = (i*13+j*3)%29 - 14;
    }
    std::fill_n(x, 372, 0.0f);
    check(kernel, weights, x, !offset);  // Silence still has centered log-power inputs.
    for (int i = 0; i < 372; ++i)
      x[i] = (i*31%151 - 75)/16.0f + (i < 93 ? 16.0f : 0.0f);
    x[0] = 100.0f;
    x[92] = 15.9375f;
    x[93] = 0.0625f;
    x[94] = -0.0625f;
    x[371] = -100.0f;
    check(kernel, weights, x, !offset);
    std::fill_n(b1, 32, -1024.0f);
    check(kernel, weights, x, !offset);  // Inactive hidden layer after an active hop.
    // A tiny positive peak can overflow 127 / peak even when every parameter is finite.
    std::fill_n(a, 32*384, 0);
    b1[0] = 1.e-37f;
    check(kernel, weights, x, !offset);
  }
}
"""
