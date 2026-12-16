// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#include "sdkconfig.h"
extern "C" {
#include "model_path.h"
extern const unsigned char _binary_call_nsnet_start[];
}

// ESP-SR has one global model registry. Never replace another owner's list.
extern "C" char *audio_stack_tx_model() {
  auto *models = get_static_srmodels();
  if (models == nullptr) models = srmodel_load(_binary_call_nsnet_start);
#ifdef CONFIG_SR_NSN_NSNET2
  return esp_srmodel_filter(models, "nsnet2", nullptr);
#else
  return esp_srmodel_filter(models, "nsnet3", nullptr);
#endif
}
