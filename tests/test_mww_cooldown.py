"""Compare the fork to ESPHome 2026.12.0 at the last ignored feature.

Compile the installed model and dispatch methods alongside the fork. The
interpreter only supplies a controlled probability every stride. No vendor
kernel, audio fixture or model download is needed for this boundary.
"""

from pathlib import Path
import subprocess

import esphome

from test_mww_bank_runtime import COMPONENT, HELPERS, LOG
from test_volume_reference_runtime import method


def methods(root, stock):
    models = (root / "streaming_model.cpp").read_text()
    common = [
        "void StreamingModel::unload_model()",
        "bool StreamingModel::perform_streaming_inference(",
        "void StreamingModel::reset_probabilities()",
        "WakeWordModel::WakeWordModel(",
        "void WakeWordModel::enable()",
        "void WakeWordModel::disable()",
        "DetectionEvent WakeWordModel::determine_detected()",
        "VADModel::VADModel(",
        "DetectionEvent VADModel::determine_detected()",
    ]
    if not stock:
        common.extend(
            [
                "bool StreamingModel::prepare_model_()",
                "bool StreamingModel::process_slice_(",
                "void StreamingModel::advance_cooldown_(",
            ]
        )
    text = "\n".join(method(models, token) for token in common)
    if stock:
        text += method(
            (root / "micro_wake_word.cpp").read_text(),
            "void MicroWakeWord::process_probabilities_()",
        )
    else:
        bank = (root / "streaming_bank.cpp").read_text()
        text += bank[
            bank.index("void StreamingModel::fallback_to_primary_") : bank.rindex(
                "}  // namespace"
            )
        ]
        text += method(
            (root / "channel_detection.cpp").read_text(),
            "bool MicroWakeWord::classify_channels_(",
        )
    return text


def test_cooldown_between_predictions(tmp_path):
    stock = Path(esphome.__file__).parent / "components/micro_wake_word"
    for path in (
        "esphome/core/preferences.h",
        "tensorflow/lite/core/c/common.h",
        "tensorflow/lite/micro/micro_interpreter.h",
        "tensorflow/lite/micro/micro_mutable_op_resolver.h",
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    (tmp_path / "esphome/core/helpers.h").write_text(HELPERS)
    unit = tmp_path / "cooldown.cpp"
    unit.write_text(
        LOG
        + TENSORS
        + f'#define micro_wake_word upstream\n#include "{stock}/streaming_model.h"\n#undef micro_wake_word\n'
        + '#include "streaming_model.h"\n'
        + "namespace esphome::upstream {\n"
        + MODEL
        + methods(stock, True)
        + "\n}\n"
        + "namespace esphome::micro_wake_word {\n"
        + MODEL
        + BANK
        + methods(COMPONENT, False)
        + "\n}\n"
        + CASES
    )
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-O1",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-I",
            tmp_path,
            "-I",
            COMPONENT,
            unit,
            "-o",
            "cooldown",
        ],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    subprocess.run([tmp_path / "cooldown"], cwd=tmp_path, check=True, timeout=10)


TENSORS = r"""
#define USE_ESP32
#define USE_MWW_MULTICHANNEL
#define USE_MICRO_WAKE_WORD_VAD
#include <algorithm>
#include <array>
#include <cassert>
#include <cstdint>
constexpr int pdTRUE = 1, portMAX_DELAY = 42, kTfLiteOk = 0, kTfLiteUInt8 = 3;
using TfLiteStatus = int;
struct Dims { int data[3] = {1,3,40}; };
struct TfLiteTensor {
  Dims *dims{};
  int type{kTfLiteUInt8};
  struct { uint8_t uint8[1]; int8_t int8[200]; } data{};
};
namespace tflite {
struct Tensor {};
struct Model {};
inline Model model;
const Model *GetModel(const uint8_t*) {return &model;}
struct MicroAllocator {};
struct MicroResourceVariables {};
template<int> struct MicroMutableOpResolver {};
template<class T> T *GetTensorData(TfLiteTensor *t) {return t->data.int8;}
struct MicroInterpreter {
  Dims dims;
  TfLiteTensor in{&dims}, out;
  TfLiteTensor *input(int) {return &in;}
  TfLiteTensor *output(int) {return &out;}
  int Reset() {return kTfLiteOk;}
  int Invoke() {
    out.data.uint8[0] = in.data.int8[(dims.data[1]-1)*40] + 128;
    return kTfLiteOk;
  }
};
}
struct ChannelFrontend { static constexpr int MAX_INPUTS=3; };
struct { void wake_loop_threadsafe() {} } App;
"""

MODEL = r"""
struct MicroWakeWord {
  std::vector<WakeWordModel *> wake_word_models_;
  VADModel *vad_model_;
  std::vector<DetectionEvent> detection_queue_;
  bool voice_[3]{}, vad_state_{}, primary_only_{};
  uint8_t input_channels_{2};
  void process_probabilities_();
  bool classify_channels_(const int8_t *, bool);
};
int xQueueSend(std::vector<DetectionEvent> &q, DetectionEvent *event, int) {
  if (!event->blocked_by_vad) q.push_back(*event);
  return pdTRUE;
}
void WakeWordModel::log_model_config() {}
void VADModel::log_model_config() {}
bool StreamingModel::register_streaming_ops_(tflite::MicroMutableOpResolver<20> &) {return true;}
bool StreamingModel::load_model_() {
  static tflite::MicroResourceVariables vars;
  mrv_=&vars;
  interpreter_=std::make_unique<tflite::MicroInterpreter>();
  interpreter_->dims.data[1]=*model_start_;
  loaded_=true;
  reset_probabilities();
  return true;
}
"""

