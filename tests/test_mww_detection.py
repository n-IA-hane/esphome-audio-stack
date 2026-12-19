"""Feed competing events to the actual multichannel dispatcher."""

from pathlib import Path
import subprocess

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]
FORK = ROOT / "optional/components/micro_wake_word"


def test_one_detection_and_same_channel_vad(tmp_path):
    source = (FORK / "channel_detection.cpp").read_text()
    unit = tmp_path / "events.cpp"
    unit.write_text(
        HARNESS + method(source, "bool MicroWakeWord::classify_channels_(") + CHECKS
    )
    exe = tmp_path / "events"
    subprocess.run(
        ["g++", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2", unit, "-o", exe],
        check=True,
    )
    subprocess.run([exe], cwd=tmp_path, check=True, timeout=5)


def test_frequency_views_share_the_primary_vad(tmp_path):
    source = (FORK / "channel_detection.cpp").read_text()
    unit = tmp_path / "frequency.cpp"
    unit.write_text(
        "#define USE_MWW_FREQUENCY_VIEW\n" + HARNESS
        + method(source, "bool MicroWakeWord::classify_channels_(")
        + FREQUENCY
    )
    exe = tmp_path / "frequency"
    subprocess.run(
        ["g++", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2", unit, "-o", exe],
        check=True,
    )
    subprocess.run([exe], cwd=tmp_path, check=True, timeout=5)


HARNESS = r"""
#include <cassert>
#include <algorithm>
#include <cstdint>
#include <vector>
#define USE_MICRO_WAKE_WORD_VAD
#define ESP_LOGW(...) ((void)0)
static constexpr int pdTRUE = 1;
struct ChannelFrontend { static constexpr int MAX_INPUTS=3; };
struct DetectionEvent {
  bool detected{};
  uint8_t average_probability{};
  uint8_t channel{};
};
struct Model {
  DetectionEvent outputs[3]{};
  bool active{true}, fresh{true}, ok{true};
  unsigned lanes{3}, resets{};
  bool prepared{true};
  unsigned releases{};
  unsigned inputs{};
  bool prepare_primary() const { return prepared; }
  void release_channels() { ++releases; }
  bool is_enabled() const { return active; }
  unsigned multichannel_count() const { return lanes; }
  void reset_all_probabilities() { ++resets; }
  bool perform_streaming_inference_multi(const int8_t*, unsigned n, bool* issued,
                                         DetectionEvent* events, bool shared) {
    inputs=n;
    for(unsigned i=0;i<n;++i) {
      issued[i]=active && fresh && i<lanes && (!shared || !i);
      events[i]=issued[i] ? outputs[i] : DetectionEvent{};
    }
    return ok;
  }
};
struct Queue { bool available{true}; uint8_t channel{}; std::vector<uint8_t> heard{}; };
int xQueueSend(Queue*q,DetectionEvent*ev,int wait) {
  assert(wait==0);
  if(!q->available)return 0;
  q->channel=ev->channel;
  q->heard.push_back(ev->average_probability);
  return pdTRUE;
}
struct Application { unsigned calls{}; void wake_loop_threadsafe(){++calls;} } App;
struct MicroWakeWord {
  bool primary_only_{false},vad_state_{false},voice_[3]{};
  uint8_t input_channels_{3};
  Queue *detection_queue_;
  Model *vad_model_;
  std::vector<Model*> wake_word_models_;
  bool classify_channels_(const int8_t*,bool);
};
"""

CHECKS = r"""
int main() {
  Queue q;
  Model vad, one, two;
  MicroWakeWord m;
  m.detection_queue_=&q;
  m.vad_model_=&vad;
  m.wake_word_models_={&one,&two};
  vad.outputs[1]={true,201};
  one.outputs[0]={true,249};
  one.outputs[1]={true,231};
  one.outputs[2]={true,253};
  auto classify=[&](bool shared=false){assert(m.classify_channels_(nullptr,shared));};
  classify();
  assert(q.heard.size()==1 && q.heard[0]==231 && q.channel==1 && one.resets==1 && two.resets==0 && App.calls==1);
  // A fresh prediction for only the wake word uses the last matching VAD frame.
  vad.fresh=false;
  classify();
  assert(q.heard.size()==2 && q.heard.back()==231 && m.vad_state_);
  vad.fresh=true;
  vad.outputs[1].detected=false;
  classify();
  assert(!m.vad_state_ && q.heard.size()==2);
  vad.active=false;
  classify();
  assert(q.heard.size()==3 && q.heard.back()==253 && q.channel==2);
  classify(true);
  assert(q.heard.size()==4 && q.heard.back()==249 && q.channel==0);
  one.active=false;
  two.outputs[2]={true,198};
  classify();
  assert(q.heard.size()==5 && q.heard.back()==198 && two.resets==1);
  m.primary_only_=true;
  classify();
  assert(q.heard.size()==5);
  m.primary_only_=false;
  q.available=false;
  classify();
  assert(two.resets==1 && App.calls==5);
  q.available=true;
  vad.active=true; vad.lanes=1;
  vad.outputs[0]={true,255};
  classify();
  assert(q.heard.size()==5);
  two.prepared=false;
  classify();
  assert(m.primary_only_ && one.releases==1 && two.releases==1 && vad.releases==1);
  one.ok=false;
  assert(!m.classify_channels_(nullptr,false));
}
"""

FREQUENCY = r"""
int main() {
  Queue q;
  Model vad, model;
  MicroWakeWord m;
  m.detection_queue_=&q;
  m.input_channels_=2;
  m.wake_word_models_={&model};
  m.vad_model_=&vad;
  vad.outputs[1]={true,255};
  model.outputs[1]={true,231};
  assert(m.classify_channels_(nullptr,false));
  assert(q.heard.empty() && vad.inputs==1 && model.inputs==2);
  vad.outputs[0]={true,255};
  assert(m.classify_channels_(nullptr,true));
  assert(q.heard.empty());
  assert(m.classify_channels_(nullptr,false));
  assert(q.heard.size()==1 && q.channel==1 && model.resets==1);
  m.primary_only_=true;
  assert(m.classify_channels_(nullptr,false));
  assert(q.heard.size()==1 && vad.inputs==1 && model.inputs==1);
}
"""
