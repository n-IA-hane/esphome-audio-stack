"""Compare the shared streaming frontend to independent ESPHome feature extractors."""

import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORK = ROOT / "optional/components/micro_wake_word"


def test_multichannel_frontend(tmp_path):
    if not (source := os.environ.get("MWW_FEATURES_SOURCE")):
        pytest.skip("set MWW_FEATURES_SOURCE to esp-micro-speech-features 1.2.3")
    source = Path(source).resolve()
    (tmp_path / "esp_heap_caps.h").write_text(
        "#include <stdlib.h>\n#define heap_caps_malloc(count,caps) malloc(count)\n"
    )
    flags = ["-O1", "-fwrapv", "-I.", f"-I{source / 'include'}", f"-I{source / 'src'}", "-fsanitize=address"]
    subprocess.run(
        ["cc", "-std=gnu17", *flags, "-c", *sorted((source / "src").glob("*.c"))], cwd=tmp_path, check=True
    )
    component = (FORK / "micro_wake_word.cpp").read_text()
    start = component.index("bool MicroWakeWord::generate_features_(")
    body = component[start : component.index("\n}", start) + 2].replace("MicroWakeWord::", "")
    init = component[component.index("  this->frontend_config_.window.size_ms") : component.index("  this->event_group_ =")]
    init = init.replace("this->frontend_config_", "cfg").replace("this->features_step_size_", "step")
    (tmp_path / "check.cpp").write_text(HARNESS.replace("// CONFIG", init).replace("// GENERATE", body))
    subprocess.run(
        ["g++", "-std=c++20", *flags, f"-I{FORK}", "check.cpp", *tmp_path.glob("*.o"), "-o", "check"],
        cwd=tmp_path, check=True,
    )
    subprocess.run([tmp_path / "check"], cwd=tmp_path, check=True, timeout=18)


HARNESS = r"""
#define USE_MWW_MULTICHANNEL
#define USE_ESP32
#include "channel_frontend.h"
#include <frontend_util.h>
#include <cassert>
#include <random>
using namespace esphome::micro_wake_word;
using std::clamp;
// GENERATE

void compare(int channels, int step, bool fallback) {
  FrontendConfig cfg{};
  // CONFIG
  FrontendState primary{}, independent[3]{};
  assert(FrontendPopulateState(&cfg, &primary, 16000));
  for (int c=0; c<channels; ++c) assert(FrontendPopulateState(&cfg, independent+c, 16000));
  ChannelHistory history[2]{};
  ChannelFrontend frontend;
  std::mt19937 rand(77);
  unsigned slices=0;
  for (int segment=0; segment<2; ++segment) {
    FrontendReset(&primary);
    for (int c=0; c<channels; ++c) FrontendReset(independent+c);
    frontend.reset();
    for (size_t pos=0; pos<64231;) {
      const size_t n=1+rand()%137;
      int16_t input[137*3]{}, mono[137]{};
      for (size_t j=0;j<n;++j) {
        for(int c=0;c<channels;++c)
          input[j*channels+c]=c>0 && pos+j<10001 ? input[j*channels] : int16_t(rand());
      }
      size_t used=0;bool emitted=false;
      int8_t output[3*PREPROCESSOR_FEATURE_SIZE]{};
      assert(frontend.process(primary,fallback ? nullptr : history,input,n,channels,output,used,emitted,generate_features_));
      assert(used>0 && used<=n);
      for (int c=0;c<channels;++c) {
        for(size_t j=0;j<used;++j) mono[j]=input[j*channels+c];
        size_t consumed=0;
        int8_t expected[PREPROCESSOR_FEATURE_SIZE]{};
        assert(generate_features_(independent[c],mono,used,expected,&consumed)==emitted && consumed==used);
        if (emitted && (!fallback || !c)) {
          assert(!memcmp(expected,output+(frontend.shared()?0:c)*PREPROCESSOR_FEATURE_SIZE,sizeof(expected)));
          ++slices;
        }
      }
      pos+=used;
      if (pos<10001 || fallback) assert(frontend.shared());
      if (pos>11000 && !fallback) assert(!frontend.shared());
    }
  }
  assert(slices>200);
  // An idle merge must reach the model before a new difference forks the frontends.
  frontend.reset();
  frontend.set_merge_idle(true);
  FrontendReset(&primary);
  bool merged=false;
  for (size_t block=0;block<3000 && !merged;++block) {
    int16_t input[37*3]{};
    input[1]=block==0 ? 910 : 0;
    int8_t output[3*PREPROCESSOR_FEATURE_SIZE]{};
    size_t used=0; bool emitted=false;
    assert(frontend.process(primary,history,input,37,channels,output,used,emitted,generate_features_));
    merged=frontend.shared();
    if (merged) assert(emitted);
  }
  assert(merged);
  FrontendFreeStateContents(&primary);
  for (int c=0; c<channels; ++c) FrontendFreeStateContents(independent+c);
}
int main() {
  for(int n: {2,3})
    for(int step: {10,15,20,30})
      for(bool fallback: {true,false}) compare(n,step,fallback);
}
"""
