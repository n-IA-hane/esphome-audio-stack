"""Run the production AFE result callback with and without the mono NS adapter."""

from pathlib import Path
import subprocess

import pytest

AFE = Path(__file__).resolve().parents[1] / "esphome/components/esp_afe"


@pytest.mark.parametrize("enabled", [False, True])
def test_mono_ns_fetch_boundaries_and_lifecycle(tmp_path, enabled):
    stream = (AFE / "afe_stream.cpp").read_text()
    start = stream.index("void EspAfe::manager_result_cb_(")
    callback = stream[start : stream.index("\n}", start) + 2]
    # The disabled build must not depend on the vendor header or library.
    if enabled:
        (tmp_path / "esp_ns.h").write_text(r"""
using ns_handle_t = void *;
static bool fail_create;
static int created, destroyed, processed;
ns_handle_t ns_pro_create(int ms, int mode, int rate) {
  assert(ms == 10 && mode == 1 && rate == 16000);
  assert(created == destroyed);
  if (fail_create) return nullptr;
  ++created;
  return &created;
}
void ns_destroy(ns_handle_t h) {
  assert(h == &created && created == destroyed + 1);
  ++destroyed;
}
void ns_process(ns_handle_t h, int16_t *in, int16_t *out) {
  assert(h == &created && created == destroyed + 1);
  ++processed;
  for (int i = 0; i < 160; ++i) out[i] = in[i] + 1;
}
""")
    source = tmp_path / "ns.cpp"
    source.write_text(
        r"""
#include <atomic>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <numeric>
#include <vector>
#include "post_afe_ns.h"

namespace esphome::esp_afe {
constexpr int ESP_FAIL = -1, VAD_SPEECH = 1;
struct afe_fetch_result_t {
  int16_t *data;
  int data_size, ret_value, vad_state;
};
struct esp_gmf_payload_t {
  uint8_t *buf;
  size_t valid_size, buf_length;
};
struct EspAfe {
  std::atomic<bool> drain_request_{false}, vad_enabled_{false}, voice_present_{false};
  bool accepting_processing_() const { return true; }
#ifdef USE_ESP_AFE_P4_MONO_NS
  PostAfeNs post_ns_;
#endif
  std::vector<int16_t> received;
  std::vector<size_t> sizes;
  void gmf_output_release_(esp_gmf_payload_t *p, int) {
    assert(p->valid_size == p->buf_length);
    auto *pcm = reinterpret_cast<int16_t *>(p->buf);
    received.insert(received.end(), pcm, pcm + p->valid_size / sizeof(int16_t));
    sizes.push_back(p->valid_size);
  }
  static void manager_result_cb_(afe_fetch_result_t *, void *);
  void feed(int first, int count) {
    std::vector<int16_t> input(count);
    std::iota(input.begin(), input.end(), first);
    afe_fetch_result_t result{input.data(), count * 2, 0, 0};
    manager_result_cb_(&result, this);
  }
};
"""
        + callback
        + r"""
}
using namespace esphome::esp_afe;

void check_stream() {
  EspAfe afe;
  afe.feed(42, 512);
  assert(afe.sizes == std::vector<size_t>{1024});
  assert(afe.received.front() == 42 && afe.received.back() == 553);
#ifdef USE_ESP_AFE_P4_MONO_NS
  afe.received.clear();
  afe.sizes.clear();
  auto &ns = afe.post_ns_;
  assert(!ns.active() && ns.prepare() && ns.active());
  int total = 0;
  for (int count : {159, 1, 512, 1024, 256, 128}) {
    afe.feed(total, count);
    total += count;
    assert(processed == total / 160);
    assert(afe.sizes == std::vector<size_t>(processed, 320));
    assert(afe.received.size() == afe.sizes.size() * 160);
    for (size_t i = 0; i < afe.received.size(); ++i)
      assert(afe.received[i] == static_cast<int>(i + 1));
  }
  assert(total % 160 == 0);
  afe.feed(-500, 159);
  ns.reset();
  afe.feed(3000, 160);
  assert(afe.received.at(total) == 3001 && afe.received.back() == 3160);
  afe.feed(-500, 159);
  fail_create = true;
  assert(!ns.prepare() && !ns.active() && destroyed == 1);
  ns.release();
  assert(destroyed == 1);
  fail_create = false;
  assert(ns.prepare());
  afe.feed(4000, 160);
  assert(afe.received.at(total + 160) == 4001 && afe.received.back() == 4160);
  afe.feed(-500, 159);
  ns.release();
  afe.feed(5000, 256);
  assert(afe.sizes.back() == 512 && afe.received.at(total + 320) == 5000);
  assert(ns.prepare());
  afe.feed(6000, 160);
  assert(afe.received.at(total + 576) == 6001 && afe.received.back() == 6160);
#endif
}
int main() {
  check_stream();
#ifdef USE_ESP_AFE_P4_MONO_NS
  assert(created == 3 && destroyed == created);
#endif
}
"""
    )
    binary = tmp_path / "ns"
    flags = ["-DUSE_ESP_AFE_P4_MONO_NS"] if enabled else []
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-Wall",
            "-Wextra",
            "-Werror",
            *flags,
            "-I",
            str(tmp_path),
            "-I",
            str(AFE),
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
    )
    subprocess.run([str(binary)], check=True)
