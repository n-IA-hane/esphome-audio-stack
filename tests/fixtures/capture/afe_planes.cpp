#include "host.h"
#define protected public
#include "capture.h"
#undef protected
#include "capture.cpp"

namespace esphome::esp_audio_stack {
#include "dispatch.inc"
}
using namespace esphome::esp_audio_stack;
using namespace esphome::esp_audio_capture;

constexpr int ESP_FAIL = -1, VAD_SPEECH = 1;
struct esp_gmf_payload_t {
  uint8_t *buf;
  uint32_t buf_length, valid_size;
};
struct afe_fetch_result_t {
  int16_t *data;
  int data_size;
  int16_t *raw_data;
#ifdef USE_ESP_AUDIO_STACK_SR_V3
  int channel_num;
#else
  int raw_data_channels;
#endif
  int trigger_channel_id, ret_value, vad_state;
};
struct EspAfe {
  ESPAudioStack *raw_capture_parent_;
  std::atomic<int> last_fetch_trigger_channel_id_{}, last_fetch_raw_data_channels_{}, last_fetch_data_size_{};
  std::atomic<bool> drain_request_{false}, vad_enabled_{false}, voice_present_{false};
  int mics = 2;
  unsigned delivered = 0;
  bool accepting_processing_() const { return true; }
  int afe_mic_channels_() const { return mics; }
  void gmf_output_release_(esp_gmf_payload_t *pcm, int) {
    assert(pcm->valid_size == 4 && reinterpret_cast<int16_t *>(pcm->buf)[0] == -41);
    ++delivered;
  }
  static void manager_result_cb_(afe_fetch_result_t *, void *);
};
#include "fetch.inc"

int main() {
  ESPAudioStack stack;
  ESPAudioStackMicrophone microphone;
  ESPAudioCapture capture;
  capture.set_parent(&stack);
  capture.set_microphone(&microphone);
  capture.set_points((1U << 5) | (1U << 6));
  capture.setup();
  capture.queue_ = std::make_unique<HostRing>(65536);
  capture.active_ = true;
  capture_clock_override_us = 123;
  EspAfe afe{&stack};

  auto take = [&](CapturePoint point, const std::vector<int16_t> &expected) {
    size_t size;
    auto *item = static_cast<uint8_t *>(capture.queue_->receive_item(&size));
    assert(item && size == sizeof(CaptureRecord) + expected.size() * sizeof(int16_t));
    CaptureRecord record;
    memcpy(&record, item, sizeof(record));
    assert(record.generation == stack.generation && record.timestamp_us == 123 && record.sample_rate == 16000);
    assert(record.frames == 2 && record.bits == 16 && record.channels * 2U == expected.size());
    assert(record.point == static_cast<uint8_t>(point) && !record.dropped);
    assert(memcmp(item + sizeof(record), expected.data(), expected.size() * sizeof(int16_t)) == 0);
    capture.queue_->return_item(item);
  };
  int16_t selected[] = {-41, 42};
#ifdef USE_ESP_AUDIO_STACK_SR_V3
  int16_t raw[] = {11, -12, 21, -22, 31, 32};
#else
  int16_t raw[] = {11, 21, 31, -12, -22, 32};
#endif
  afe_fetch_result_t result{selected, sizeof(selected), raw, 3, 1, 0, VAD_SPEECH};
  EspAfe::manager_result_cb_(&result, &afe);
  assert(afe.last_fetch_raw_data_channels_ == 3 && afe.delivered == 1);
  take(CapturePoint::AFE_SEPARATED, {11, 21, -12, -22});
  take(CapturePoint::AFE_SELECTED, {-41, 42});

#ifdef USE_ESP_AUDIO_STACK_SR_V3
  int16_t pair[] = {1, 2, 3, 4};
  result.raw_data = pair;
  result.channel_num = 2;
  result.trigger_channel_id = -1;
  EspAfe::manager_result_cb_(&result, &afe);
  assert(afe.last_fetch_raw_data_channels_ == 2);
  std::fill_n(pair, 4, 0);  // The borrowed result may be overwritten after fetch.
  take(CapturePoint::AFE_SEPARATED, {1, 3, 2, 4});
  take(CapturePoint::AFE_SELECTED, {-41, 42});
  afe.mics = 1;  // A bypass plane is not a second microphone.
  EspAfe::manager_result_cb_(&result, &afe);
  take(CapturePoint::AFE_SELECTED, {-41, 42});
  afe.mics = 2;
  result.raw_data = nullptr;
  EspAfe::manager_result_cb_(&result, &afe);
  take(CapturePoint::AFE_SELECTED, {-41, 42});
  result.channel_num = 1;
  result.raw_data = selected;
  EspAfe::manager_result_cb_(&result, &afe);
  take(CapturePoint::AFE_SELECTED, {-41, 42});
#else
  result.raw_data_channels = 2;
  EspAfe::manager_result_cb_(&result, &afe);
  assert(afe.delivered == 2);
  result.raw_data_channels = 3;
  result.trigger_channel_id = -1;
  EspAfe::manager_result_cb_(&result, &afe);
#endif
  size_t size;
  assert(!capture.queue_->receive_item(&size));
}
