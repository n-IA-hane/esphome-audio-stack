"""Exercise the production playback mask with a deterministic reference FFT."""

from pathlib import Path
import subprocess


COMPONENT = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"


def test_wake_band_mask_stream_and_fallback(tmp_path):
    core = tmp_path / "esphome/core"
    core.mkdir(parents=True)
    (core / "defines.h").write_text("#define USE_ESP_AUDIO_STACK_WAKE_MASK\n")
    (tmp_path / "esp_heap_caps.h").write_text(HEAP)
    (tmp_path / "dl_rfft.h").write_text(FFT)
    source, binary = tmp_path / "mask.cpp", tmp_path / "mask"
    source.write_text(PROBE)
    subprocess.run(
        [
            "g++", "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined,float-cast-overflow", "-fno-sanitize-recover=all",
            "-I", tmp_path, "-I", COMPONENT, source, "-o", binary,
        ],
        check=True, timeout=30,
    )
    subprocess.run([binary], check=True, timeout=10)


HEAP = r"""
#include <cassert>
#include <cstdlib>
constexpr int MALLOC_CAP_SPIRAM = 1, MALLOC_CAP_8BIT = 2;
static int allocations, releases;
static bool oom = true;
void *heap_caps_aligned_alloc(size_t alignment, size_t size, int caps) {
  assert(alignment == 16 && size <= 7 * 1024 && caps == (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  ++allocations;
  return oom ? nullptr : std::aligned_alloc(alignment, size);
}
void heap_caps_free(void *p) {
  assert(p);
  ++releases;
  std::free(p);
}
"""

FFT = r"""
#include <cassert>
constexpr int ESP_OK = 0;
struct dl_fft_f32_t { int hop, calls; float dc; bool fail; };
float window_at(int i) { return (i+1) / 256.f; }
int dl_rfft_f32_run(dl_fft_f32_t *fft, float *spectrum) {
  assert(reinterpret_cast<uintptr_t>(spectrum) % 16 == 0);
  ++fft->calls;
  for (int i = 0; i < 256; ++i) {
    // At hop n the current input begins at n*128. Observe the actual
    // ramp after one hop of overlap and 47 samples of acoustic delay.
    int pos = fft->hop * 128 + i - 128 - 47;
    assert(spectrum[i] == (pos < 0 ? 0.f : (pos+1) * window_at(i)));
  }
  std::fill_n(spectrum, 256, 0.f);
  spectrum[0] = fft->dc;
  spectrum[1] = 100.f;  // A separate Nyquist value must not enter the DC band.
  return fft->fail ? -1 : ESP_OK;
}
"""

PROBE = r"""
#include <array>
#include "wake_band_mask.h"
using Mask = esphome::esp_audio_stack::WakeBandMask;
static_assert(sizeof(Mask) <= 128);  // Large buffers belong to the optional PSRAM allocation.

int main() {
  alignas(16) static int8_t w1[32*384]{}, w2[31*32]{};
  float b1[32]{}, b2[31]{}, s1[32], s2[31];
  std::fill_n(s1, 32, .125f);
  std::fill_n(s2, 31, 1.f);
  // Only the seven-hop reference DC delta drives the first output.
  // A 0 -> 4 change gives round(8 * log(1 + 16/2)) = 18.
  w1[11*31] = w2[0] = 1;
  b2[30] = std::log(3.f);
  b2[2] = b2[3] = -8.f;
  {
    Mask mask;
    mask.configure(42, .08f, {w1,b1,s1,w2,b2,s2});
    auto hop = [&](int n, bool high, bool delta, bool first=false, bool fail=false) {
      dl_fft_f32_t fft{n,0,high ? 4.f : 0.f,fail};
      std::array<float,256> signal{}, monitor{}, window{};
      int16_t ref[128];
      for (int j=0; j<128; ++j) ref[j] = n*128+j+1;
      for (int j=0; j<256; ++j) { signal[j] = j+1.f; window[j] = window_at(j); }
      const auto original = signal;
      mask.process(signal.data(), monitor.data(), ref, window.data(), &fft, first);
      assert(fft.calls == int(mask.active()));
      if (fail || !mask.active()) {
        assert(signal == original);
        return;
      }
      const float dc = delta ? 1.f/(1.f+std::exp(-2.25f)) : .5f;
      assert(std::abs(signal[0]-dc) < 1e-5f && std::abs(signal[1]-1.5f) < 1e-5f);
      for (int i : {2,3})
        assert(std::abs(signal[i]/original[i] - (.75f*dc+.125f)) < 1e-5f);
      assert(std::abs(signal[10]/original[10]-.08f) < 1e-5f);
      assert(signal[60] == original[60]*.5f);
    };
    mask.select_profile(41);
    assert(!mask.prepare() && !mask.active() && allocations == 0);
    hop(0,false,false);
    mask.select_profile(42);
    assert(!mask.active() && !mask.prepare() && allocations == 1);
    hop(0,false,false);
    oom = false;
    assert(mask.prepare() && mask.active() && mask.prepare() && allocations == 2);
    hop(0,false,false);
    for (int n=1; n<=7; ++n) hop(n,true,true);
    hop(8,true,false);  // History wrapped. The older DC value is now 4.
    hop(0,false,false,true);
    hop(1,true,true);
    hop(2,true,false,false,true);
    hop(0,true,false);  // Failed FFT invalidated both overlap and feature history.
    hop(0,false,false,true);
    mask.select_profile(43);
    assert(!mask.active());
    hop(1,true,false);
    mask.select_profile(42);
    assert(mask.active());
    hop(0,true,false);  // Matching profile restored without stale audio.
    assert(allocations == 2 && releases == 0);
  }
  assert(releases == 1);
}
"""
