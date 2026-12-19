"""Compare the shared streaming frontend to independent ESPHome feature extractors."""

import os
from pathlib import Path
import subprocess

import pytest

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]
FORK = ROOT / "optional/components/micro_wake_word"


def test_multichannel_frontend(tmp_path):
    if not (source := os.environ.get("MWW_FEATURES_SOURCE")):
        pytest.skip("set MWW_FEATURES_SOURCE to esp-micro-speech-features 1.2.3")
    source = Path(source).resolve()
    (tmp_path / "esp_heap_caps.h").write_text(
        "#include <stdlib.h>\n#define heap_caps_malloc(count,caps) malloc(count)\n"
    )
    flags = [
        "-O1",
        "-fwrapv",
        "-I.",
        f"-I{source / 'include'}",
        f"-I{source / 'src'}",
        "-fsanitize=address",
    ]
    subprocess.run(
        ["cc", "-std=gnu17", *flags, "-c", *sorted((source / "src").glob("*.c"))],
        cwd=tmp_path,
        check=True,
    )
    component = (FORK / "micro_wake_word.cpp").read_text()
    start = component.index("bool MicroWakeWord::generate_features_(")
    body = component[start : component.index("\n}", start) + 2].replace(
        "MicroWakeWord::", ""
    )
    init = component[
        component.index("  this->frontend_config_.window.size_ms") : component.index(
            "  this->event_group_ ="
        )
    ]
    init = init.replace("this->frontend_config_", "cfg").replace(
        "this->features_step_size_", "step"
    )
    process = method(
        (FORK / "channel_detection.cpp").read_text(),
        "bool MicroWakeWord::process_channels_(",
    )
    for label, runner in (
        ("normal", HARNESS),
        ("frequency", FREQUENCY.replace("// PROCESS", process)),
        ("adaptive", "#define USE_MWW_PAUSE_VIEW\n" + FREQUENCY.replace("// PROCESS", process)),
    ):
        (tmp_path / "check.cpp").write_text(
            runner.replace("// CONFIG", init).replace("// GENERATE", body)
        )
        subprocess.run(
            [
                "g++",
                "-std=c++20",
                *flags,
                f"-I{FORK}",
                "check.cpp",
                *tmp_path.glob("*.o"),
                "-o",
                label,
            ],
            cwd=tmp_path,
            check=True,
        )
        subprocess.run([tmp_path / label], cwd=tmp_path, check=True, timeout=18)


