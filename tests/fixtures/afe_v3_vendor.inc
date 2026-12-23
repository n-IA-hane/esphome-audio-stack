// Vendor adapters for the production AFE builder. One active manager mirrors
// ESP-SR's shared resources. Track ownership through every failed rebuild.
namespace esp_audio_stack {
using esphome::esp_audio_stack::DEFAULT_AUDIO_FRAME_SAMPLES;
}
using esphome::esp_audio_stack::AudioFeature;
using esphome::esp_audio_stack::FeatureControl;
using esphome::esp_audio_stack::FrameSpec;
using aec_mode_t = int;
using afe_type_t = int;
using afe_mode_t = int;
using aec_nlp_level_t = int;
using vad_mode_t = int;
using afe_memory_alloc_mode_t = int;
constexpr int AFE_TYPE_SR = 0, AFE_TYPE_VC = 1, AFE_TYPE_FD = 3;
constexpr int AFE_MODE_LOW_COST = 0, AFE_MODE_HIGH_PERF = 1;
constexpr int AEC_MODE_SR_LOW_COST = 0, AEC_MODE_SR_HIGH_PERF = 1;
constexpr int AEC_MODE_VOIP_LOW_COST = 3, AEC_MODE_VOIP_HIGH_PERF = 4;
constexpr int AFE_NS_MODE_WEBRTC = 0, AFE_AGC_MODE_WEBRTC = 0;
#ifdef USE_ESP_AUDIO_STACK_SR_V3
constexpr int AFE_TYPE_FAR_FIELD = 4;
constexpr int AEC_MODE_DR_LOW_COST = 7, AEC_MODE_DR_HIGH_PERF = 8, AEC_MODE_AECNET1 = 9;
#endif

struct srmodel_list_t {};
#ifdef USE_ESP_AFE_AECNET1
srmodel_list_t registry;
srmodel_list_t *audio_stack_sr_models() { return failure == "bundle" ? nullptr : &registry; }
int esp_srmodel_exists(srmodel_list_t *models, char *name) {
  assert(models == &registry && std::strcmp(name, "aecnet1") == 0);
  return failure == "model" ? -1 : 0;
}
const void *esp_aec_handle_from_mode(aec_mode_t mode) {
  assert(mode == AEC_MODE_AECNET1);
  return failure == "engine" ? nullptr : &registry;
}
#endif
struct plane_coord_t { float x, y, z; };
struct afe_input_layout_t { const char *input_format; const plane_coord_t *mic_coord; };
struct afe_pcm_config_t {
  int total_ch_num, mic_num, ref_num;
  uint8_t *mic_ids, *ref_ids;
  plane_coord_t *mic_coord;
};
struct afe_config_t {
  afe_pcm_config_t pcm_config;
  uint8_t mic_ids[2], ref_ids[1];
  plane_coord_t coords[2];
  std::string format;
  int afe_type, afe_mode, aec_mode, aec_filter_length, aec_nlp_level, afe_ns_mode, vad_mode;
  int vad_min_speech_ms, vad_min_noise_ms, vad_delay_ms, agc_mode, agc_compression_gain_db, agc_target_level_dbfs;
  int afe_perferred_core, afe_perferred_priority, afe_ringbuf_size, memory_alloc_mode;
  float afe_linear_gain;
  bool aec_init, se_init, ns_init, vad_init, agc_init, wakenet_init, fixed_first_channel;
  bool vad_mute_playback, vad_enable_channel_trigger, debug_init;
  char *ns_model_name, *vad_model_name, *wakenet_model_name, *wakenet_model_name_2;
};
static afe_config_t *live_config = nullptr;
static Manager *live_manager = nullptr;
static unsigned builds = 0;
afe_config_t *afe_config_init(const char *fmt, srmodel_list_t *models, int type, int mode) {
  assert(!live_config && !live_manager);
#ifdef USE_ESP_AFE_AECNET1
  if (type == AFE_TYPE_FAR_FIELD) assert(models == &registry);
#endif
  auto *cfg = live_config = new afe_config_t{};
  cfg->format = fmt;
  cfg->afe_type = type;
  cfg->afe_mode = mode;
  auto &pcm = cfg->pcm_config;
  pcm.mic_ids = cfg->mic_ids;
  pcm.ref_ids = cfg->ref_ids;
  for (char ch : cfg->format) {
    if (ch == 'M') pcm.mic_ids[pcm.mic_num++] = pcm.total_ch_num;
    if (ch == 'R') pcm.ref_ids[pcm.ref_num++] = pcm.total_ch_num;
    ++pcm.total_ch_num;
  }
  return cfg;
}
#ifdef USE_ESP_AFE_MIC_LAYOUT
afe_config_t *afe_config_init_with_layout(const afe_input_layout_t *layout, srmodel_list_t *models, int type, int mode) {
  auto *cfg = afe_config_init(layout->input_format, models, type, mode);
  assert(cfg->pcm_config.mic_num == 2);
  std::copy_n(layout->mic_coord, 2, cfg->coords);
  cfg->pcm_config.mic_coord = cfg->coords;
  return cfg;
}
#endif
afe_config_t *afe_config_check(afe_config_t *cfg) {
#ifdef USE_ESP_AUDIO_STACK_SR_V3
  if (cfg->afe_type == AFE_TYPE_FAR_FIELD) {
    if (failure == "invalid-config") return nullptr;
    if (failure == "wrong-type") cfg->afe_type = AFE_TYPE_FD;
  }
#endif
#ifdef USE_ESP_AFE_AECNET1
  if (cfg->afe_type == AFE_TYPE_FAR_FIELD) {
    if (failure == "downgrade") cfg->aec_mode = AEC_MODE_DR_HIGH_PERF;
    if (failure == "aec-off") cfg->aec_init = false;
    if (failure == "second-ns") cfg->ns_init = true;
    if (failure == "se-off") cfg->se_init = false;
  }
#endif
  return cfg;
}
void afe_config_free(afe_config_t *cfg) {
  assert(!live_manager && live_config && cfg == live_config);
  delete cfg;
  live_config = nullptr;
}
struct esp_afe_sr_iface_t {};
const esp_afe_sr_iface_t *esp_afe_handle_from_config(const afe_config_t *) {
  static esp_afe_sr_iface_t iface;
  return failure == "all-drivers" ? nullptr : &iface;
}
struct esp_gmf_afe_manager_cfg_t {
  afe_config_t *afe_cfg;
  struct Task { int prio, core, stack_size; bool stack_in_internal; } feed_task_setting, fetch_task_setting;
  void *read_cb, *read_ctx, *result_cb, *result_ctx;
};
int esp_gmf_afe_manager_create(esp_gmf_afe_manager_cfg_t *cfg, Manager **out) {
  assert(!live_manager && live_config && cfg->afe_cfg == live_config);
  *out = live_manager = new Manager;
  ++builds;
  return 0;
}
int esp_gmf_afe_manager_get_chunk_size(Manager *, size_t *samples) {
  *samples = live_config->afe_type == AFE_TYPE_FD ? 512 : 1024;
  return 0;
}
int esp_gmf_afe_manager_get_input_ch_num(Manager *, uint8_t *channels) {
  *channels = live_config->pcm_config.total_ch_num;
  if (failure == "shape" && live_config->afe_type != AFE_TYPE_FD) --*channels;
  return 0;
}
void esp_gmf_afe_manager_destroy(Manager *manager) {
  assert(live_manager && manager == live_manager);
  delete manager;
  live_manager = nullptr;
}