BANK = r"""
bool StreamingModel::StreamingBank::inspect(const tflite::Model &, tflite::MicroResourceVariables &) {return true;}
bool StreamingModel::StreamingBank::allocate(uint8_t count, size_t stride, size_t window) {
  auto n=window+stride*40;
  storage=std::make_unique<uint8_t[]>(count*n);
  for (int i=0;i<count;++i) {
    channels[i].probabilities=storage.get()+i*n;
    channels[i].partial=reinterpret_cast<int8_t*>(channels[i].probabilities+window);
  }
  return true;
}
bool StreamingModel::StreamingBank::initialize(tflite::MicroResourceVariables &) {shared=true;return true;}
bool StreamingModel::StreamingBank::save(tflite::MicroResourceVariables &,uint8_t) const {return true;}
bool StreamingModel::StreamingBank::restore(tflite::MicroResourceVariables &,uint8_t) const {return true;}
"""

CASES = r"""
using namespace esphome;
// A V2 stride emits 255 four times followed by one sub-cutoff score.
// Those four high strides pause cooldown for 12 slices. At slice 112
// the five scores still sum to 1260, but the next prediction is zero.
int probability(int t, int phase, int last = 240) {
  const int boundary = 112 - (112 + phase) % 3;
  return t == boundary ? last : (t >= boundary-12 && t < boundary ? 255 : 0);
}

void compare(int phase, int lane, int threshold, int last, int gate_threshold) {
  const uint8_t stride=3;
  upstream::WakeWordModel mono("ref",&stride,1,threshold,5,"word",4096,true,true);
  upstream::VADModel vad(&stride,1,gate_threshold,1,4096);
  upstream::MicroWakeWord stock{{&mono},&vad};
  micro_wake_word::WakeWordModel model("word",&stride,1,threshold,5,"word",4096,true,true);
  micro_wake_word::VADModel gate(&stride,1,gate_threshold,1,4096);
  micro_wake_word::MicroWakeWord fork{{&model},&gate};
  if (!gate_threshold) {vad.disable();gate.disable();}
  std::array<int8_t,80> f;
  const bool expected = (last > gate_threshold && 4*255+last > 5*threshold);
  for (int t=1-phase;t<=120;++t) {
    if (t==1 && phase) {
      mono.reset_probabilities();
      model.reset_all_probabilities();
    }
    f.fill(-128);
    f[lane*40]=probability(t,phase,last)-128;
    assert(mono.perform_streaming_inference(f.data()+lane*40));
    assert(vad.perform_streaming_inference(f.data()+lane*40));
    stock.process_probabilities_();
    assert(fork.classify_channels_(f.data(),false));
    assert(stock.detection_queue_.size()==size_t(expected && t>=112));
    assert(fork.detection_queue_.size()==stock.detection_queue_.size());
    if (expected && t==112) {
      const auto &event = fork.detection_queue_.front();
      assert(event.channel==lane && event.average_probability==stock.detection_queue_.front().average_probability);
      assert(event.max_probability==255 && event.probability_cutoff==threshold);
      assert(model.last_probability(0)==0 && model.last_probability(1)==0);
    }
  }
}

enum Mode { NORMAL, SHARED, SPLIT, MERGE, RESET, DISABLE, GAP };
void transition(Mode mode) {
  const uint8_t stride=3;
  micro_wake_word::WakeWordModel model("word",&stride,1,247,5,"word",4096,true,true);
  bool fresh[2]{};
  micro_wake_word::DetectionEvent events[2]{};
  std::array<int8_t,80> f;
  int count=0;
  for (int t=1;t<=120;++t) {
    if (t==112) {
      if (mode==RESET) model.reset_all_probabilities();
      if (mode==DISABLE) model.disable();
      if (mode==GAP) {model.reset_multichannel(); count=0;}
    }
    if (mode==DISABLE && t==113) {model.enable();count=0;}
    f.fill(-128);
    f[40]=probability(t,0)-128;
    if (mode!=MERGE) f[0]=f[40];
    bool shared = mode==SHARED || (mode==SPLIT && t<112) || (mode==MERGE && t==112);
    assert(model.perform_streaming_inference_multi(f.data(),2,fresh,events,shared));
    ++count;
    for (int i=0;i<2;++i) {
      const bool live = model.is_enabled() && !(shared && i);
      assert(fresh[i] == (live && count%3==0));
      // Reusing the event array cannot replay an earlier detection.
      assert(events[i].detected == (live && t==112 && (mode==NORMAL || mode==SHARED || mode==SPLIT)));
    }
    if (mode==NORMAL && t==112)
      assert(model.last_probability(0)==240 && model.last_probability(1)==240);
  }
}

int main() {
  for (int phase : {0,1,2}) {
    for (int lane : {0,1}) {
      for (int threshold : {247,242}) {
        compare(phase,lane,threshold,240,1);
        compare(phase,lane,threshold,240,250); // VAD denies the pending prediction.
        compare(phase,lane,threshold,240,0);   // Disabled VAD.
        compare(phase,lane,threshold,5*threshold-4*255,1); // Exactly at the cutoff.
      }
    }
  }
  for (auto mode : {NORMAL,SHARED,SPLIT,MERGE,RESET,DISABLE,GAP})
    transition(mode);
}
"""
