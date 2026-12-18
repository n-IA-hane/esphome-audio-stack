// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#include "esphome/core/defines.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
#include <esp_heap_caps.h>
#include <freertos/idf_additions.h>

#include <cstddef>
#include <new>

#include "esp_audio_stack.h"
#include "esphome/core/helpers.h"
#include "wake_fit.h"

namespace esphome::esp_audio_stack {
static constexpr uint32_t SAMPLE_COUNT = 64000;
static constexpr uint32_t VERSION = 0x57414B01;
static const char *const CAL_TAG = "esp_audio_stack.calibration";

struct WakeSession {
  WakeFit fit;
  int16_t playback[WakeExcitation::BLOCK];
  struct Recording {
    int16_t pcm[3][SAMPLE_COUNT];
  };
  // Exclusive phases: record, consume all PCM, solve, record again.
  // Never switch storage while the audio producer or fit task owns it.
  union {
    Recording recording;
    WakeFit::Matrix matrix;
  };
  static_assert(sizeof(Recording) >= sizeof(WakeFit::Matrix));
  void begin_recording() { new (&recording) Recording; }
  WakeFit::Matrix &begin_solve() { return *new (&matrix) WakeFit::Matrix; }
#ifdef USE_ESP_AFE_P4_MONO_NS
  uint64_t input_power{}, processed_power{};
  uint32_t measured{};
#endif
  WakeProfile result;
  bool validation{false};
  std::atomic<bool> done{false};
  bool ok;
};

static_assert(sizeof(WakeSession) <= 400 * 1024, "Calibration workspace exceeds its PSRAM budget");

void WakeProfile::seal() {
  checksum = crc32(0, reinterpret_cast<const uint8_t *>(this), offsetof(WakeProfile, checksum));
}
bool WakeProfile::valid(uint32_t expected) const {
  bool supported = version == VERSION;
#ifdef USE_ESP_AFE_P4_MONO_NS
  supported = supported || version == PROCESSED;
#endif
  if (!supported || layout != expected ||
      checksum != crc32(0, reinterpret_cast<const uint8_t *>(this), offsetof(WakeProfile, checksum)))
    return false;
  if (!(gain >= 0 && gain <= 37.5f && reference_gain >= 0 && reference_gain <= 37.5f && balance >= .1f &&
        balance <= 10))
    return false;
  float norm = 0, peak = 0;
  for (float v : weights) norm += v * v;
  for (float v : residual) {
    if (!(v >= 0 && v <= 100)) return false;
    peak = std::max(peak, v);
  }
  return norm > 1.e-6f && norm <= 64 && peak > 0;
}

void WakeCalibration::configure_calibration(ESPAudioStack *stack, speaker::Speaker *output,
                                            std::function<bool()> available, uint8_t first, uint8_t second,
                                            uint8_t ref) {
  stack_ = stack;
  available_ = std::move(available);
  layout_ = (uint32_t(first) << 16) | (uint32_t(second) << 8) | ref;
  excitation_.setup(output);
}

void WakeCalibration::setup_calibration(WakeFilter &filter) {
  filter_ = &filter;
  if (!filter.has_spectrum()) {
    status_ = "No DSP memory";
    return;
  }
  exchange_ = static_cast<WakeProfile *>(heap_caps_malloc(sizeof(WakeProfile), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (!exchange_) {
    status_ = "No profile memory";
    return;
  }
  new (exchange_) WakeProfile{};
  if (filter.gain() >= 0) status_ = "Built-in profile";
  for (unsigned i = 0; i < 2; ++i) {
    preferences_[i] = global_preferences->make_preference<WakeProfile>(0xCA1B5700u + i, true);
    if (preferences_[i].load(exchange_) && exchange_->valid(layout_) &&
        (sequence_ == 0 || static_cast<int32_t>(exchange_->sequence - sequence_) > 0)) {
      slot_ = i;
      sequence_ = exchange_->sequence;
      filter.install(*exchange_);
      status_ = "Saved profile";
    }
  }
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
  auto &model = filter.playback_model();
  if (model.prepare()) {
    ESP_LOGI(CAL_TAG, "Playback model matches saved calibration (%s)", WakeBandMask::Kernel::HAS_S3_MAC ? "ESP-NN" : "scalar");
  } else if (model.matched()) {
    ESP_LOGW(CAL_TAG, "Playback model inactive: insufficient PSRAM");
  } else {
    ESP_LOGW(CAL_TAG, "Playback model inactive: no matching calibration");
  }
#endif
}

void WakeCalibration::start_calibration() {
  if (is_calibrating()) return;
  if (!filter_ || !exchange_) return;
  if (pending_.load() || !available_() || filter_->muted() || stack_->has_failed_session()) {
    status_ = "Audio busy or muted";
    return;
  }
  for (bool ref : {false, true}) {
    auto state = stack_->get_hardware_gain_state(ref);
    if (state == ESPAudioStack::HardwareGainState::GAIN_UNKNOWN) {
      status_ = "Check codec gain";
      return;
    }
  }
  master_ = stack_->get_master_volume();
  if (!(master_ > 0.f)) {
    status_ = "Raise master volume";
    return;
  }
  auto *memory = heap_caps_aligned_alloc(16, sizeof(WakeSession), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!memory) {
    status_ = "Insufficient PSRAM";
    return;
  }
  session_ = new (memory) WakeSession;
  session_->begin_recording();
  auto &profile = session_->result;
  profile.version = VERSION;
  profile.layout = layout_;
  profile.sequence = sequence_ + 1;
  profile.gain = stack_->get_hardware_gain(false);
  profile.reference_gain = stack_->get_hardware_gain(true);
  samples_ = 0;
  started_ = millis();
  validation_ = false;
  stage_ = Stage::PLAY;
  busy_ = true;
  status_ = "Measuring";
  if (!excitation_.begin(false,session_->playback)) stop_("Speaker unavailable");
}

void WakeCalibration::stop_(const char *reason) {
  recording_ = false;
  excitation_.cancel();
  stage_ = Stage::STOP;
  stopping_ = millis();
  status_ = reason;
  if (task_ != nullptr) xTaskNotifyGive(task_);
}

void WakeCalibration::cancel_calibration() {
  if (is_calibrating() && stage_ != Stage::STOP) stop_("Cancelled");
}

uint8_t WakeCalibration::calibration_progress() const {
  if (stage_ == Stage::COMPUTE) return validation_ ? 95 : 45;
  if (stage_ == Stage::PLAY) return (validation_ ? 50 : 0) + 40 * samples_.load() / SAMPLE_COUNT;
  return 0;
}

// Single writer. The main loop first closes admission, then waits for the
// in-flight copy before starting the solver or releasing its workspace.
bool WakeCalibration::calibration_frame(WakeFilter &filter, const int16_t *a, const int16_t *b, const int16_t *ref,
                                        size_t len, const int16_t *processed) {
#ifndef USE_ESP_AFE_P4_MONO_NS
  (void) processed;
#endif
  if (auto *p = pending_.load()) {
    filter.install(*p);
    pending_.store(nullptr);
  }
  if (!busy_.load()) return false;
  if (recording_.load() && a && b && ref && len != 0 && len % 256 == 0) {
    writing_ = true;
    if (recording_.load()) {
      const auto i = samples_.load();
      if (i < SAMPLE_COUNT) {
        len = std::min<size_t>(len, SAMPLE_COUNT - i);
        std::memcpy(session_->recording.pcm[0] + i, a, len * 2);
        std::memcpy(session_->recording.pcm[1] + i, b, len * 2);
        std::memcpy(session_->recording.pcm[2] + i, ref, len * 2);
#ifdef USE_ESP_AFE_P4_MONO_NS
        // Compare both raw microphones with the ordinary processor output
        // on the independent verification pass, after the first 512 ms.
        if (processed && session_->validation && i >= 8192) {
          for (size_t j = 0; j < len; ++j) {
            session_->input_power += int32_t(a[j]) * a[j];
            session_->input_power += int32_t(b[j]) * b[j];
            session_->processed_power += int32_t(processed[j]) * processed[j];
          }
          session_->measured += len;
        }
#endif
        samples_ = i + len;
        if (i + len == SAMPLE_COUNT) recording_ = false;
      }
    }
    writing_ = false;
  }
  return true;
}

bool WakeCalibration::poll_() {
  // Only one calibration worker can exist. Let the idle task run even when
  // a complete fit occupies this core for more than a watchdog interval.
  static TickType_t last = 0;
  const auto now = xTaskGetTickCount();
  if (now - last >= pdMS_TO_TICKS(12)) {
    last = now;
    vTaskDelay(1);
  }
  return ulTaskNotifyTake(pdTRUE, 0) == 0;
}

void WakeCalibration::compute_(void *ctx) {
  auto *s = static_cast<WakeSession *>(ctx);
  auto &result = s->result;
  auto &m = s->recording.pcm;
  s->ok = s->validation
              ? s->fit.validate(m[0], m[1], m[2], SAMPLE_COUNT, result.weights, result.residual, &result.balance, poll_)
              : s->fit.fit(m[0], m[1], m[2], SAMPLE_COUNT, result.weights,
                           [s]() -> WakeFit::Matrix & { return s->begin_solve(); }, poll_);
  s->done = true;
  for (;;) vTaskSuspend(nullptr);
}

bool WakeCalibration::save_() {
  auto &p = session_->result;
#ifdef USE_ESP_AFE_P4_MONO_NS
  // Require a populated output and at least 12 dB of echo attenuation.
  // A silent or incomplete capture cannot qualify the processed path.
  const auto &s = *session_;
  if (s.measured >= SAMPLE_COUNT * 3 / 4 && s.processed_power > s.measured &&
      s.processed_power * 32 <= s.input_power)
    p.version = WakeProfile::PROCESSED;
  ESP_LOGI(CAL_TAG, "Verification: %u samples, input=%llu, output=%llu, path=%s",
           unsigned(s.measured), static_cast<unsigned long long>(s.input_power),
           static_cast<unsigned long long>(s.processed_power),
           p.version == WakeProfile::PROCESSED ? "processed" : "spatial");
#endif
  p.seal();
  if (!p.valid(layout_)) return false;
  auto &dest = preferences_[slot_ ^ 1];
  if (!dest.save(&p)) return false;
  // Global sync includes unrelated preferences. Verify this key after the
  // pending queue is drained even when another key could not be written.
  global_preferences->sync();
  if (!dest.load(exchange_) || !exchange_->valid(layout_) || std::memcmp(&p, exchange_, sizeof(p)) != 0) return false;
  slot_ ^= 1;
  sequence_ = p.sequence;
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
  ESP_LOGI(CAL_TAG, "New calibration saved. Use a playback model for this profile");
#endif
  pending_.store(exchange_);
  return true;
}

void WakeCalibration::finish_() {
  session_->~WakeSession();
  heap_caps_free(session_);
  session_ = nullptr;
  stage_ = Stage::IDLE;
  busy_ = false;
  ESP_LOGI(CAL_TAG, "%s (%u ms)", status_, unsigned(millis() - started_));
}

void WakeCalibration::calibration_loop() {
  if (stage_ == Stage::IDLE) return;
  auto &s = *session_;
  if (stage_ != Stage::STOP) {
    if (!available_() || filter_->muted() || stack_->has_failed_session())
      stop_("Audio interrupted");
    else if (stack_->get_master_volume() != master_)
      stop_("Volume changed");
    else if (stack_->get_hardware_gain(false) != s.result.gain ||
             stack_->get_hardware_gain(true) != s.result.reference_gain)
      stop_("Gain changed");
    else if (millis() - started_ > 90000)
      stop_("Calibration timeout");
  }
  if (stage_ == Stage::PLAY) {
    const auto result = excitation_.pump(false);
    if (result == WakeExcitation::Result::RUNNING) {
      if (!samples_.load() && excitation_.ready_to_record()) recording_ = true;
      return;
    }
    recording_ = false;
    if (result != WakeExcitation::Result::DONE || samples_.load() != SAMPLE_COUNT)
      stop_("Incomplete audio");
    else {
      stage_ = Stage::COMPUTE;
      status_ = validation_ ? "Verifying" : "Fitting";
      s.validation = validation_;
      s.done = false;
    }
  }
  if (writing_.load()) return;
  if (task_ != nullptr) {
    if (!s.done.load() || eTaskGetState(task_) != eSuspended) return;
    vTaskDeleteWithCaps(task_);
    task_ = nullptr;
    if (stage_ == Stage::COMPUTE) {
      if (!s.ok)
        stop_(s.fit.error());
      else if (validation_)
        stop_(save_() ? "Calibrated" : "Save failed");
      else {
        samples_ = 0;
        s.begin_recording();
        s.validation = true;
        validation_ = true;
        stage_ = Stage::PLAY;
        status_ = "Measuring again";
        if (!excitation_.begin(true,s.playback)) stop_("Speaker unavailable");
        return;
      }
    }
  }
  if (stage_ == Stage::STOP) {
    if (!excitation_.stopped() && millis() - stopping_ < 2000) return;
    finish_();
    return;
  }
  if (stage_ == Stage::COMPUTE &&
      xTaskCreateWithCaps(compute_, "wake_fit", 4096, &s, 1, &task_, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
    task_ = nullptr;
    stop_("No worker memory");
  }
}

}  // namespace esphome::esp_audio_stack
#endif
