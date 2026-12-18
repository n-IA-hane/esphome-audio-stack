// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#include "sdkconfig.h"
extern "C" {
#include "model_path.h"
extern const unsigned char _binary_audio_stack_models_start[];
}

// The packed data lives in the app image. AFE restarts and calls borrow the
// same list. Do not overwrite or release a registry owned by another component.
extern "C" srmodel_list_t *audio_stack_sr_models() {
  auto *models = get_static_srmodels();
  return models != nullptr ? models : srmodel_load(_binary_audio_stack_models_start);
}

#if defined(CONFIG_SR_NSN_NSNET2) || defined(CONFIG_SR_NSN_NSNET3)
extern "C" char *audio_stack_tx_model() {
  auto *models = audio_stack_sr_models();
#ifdef CONFIG_SR_NSN_NSNET2
  char name[] = "nsnet2";
#else
  char name[] = "nsnet3";
#endif
  const int index = esp_srmodel_exists(models, name);
  return index < 0 ? nullptr : models->model_name[index];
}
#endif
