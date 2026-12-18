"""Exercise the production WakeNet result callback and ESPHome loop on the host."""

import subprocess

import pytest

from afe_admission_support import (
    aec_header,
    afe_sources,
    method,
    ready_admission_fixture,
)


@pytest.fixture(scope="module")
def wakenet_binary(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("wakenet")
    header = afe_sources("esp_afe.h")
    adapter = afe_sources("esp_afe.cpp", "afe_manager.cpp", "afe_stream.cpp")
    fields = header.index("  bool prepare_wakenet_();")
    members = header[fields : header.index("#endif", fields)]
    helpers = "\n".join(
        method(header, signature)
        for signature in (
            "void set_wakenet(",
            "Trigger<std::string> *get_wake_word_detected_trigger(",
            "bool wants_background_input() const",
            "bool all_features_disabled_() const",
        )
    )
    methods = "\n".join(
        method(adapter, signature)
        for signature in (
            "bool EspAfe::prepare_wakenet_(",
            "void EspAfe::manager_result_cb_(",
            "void EspAfe::loop(",
            "void EspAfe::set_processing_active(",
            "bool EspAfe::start_pipeline_(",
            "bool EspAfe::pause_pipeline_(",
        )
    )
    cpp = tmp_path / "wakenet.cpp"
    cpp.write_text(
        aec_header()
        + HARNESS
        + ready_admission_fixture()
        + members
        + helpers
        + "\n};\n"
        + methods
        + CHECKS
    )
    binary = tmp_path / "wakenet"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-O1",
            "-pthread",
            "-fsanitize=address,undefined",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(cpp),
            "-o",
            str(binary),
        ],
        check=True,
    )
    return binary


@pytest.mark.parametrize("scenario", ["frames", "mute", "restart", "overlap", "stop"])
def test_wakenet_dispatch_and_session_boundaries(wakenet_binary, scenario):
    subprocess.run(
        [wakenet_binary, scenario], check=True, timeout=10, cwd=wakenet_binary.parent
    )


