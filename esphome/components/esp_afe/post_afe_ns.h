// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#ifdef USE_ESP_AFE_P4_MONO_NS
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <esp_ns.h>

namespace esphome::esp_afe {

// ESP-SR 2.6.2: the integrated SR mono + NS path introduced a pulse every
// 1024 samples on a pre-v3 P4. Use the same WebRTC engine after AFE fetch.
// Only the manager's result callback touches partial blocks while running.
class PostAfeNs {
 public:
  PostAfeNs() = default;
  PostAfeNs(const PostAfeNs &) = delete;
  PostAfeNs &operator=(const PostAfeNs &) = delete;
  ~PostAfeNs() { release(); }

  bool prepare() {
    release();
    handle_ = ns_pro_create(10, 1, 16000);
    return active();
  }
  bool active() const { return handle_ != nullptr; }
  void reset() { pending_ = 0; }
  void release() {
    if (handle_ != nullptr) ns_destroy(handle_);
    handle_ = nullptr;
    reset();
  }

  template<typename Emit> void process(const int16_t *src, size_t count, Emit emit) {
    while (count != 0) {
      const size_t take = std::min(count, HOP - pending_);
      std::memcpy(input_ + pending_, src, take * sizeof(int16_t));
      src += take;
      count -= take;
      pending_ += take;
      if (pending_ == HOP) {
        ns_process(handle_, input_, output_);
        pending_ = 0;
        emit(output_, sizeof(output_));
      }
    }
  }

 private:
  static constexpr size_t HOP = 160;
  ns_handle_t handle_{nullptr};
  size_t pending_{0};
  alignas(16) int16_t input_[HOP], output_[HOP];
};
}  // namespace esphome::esp_afe
#endif
