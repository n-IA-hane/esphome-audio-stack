"""Run the call-only streaming adapter with a deterministic block processor."""

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / "esphome/components/esp_audio_stack"


def test_optional_tx_nsnet_has_no_sdk_dependency_when_omitted(tmp_path):
    subprocess.run(
        ["g++", "-std=c++17", "-I", str(AUDIO), "-x", "c++", "-fsyntax-only", "-"],
        input='#include "tx_nsnet.h"\n', text=True, check=True, cwd=tmp_path,
    )


def test_tx_nsnet_handles_packet_boundaries_and_new_calls(tmp_path):
    (tmp_path / "esp_heap_caps.h").write_text("""
#include <cstdlib>
#define MALLOC_CAP_SPIRAM 1
#define heap_caps_free free
#define heap_caps_calloc(n,s,c) calloc(n,s)
""")
    (tmp_path / "esp_nsn_models.h").write_text("""
struct esp_nsn_data_t {};
struct esp_nsn_iface_t {
  esp_nsn_data_t *(*create)(char *);
  int (*get_samp_chunksize)(esp_nsn_data_t *);
  int (*process)(esp_nsn_data_t *, int16_t *, int16_t *);
  int (*get_samp_rate)(esp_nsn_data_t *);
  void (*destroy)(esp_nsn_data_t *);
};
const esp_nsn_iface_t *esp_nsnet_handle_from_name(char *);
""")
    (tmp_path / "run.cpp").write_text(r"""
#include <cassert>
#include <vector>
#include "tx_nsnet.h"
static int hop, calls, live;
static bool fail;
static esp_nsn_data_t model;
extern "C" char *audio_stack_tx_model() { static char name[]="test"; return name; }
extern "C" const esp_nsn_iface_t *esp_nsnet_handle_from_name(char *) {
  static esp_nsn_iface_t api{
    [](char *) { assert(live++==0); return &model; },
    [](auto *) { return hop; },
    [](auto *,int16_t *src,int16_t *dst) {
      ++calls;
      for (int i=0;i<hop;i++) dst[i]=-src[i];
      return fail?-1:0;
    },
    [](auto *) { return 16000; },
    [](auto *) { assert(--live==0); }
  };
  return &api;
}
int main() {
  esphome::esp_audio_stack::TxNsNet filter;
  assert(filter.prepare());
  for(int n:{256,512}) {
    hop=n;
    int pos=0;
    for(int count:{80,160,320,480,640,960,160,320}) {
      std::vector<int16_t> pcm(count);
      for(int i=0;i<count;i++) pcm[i]=1+pos+i;
      assert(filter.process(pcm.data(),count,10));
      for(int i=0;i<count;i++,pos++) assert(pcm[i]==(pos<n?0:n-pos-1));
    }
    assert(calls==pos/n);
    std::vector<int16_t> clean(2*n,3);
    assert(filter.process(clean.data(),clean.size(),11));
    for(int i=0;i<2*n;i++)assert(clean[i]==(i<n?0:-3));
    fail=true;
    assert(!filter.process(clean.data(),n,11));
    assert(!live);
    int16_t sample=88;
    assert(filter.process(&sample,1,11)&&sample==88);
    fail=false;
    filter.end_stream();
    calls=0;
  }
  filter.release();
  assert(!live);
}
""")
    subprocess.run(
        ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-DUSE_AUDIO_STACK_TX_NSNET",
         "-I", str(AUDIO), "-I", str(tmp_path), "run.cpp", "-o", "run"],
        cwd=tmp_path, check=True,
    )
    subprocess.run([str(tmp_path / "run")], check=True)
