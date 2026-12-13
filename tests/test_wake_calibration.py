"""Run the production calibration, playback and fit with a deterministic host scheduler."""

from pathlib import Path
import shutil
import subprocess

import pytest

DSP = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"


@pytest.fixture(scope="module", params=[False, True], ids=["standard", "p4-mono"])
def calibration(tmp_path_factory, request):
    root = tmp_path_factory.mktemp("wake-calibration")
    # Keep the TU intact. Only the hardware, preferences, RTOS and the
    # consumer of a completed profile are replaced at the include boundary.
    shutil.copyfile(DSP / "wake_calibration.cpp", root / "wake_calibration.cpp")
    for header in (
        "esphome/core/hal.h",
        "esphome/core/helpers.h",
        "esphome/core/preferences.h",
        "esphome/components/speaker/speaker.h",
        "esp_heap_caps.h",
        "freertos/idf_additions.h",
        "freertos/FreeRTOS.h",
        "freertos/task.h",
    ):
        path = root / header
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (root / "esphome/core/defines.h").write_text(PLATFORM + ("\n#define USE_ESP_AFE_P4_MONO_NS\n" if request.param else ""))
    (root / "esp_audio_stack.h").write_text(STACK)
    (root / "test.cpp").write_text(HARNESS)
    binary = root / "test"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            f"-I{root}",
            f"-I{DSP}",
            root / "test.cpp",
            "-o",
            binary,
        ],
        check=True,
    )
    return binary


@pytest.mark.parametrize(
    "case", ["capture", "cancel", "reject", "master", "storage", "sync_error", "route"]
)
def test_wake_calibration(calibration, case):
    subprocess.run([calibration, case], cwd=calibration.parent, check=True, timeout=15)


PLATFORM = r"""
#pragma once
#define USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <map>
#include <random>
#include <set>
#include <string_view>
#include <vector>
#define ESP_LOGI(tag, ...) ((void)tag)
#define ESP_LOGW(tag, ...) ((void)tag)
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;
static bool no_memory=false;
static std::set<void *> allocations;
void *heap_caps_aligned_alloc(size_t alignment, size_t size, int) {
  if (no_memory) return nullptr;
  auto *p = std::aligned_alloc(alignment,(size+alignment-1)/alignment*alignment);
  assert(p && allocations.insert(p).second);
  return p;
}
void *heap_caps_malloc(size_t size, int caps) {
  return heap_caps_aligned_alloc(16,size,caps);
}
void heap_caps_free(void *p) {
  assert(allocations.erase(p)==1);
  std::free(p);
}

using TickType_t = uint32_t;
static uint32_t now=UINT32_MAX-900;
uint32_t millis() { return now; }
TickType_t xTaskGetTickCount() { return now; }
TickType_t pdMS_TO_TICKS(unsigned ms) { return ms; }
void vTaskDelay(unsigned ticks) { now += ticks; }
constexpr int pdPASS=1, pdTRUE=1, eSuspended=2;
struct Task {
  void (*entry)(void *);
  void *ctx;
  bool notified=false, suspended=false;
};
using TaskHandle_t=Task *;
static Task *worker=nullptr;
static bool task_failure=false;
int xTaskCreateWithCaps(void (*entry)(void *), const char *, unsigned, void *ctx, int, Task **out, int) {
  assert(!worker);
  if (task_failure) return 0;
  *out=worker=new Task{entry,ctx};
  return pdPASS;
}
struct Suspend {};
void vTaskSuspend(Task *) { throw Suspend{}; }
int eTaskGetState(Task *task) { return task->suspended ? eSuspended : 0; }
void xTaskNotifyGive(Task *task) { task->notified=true; }
int ulTaskNotifyTake(int, int) { return worker->notified; }
void vTaskDeleteWithCaps(Task *task) {
  assert(task==worker && task->suspended);
  delete worker;
  worker=nullptr;
}

namespace esphome {
using Bytes=std::vector<uint8_t>;
static std::map<unsigned,Bytes> flash, queued;
static bool drop_write=false, unrelated_error=false;
struct ESPPreferenceObject {
  unsigned key;
  template<class T> bool save(const T *p) {
    auto *b=reinterpret_cast<const uint8_t *>(p);
    queued[key]=Bytes(b,b+sizeof(T));
    return true;
  }
  template<class T> bool load(T *p) {
    auto &source=queued.count(key) ? queued : flash;
    if (!source.count(key) || source.at(key).size()!=sizeof(T)) return false;
    std::memcpy(p,source.at(key).data(),sizeof(T));
    return true;
  }
};
struct Preferences {
  template<class T> ESPPreferenceObject make_preference(unsigned key, bool durable) {
    assert(durable);
    return {key};
  }
  bool sync() {
    if (!drop_write) for (auto &item: queued) flash[item.first]=item.second;
    queued.clear();
    return !drop_write && !unrelated_error;
  }
};
static Preferences prefs, *global_preferences=&prefs;
uint32_t crc32(uint32_t crc, const uint8_t *data, size_t n) {
  while (n--) {
    crc ^= *data++;
    for (int i=0;i<8;i++) crc=(crc>>1)^((crc&1)?0xedb88320u:0);
  }
  return crc;
}
namespace audio {
struct AudioStreamInfo { AudioStreamInfo(int,int,int) {} };
}
namespace speaker {
struct Speaker {
  std::function<void(uint32_t,int64_t)> played;
  bool stopped=true, finishing=false, stopping=false;
  unsigned pending=0, starts=0;
  void add_audio_output_callback(decltype(played) f) { played=f; }
  bool is_stopped() const { return stopped; }
  bool is_running() const { return !stopped && !stopping; }
  bool has_buffered_data() const { return pending!=0; }
  bool get_pause_state() const { return false; }
  bool get_mute_state() const { return false; }
  float get_volume() const { return .6f; }
  void set_audio_stream_info(audio::AudioStreamInfo) {}
  void start() { assert(stopped); ++starts; stopped=finishing=stopping=false; }
  void finish() { finishing=true; }
  void stop() { stopping=true; }
  size_t play(const uint8_t *, size_t n, unsigned ticks) {
    assert(!ticks && is_running() && !finishing);
    pending+=n/2;
    return n;
  }
  void tick() {
    auto n=std::min(pending,48u*16);
    pending-=n;
    played(n,0);
    if (!pending && (finishing || stopping)) stopped=true;
  }
};
}
}
"""