HARNESS = r"""
#define USE_MWW_MULTICHANNEL
#define USE_ESP32
#include "channel_frontend.h"
#include <cmath>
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

FREQUENCY = r"""
#define USE_MWW_MULTICHANNEL
#define USE_MWW_FREQUENCY_VIEW
#define USE_ESP32
#include "channel_frontend.h"
#include <cmath>
#include <frontend_util.h>
#include <cassert>
#include <random>
#include <vector>
using namespace esphome::micro_wake_word;
using std::clamp;
// GENERATE
size_t transforms{};
struct MicroWakeWord {
  static constexpr size_t width = PREPROCESSOR_FEATURE_SIZE;
  bool primary_only_{false};
  uint8_t input_channels_{2}, features_step_size_{10};
  FrontendState frontend_state_{};
  ChannelFrontend channels_;
  std::vector<std::array<int8_t,width>> reference;
  bool process_channels_(const int16_t*,size_t,size_t&);
  static bool generate_features_(FrontendState &state,const int16_t *pcm,size_t n,int8_t *features,size_t *used) {
    auto emitted=::generate_features_(state,pcm,n,features,used);
    transforms+=emitted;
    return emitted;
  }
  bool classify_channels_(const int8_t *f,bool shared){
    const size_t n=reference.size();
    assert(!shared);
    assert(n && !memcmp(f,reference.back().data(),width));
    const double lo=std::log1p(FILTERBANK_LOWER_BAND_LIMIT/700.);
    const double hi=std::log1p(FILTERBANK_UPPER_BAND_LIMIT/700.);
    const double step=(hi-lo)/(width+1);
    for(size_t i=0;i<width;++i){
      double hz=700*std::expm1(lo+(i+1)*step);
      auto index=std::lround((std::log1p(hz/(700*.80))-lo)/step)-1;
      assert(f[width+i]==reference.back()[std::clamp<long>(index,0,width-1)]);
    }
    return true;
  }
};
// PROCESS
#ifdef USE_MWW_PAUSE_VIEW
void check_phrase() {
  ChannelFrontend frontend;
  auto &view = frontend.pauses;
  int8_t samples[40], mapped[40];
  auto feed = [&](int n, int8_t value, bool playback=false) {
    std::fill_n(samples,40,value);
    while(n--) view.update(samples,10,playback);
  };
  feed(200,-128);
  assert(view.shared() && !view.eligible());
  feed(2,100);
  assert(view.shared());  // An isolated impulse cannot open the alternate history.
  feed(6,100);
  assert(!view.shared() && !view.eligible());
  feed(9,-128);
  assert(!view.hold(30));
  feed(3,-128);
  assert(view.hold(30) && !view.hold(50));
  feed(3,-128);
  assert(view.hold(30));
  feed(3,-128);
  assert(!view.hold(30));
  feed(5,127);
  assert(!view.eligible());
  feed(1,127);
  assert(view.eligible() && !view.shared() && !view.hold(30));
  feed(55,-128);
  assert(!view.eligible() && view.shared());
  feed(1,20,true);
  assert(view.restart() && !view.shared() && !view.hold(30) && view.eligible());
  feed(1,20,true);
  assert(!view.restart());
  feed(1,20);
  assert(view.restart() && view.shared() && !view.eligible());
  feed(24,-128);
  feed(8,100);
  feed(17,-128);
  feed(8,127);
  assert(!view.eligible());  // A short hesitation is insufficient.
  frontend.reset();
  assert(view.shared() && !view.eligible());
  for (int i=0;i<40;++i) samples[i]=int8_t(i);
  view.map(samples,mapped);
  auto lo=std::log1p(FILTERBANK_LOWER_BAND_LIMIT/700.);
  auto interval=(std::log1p(FILTERBANK_UPPER_BAND_LIMIT/700.)-lo)/41.;
  for(int i=0;i<40;++i) {
    auto hz=700*std::expm1(lo+(i+1)*interval);
    auto src=std::lround((std::log1p(hz/(700*.90))-lo)/interval)-1;
    assert(mapped[i]==std::clamp<long>(src,0,39));
  }
}
#endif
int main(){
#ifdef USE_MWW_PAUSE_VIEW
  check_phrase();
#endif
  for(int step: {10,20}){
    FrontendConfig cfg{};
    // CONFIG
    MicroWakeWord m;
    m.features_step_size_=step;
    FrontendState mono{};
    assert(FrontendPopulateState(&cfg,&m.frontend_state_,16000));
    assert(FrontendPopulateState(&cfg,&mono,16000));
    std::mt19937 rnd(23);
    transforms=0;
    for(int k=0;k<2000;++k){
      int16_t pcm[94],input[47];
      for(unsigned j=0;j<47;++j){pcm[2*j]=input[j]=int16_t(rnd());pcm[2*j+1]=int16_t(rnd());}
      std::array<int8_t,PREPROCESSOR_FEATURE_SIZE> f;
      size_t used=0,expected=0;
      if(generate_features_(mono,input,47,f.data(),&expected))m.reference.push_back(f);
      assert(m.process_channels_(pcm,47,used)&&used==expected);
    }
    assert(transforms==m.reference.size() && transforms>200);
    FrontendFreeStateContents(&mono);
    FrontendFreeStateContents(&m.frontend_state_);
  }
}
"""