HARNESS = r"""
#include <cassert>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <string>
#include <thread>
#define USE_ESP_AFE_WAKENET

const auto main_thread = std::this_thread::get_id();
namespace microphone {
struct Microphone {
  bool muted{false};
  bool get_mute_state() const {
    assert(std::this_thread::get_id() == main_thread);
    return muted;
  }
};
}
template<typename Word> struct Trigger {
  unsigned calls{0};
  std::function<void()> action;
  void trigger(Word word) {
    assert(std::this_thread::get_id() == main_thread);
    assert(word == "Alexa");
    ++calls;
    if (action) action();
  }
};

// The WakeNet model follows a phone noise filter in the shared registry.
struct Models {
  char noise[16]{"nsnet2"}, wake[16]{"wn9_alexa"};
  char *model_name[2]{noise, wake};
} registry;
const char *label = "Alexa";
Models *audio_stack_sr_models() { return &registry; }
int esp_srmodel_exists(Models *models, char *name) {
  return std::strcmp(name, models->wake) == 0 ? 1 : -1;
}
void *esp_wn_handle_from_name(const char *) { return &registry; }
char *esp_srmodel_get_wake_words(Models *models, char *name) {
  assert(name == models->wake);
  return label ? strdup(label) : nullptr;
}

enum { WAKENET_CHANNEL_VERIFIED = -1, WAKENET_NO_DETECT = 0, WAKENET_DETECTED = 1 };
constexpr int VAD_SPEECH = 1, ESP_FAIL = -1, ESP_GMF_ERR_OK = 0;
int16_t pcm[2]{1, 2};
struct afe_fetch_result_t {
  int16_t *data{pcm};
  int data_size{sizeof(pcm)}, ret_value{0}, vad_state{0};
  int wakeup_state{WAKENET_DETECTED}, wakenet_model_index{1}, wake_word_index{1};
};
struct esp_gmf_payload_t { uint8_t *buf; int valid_size, buf_length; };
using esp_gmf_err_t = int;
struct Manager {
  using Callback = void (*)(afe_fetch_result_t *, void *);
  Callback result{};
  void *ctx{};
};
int esp_gmf_afe_manager_suspend(void *, bool) { return ESP_GMF_ERR_OK; }
int esp_gmf_afe_manager_set_read_cb(void *, void (*)(), void *) { return ESP_GMF_ERR_OK; }
int esp_gmf_afe_manager_set_result_cb(Manager *m, Manager::Callback cb, void *ctx) {
  m->result = cb;
  m->ctx = ctx;
  return ESP_GMF_ERR_OK;
}
void xTaskNotifyGive(void *) {}

struct Processor { virtual bool wants_background_input() const = 0; };
struct Ring { void reset() {} };
struct EspAfe : Processor {
  std::atomic<uint32_t> processing_request_{1}, manager_epoch_{0};
  std::atomic<bool> processing_active_{true}, drain_request_{false}, voice_present_{false};
  std::atomic<bool> activity_pending_{false}, reconfigure_busy_{false};
  std::atomic<bool> agc_enabled_{false}, ns_enabled_{false}, vad_enabled_{false};
  bool continuous_vad_{false}, afe_pipeline_running_{false}, afe_pipeline_paused_{false};
  Manager manager;
  Manager *afe_manager_{&manager};
  void *reconfigure_task_handle_{nullptr};
  Ring *fetch_output_ring_{nullptr};
  std::atomic<unsigned> feed_queue_frames_{0}, fetch_queue_frames_{0};
  int staged_input_samples_{0};
  void drain_feed_input_ring_() {}
  void reset_output_prebuffer_() {}
  static void manager_read_cb_() {}
  bool is_se_enabled() const { return false; }
  bool is_failed() const { return false; }
  void flush_pipeline_before_stop_() {}
  std::atomic<bool> scheduled{false};
  void enable_loop_soon_any_context() { scheduled = true; }
  void disable_loop() { scheduled = false; }
  unsigned frames{0};
  void gmf_output_release_(esp_gmf_payload_t *frame, int) {
    assert(frame->buf == reinterpret_cast<uint8_t *>(pcm));
    assert(frame->valid_size == sizeof(pcm));
    ++frames;
  }
  static void manager_result_cb_(afe_fetch_result_t *, void *);
  void fetch(afe_fetch_result_t frame = {}) { manager.result(&frame, manager.ctx); }
  void loop();
  void set_processing_active(bool);
  bool start_pipeline_();
  bool pause_pipeline_();
  void restart() {
    assert(pause_pipeline_() && !manager.result);
    assert(start_pipeline_() && manager.result);
  }
"""