STACK = r"""
#include "wake_calibration.h"
namespace esphome::esp_audio_stack {
struct ESPAudioStack {
  enum class HardwareGainState { GAIN_UNKNOWN, GAIN_READ_BACK };
  bool unknown=false, failed=false;
  float mic=12, ref=36, master=.6f;
  bool has_failed_session() const { return failed; }
  float get_master_volume() const { return master; }
  float get_hardware_gain(bool r) const { return r ? ref : mic; }
  HardwareGainState get_hardware_gain_state(bool r) const {
    return unknown && r ? HardwareGainState::GAIN_UNKNOWN : HardwareGainState::GAIN_READ_BACK;
  }
};
struct WakeFilter : WakeCalibration {
  WakeProfile current{};
  bool mute=false;
  float gain() const { return -1; }
  bool has_spectrum() const { return true; }
  bool muted() const { return mute; }
  void install(const WakeProfile &p) { current=p; }
};
}
"""


HARNESS = r"""
#include "wake_calibration.cpp"
using namespace esphome;
using namespace esphome::esp_audio_stack;

struct Rig : WakeFilter {
  ESPAudioStack stack;
  speaker::Speaker output;
  bool available=true;
  int processed_divisor=-1;
  std::mt19937 rng{17};
  explicit Rig(uint8_t ref=2) {
    configure_calibration(&stack,&output,[this]{return available;},0,1,ref);
    setup_calibration(*this);
  }
  std::string_view status() const { return calibration_status(); }
  bool frame(size_t count=256, bool silence=false) {
    int16_t a[512]{}, b[512]{}, r[512]{};
    if (!silence) for (size_t i=0;i<count;++i) {
      b[i]=int(rng()%4096)-2048;
      r[i]=int(rng()%4096)-2048;
      a[i]=(3*b[i]-r[i])/5+int(rng()%101)-50;
    }
    int16_t processed[512]{};
    if(processed_divisor>0)
      for(size_t i=0;i<count;++i) processed[i]=a[i]/processed_divisor;
    return calibration_frame(*this,a,b,r,count,processed_divisor<0?nullptr:processed);
  }
  void tick(size_t count=256, bool silence=false) {
    now+=16;
    output.tick();
    assert(frame(count,silence)==is_calibrating());
    calibration_loop();
  }
  void capture(size_t count=256, bool silence=false) {
    for (unsigned i=0;i<400 && !worker && is_calibrating();i++) tick(count,silence);
  }
  void compute() {
    assert(worker && !worker->suspended);
    try {
      worker->entry(worker->ctx);
      assert(false);
    } catch (Suspend &) {
      // The result is published but the task is still on its way out.
      calibration_loop();
      assert(worker && is_calibrating());
      worker->suspended=true;
      calibration_loop();
      assert(!worker);
    }
  }
  void run(bool silent_validation=false) {
    start_calibration();
    capture();
    assert(calibration_progress()==45);
    compute();
    assert(calibration_progress()==50);
    capture(256,silent_validation);
    assert(calibration_progress()==95);
    compute();
    assert(!is_calibrating() && queued.empty());
  }
};

void capture() {
  Rig rig;
  rig.start_calibration();
  for (int i=0;i<40;i++) rig.tick();
  assert(rig.calibration_progress()==0);
  for (int i=0;i<125;i++) rig.tick();
  assert(rig.calibration_progress()>=19 && rig.calibration_progress()<=20);
  rig.capture();
  rig.compute();
  rig.capture();
  rig.compute();
  assert(rig.output.starts==2 && rig.status()=="Calibrated" && flash.size()==1);
  // Only the audio consumer can install the new profile, at a frame boundary.
  assert(!rig.current.sequence && !rig.frame() && rig.current.sequence==1);
  assert(rig.current.gain==12 && rig.current.reference_gain==36);
  assert(rig.current.weights[48]>.57f && rig.current.weights[48]<.63f);
  assert(rig.current.weights[96+52]<-.17f && rig.current.weights[96+52]>-.23f);
  rig.start_calibration();
  rig.capture(255);
  assert(!worker && rig.status()=="Incomplete audio" && rig.current.sequence==1);
  rig.start_calibration();
  rig.capture(512);
  rig.compute();
  rig.capture(512);
  rig.compute();
  assert(rig.status()=="Calibrated" && !rig.frame() && rig.current.sequence==2);
}

void cancel() {
  Rig rig;
  rig.start_calibration();
  rig.tick();
  rig.cancel_calibration();
  rig.calibration_loop();
  assert(rig.is_calibrating() && rig.output.stopping && rig.frame());
  for (int i=0;i<10 && rig.is_calibrating();i++) rig.tick();
  assert(rig.output.stopped && !rig.is_calibrating() && rig.status()=="Cancelled");
  rig.start_calibration();
  rig.capture();
  rig.cancel_calibration();
  rig.calibration_loop();
  assert(worker && worker->notified && rig.frame());
  rig.compute();
  assert(!rig.is_calibrating() && rig.status()=="Cancelled" && flash.empty());
  rig.start_calibration();
  rig.tick();
  rig.cancel_calibration();
  now+=1999;
  rig.calibration_loop();
  assert(rig.is_calibrating() && rig.frame());
  now+=2;  // A non-responsive speaker must not pin the workspace forever.
  rig.calibration_loop();
  assert(!rig.is_calibrating() && allocations.size()==1);
}

void reject() {
  no_memory=true;
  Rig low;
  low.start_calibration();
  assert(low.status()=="No profile memory" && !low.output.starts);
  no_memory=false;
  Rig rig;
  rig.mute=true;
  rig.start_calibration();
  assert(!rig.is_calibrating() && !rig.output.starts);
  rig.mute=false;
  rig.stack.unknown=true;
  rig.start_calibration();
  assert(rig.status()=="Check codec gain");
  rig.stack.unknown=false;
  no_memory=true;
  rig.start_calibration();
  assert(rig.status()=="Insufficient PSRAM");
  no_memory=false;
  rig.start_calibration();
  rig.tick();
  rig.stack.ref=30;
  rig.capture();
  assert(rig.status()=="Gain changed" && !worker);
  rig.start_calibration();
  rig.tick();
  rig.available=false;
  rig.capture();
  assert(rig.status()=="Audio interrupted");
  rig.available=true;
  task_failure=true;
  rig.start_calibration();
  rig.capture();
  assert(rig.status()=="No worker memory" && !worker);
  assert(allocations.size()==1 && flash.empty());
}

void master() {
  Rig rig;
  rig.stack.master=0;
  rig.start_calibration();
  assert(!rig.is_calibrating() && !rig.output.starts);
  assert(rig.status()=="Raise master volume");
  rig.stack.master=.6f;
  rig.start_calibration();
  rig.tick();
  rig.stack.master=.3f;
  rig.capture();
  assert(!worker && !rig.is_calibrating() && rig.output.stopped);
  assert(rig.status()=="Volume changed");
}

void storage(bool other_key_error) {
  Rig rig;
  unrelated_error=other_key_error;
  rig.run();
  assert(rig.status()=="Calibrated" && !rig.frame() && rig.current.sequence==1);
  unrelated_error=false;
  auto first=flash;
  rig.run(true);
  assert(rig.status()=="Insufficient playback or missing channel");
  assert(flash==first && !rig.frame() && rig.current.sequence==1);
  drop_write=true;
  rig.run();
  assert(rig.status()=="Save failed" && flash==first && !rig.frame() && rig.current.sequence==1);
  drop_write=false;
  rig.run();
  assert(!rig.frame() && rig.current.sequence==2 && flash.size()==2);
  assert(Rig{}.current.sequence==2);
  assert(Rig{3}.current.sequence==0);
  for (auto &item:flash) if (!first.count(item.first)) item.second.back()^=1;
  assert(Rig{}.current.sequence==1);
}

void route() {
  for(int divisor : {8, 1, 0, -1}) {
    Rig rig;
    rig.processed_divisor=divisor;
    rig.run();
    assert(!rig.frame());
    assert(rig.status()=="Calibrated");
#ifdef USE_ESP_AFE_P4_MONO_NS
    assert((rig.current.version==WakeProfile::PROCESSED)==(divisor==8));
#else
    assert(rig.current.version==VERSION);
#endif
    assert(Rig{}.current.version==rig.current.version);
  }
}

int main(int argc, char **argv) {
  assert(argc==2);
  std::string_view name=argv[1];
  if (name=="capture") capture();
  else if (name=="cancel") cancel();
  else if (name=="reject") reject();
  else if (name=="storage") storage(false);
  else if (name=="sync_error") storage(true);
  else if (name=="master") master();
  else if (name=="route") route();
  else assert(false);
  assert(!worker);
  for (auto *p:allocations) std::free(p);  // Firmware lifetime profile slots.
}
"""