CHECKS = r"""
void check_frames(EspAfe &afe) {
  auto &trigger = *afe.get_wake_word_detected_trigger();
  afe_fetch_result_t result;
  afe.manager_result_cb_(nullptr, &afe);
  afe.manager_result_cb_(&result, nullptr);
  result.ret_value = ESP_FAIL;
  afe.fetch(result);
  result = {};
  result.data = nullptr;
  afe.fetch(result);
  result = {};
  for (int size : {-2, 0, 3}) {
    result.data_size = size;
    afe.fetch(result);
  }
  afe.drain_request_ = true;
  afe.fetch();
  afe.drain_request_ = false;
  afe.aec_enabled_.invalidate();
  afe.fetch();
  afe.aec_enabled_.acknowledge(afe.aec_enabled_.snapshot());
  assert(!afe.scheduled && afe.frames == 0);

  // Valid PCM must continue even when the wake metadata is irrelevant.
  for (int index : {0, 2}) {
    result = {};
    result.wake_word_index = index;
    afe.fetch(result);
    result = {};
    result.wakenet_model_index = index;
    afe.fetch(result);
  }
  assert(!afe.scheduled && afe.frames == 4);
  std::thread([&] {
    afe.fetch();
    afe_fetch_result_t next;
    next.wakeup_state = WAKENET_CHANNEL_VERIFIED;
    afe.fetch(next);
    next.wakeup_state = WAKENET_NO_DETECT;
    afe.fetch(next);
    afe.fetch();
  }).join();
  assert(afe.scheduled && afe.frames == 8 && trigger.calls == 0);
  afe.loop();
  assert(!afe.scheduled && trigger.calls == 2);
}

void check_mute(EspAfe &afe, microphone::Microphone &mic) {
  auto &trigger = *afe.get_wake_word_detected_trigger();
  // Dispatch must respect a just-muted mic even before the next stack poll.
  afe.fetch();
  mic.muted = true;
  afe.loop();
  assert(trigger.calls == 0);
  mic.muted = false;
  assert(afe.wants_background_input());

  // A separate VAD consumer keeps the audio graph alive across mute.
  afe.fetch();
  mic.muted = true;
  assert(!afe.wants_background_input());
  afe.continuous_vad_ = true;
  afe.vad_enabled_ = true;
  assert(afe.wants_background_input());
  std::thread([&] { afe.fetch(); }).join();
  mic.muted = false;
  assert(afe.wants_background_input());
  afe.loop();
  assert(trigger.calls == 0);

  // Muted fetches still deliver audio to VAD without waking the main loop.
  mic.muted = true;
  assert(afe.wants_background_input());
  const unsigned before = afe.frames;
  std::thread([&] { afe.fetch(); }).join();
  assert(!afe.scheduled && afe.frames == before + 1);
  mic.muted = false;
  assert(afe.wants_background_input());
  afe.fetch();
  afe.loop();
  assert(trigger.calls == 1);
}

void check_restart(EspAfe &afe) {
  auto &trigger = *afe.get_wake_word_detected_trigger();
  // Reset with the same consumer, before dispatch and during the first action.
  afe.fetch();
  assert(afe.scheduled);
  afe.restart();
  afe.loop();
  assert(trigger.calls == 0);
  afe.fetch();
  afe.fetch();
  trigger.action = [&] { std::thread([&] { afe.restart(); }).join(); };
  afe.loop();
  assert(trigger.calls == 1);
}

void check_overlap(EspAfe &afe) {
  auto &trigger = *afe.get_wake_word_detected_trigger();
  // Another fetch while YAML runs belongs to the next loop iteration.
  trigger.action = [&] { std::thread([&] { afe.fetch(); }).join(); };
  afe.fetch();
  afe.loop();
  assert(trigger.calls == 1 && afe.scheduled);
  trigger.action = {};
  afe.loop();
  assert(trigger.calls == 2 && !afe.scheduled);
}

void check_stop(EspAfe &afe) {
  auto &trigger = *afe.get_wake_word_detected_trigger();
  afe.fetch();
  afe.set_processing_active(false);
  afe.loop();
  afe.fetch();
  assert(trigger.calls == 0 && !afe.scheduled);
}

int main(int argc, char **argv) {
  assert(argc == 2);
  std::string scenario = argv[1];
  microphone::Microphone mic;
  EspAfe afe;
  afe.aec_enabled_ = false;
  afe.aec_enabled_.acknowledge(afe.aec_enabled_.snapshot());
  assert(afe.all_features_disabled_() && !afe.wants_background_input());
  afe.set_wakenet("wn9", &mic);
  assert(!afe.prepare_wakenet_());
  afe.set_wakenet("wn9_alexa", &mic);
  for (const char *invalid : {static_cast<const char *>(nullptr), "", "one;two"}) {
    label = invalid;
    assert(!afe.prepare_wakenet_());
  }
  label = "Alexa";
  assert(afe.prepare_wakenet_());
  assert(!afe.all_features_disabled_() && afe.wants_background_input());
  assert(afe.start_pipeline_());
  if (scenario == "frames") check_frames(afe);
  else if (scenario == "mute") check_mute(afe, mic);
  else if (scenario == "restart") check_restart(afe);
  else if (scenario == "overlap") check_overlap(afe);
  else if (scenario == "stop") check_stop(afe);
  else assert(false);
}
"""
