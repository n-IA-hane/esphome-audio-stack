// Feed whole transport periods into the production bridge. The simulated
// native feed size changes across profiles while public PCM stays at 16 ms.
void check_pcm(EspAfe &afe, const std::string &fmt) {
  constexpr int quantum = 256;
  const int mics = afe.mic_num_;
  const auto spec = afe.frame_spec();
  assert(spec.mic_channels == mics && spec.ref_channels == 1 && spec.sample_rate == 16000);
  assert(spec.input_samples == quantum && spec.output_samples == quantum && spec.supports_planar_input);
  assert(afe.frame_spec_revision_ == 1);
  assert(afe.afe_config_->format == fmt && afe.total_channels_ == int(fmt.size()));
  assert(afe.afe_config_->se_init == (mics == 2));
  assert(afe.afe_config_->aec_init && afe.afe_manager_->aec);
  auto *coords = afe.afe_config_->pcm_config.mic_coord;
#ifdef USE_ESP_AFE_MIC_LAYOUT
  assert(coords && mics == 2);
  assert(std::abs(coords[0].x + 0.02375f) < 1e-7f && std::abs(coords[1].x - 0.02375f) < 1e-7f);
  for (int i = 0; i < 2; ++i) assert(!coords[i].y && !coords[i].z);
#else
  assert(!coords);
#endif

  int16_t left[1024], right[1024], reference[1024], dual[2048], mono[1024], output[quantum];
  const int count = afe.feed_chunksize_;
  assert(count == (afe.afe_type_ == AFE_TYPE_FD ? 512 : 1024));
  for (int i = 0; i < count; ++i) {
    dual[2*i] = left[i] = 100 + i;
    dual[2*i+1] = right[i] = -200 - i;
    reference[i] = 2000 + i;
    mono[i] = -4000 + i;
  }
  for (bool planar : {false, true}) {
    if (planar) {
      esp_gmf_payload_t data{mono, count * sizeof(int16_t), count * sizeof(int16_t)};
      assert(afe.gmf_output_release_(&data, 0) == ESP_GMF_IO_OK);
    }
    for (int offset = 0; offset < count; offset += quantum) {
      const int16_t *planes[] = {left + offset, right + offset};
      std::fill_n(output, quantum, 9876);
      const bool ready = planar ? afe.process_planar(planes, reference + offset, output, mics)
                                : afe.process(mics == 1 ? left + offset : dual + 2*offset, reference + offset, output, mics);
      assert(ready == planar);
      for (int i = 0; i < quantum; ++i) assert(output[i] == (ready ? mono[offset+i] : 0));
    }
    int16_t feed[4096];
    const size_t bytes = count * fmt.size() * sizeof(int16_t);
    esp_gmf_payload_t data{feed, bytes, 0};
    assert(afe.gmf_input_acquire_(&data, bytes, 0) == ESP_GMF_IO_OK && data.valid_size == bytes);
    for (int i = 0; i < count; ++i) {
      const auto *sample = feed + i * fmt.size();
      assert(sample[0] == left[i] && sample[fmt.size()-1] == reference[i]);
      if (mics == 2) assert(sample[1] == right[i]);
      if (fmt.find('N') != std::string::npos) assert(sample[mics] == 0);
    }
  }
}

void exercise(int mics, const char *override_fmt, const char *expected_fmt) {
  EspAfe afe;
  afe.set_mic_num(mics);
  afe.set_input_format_override(override_fmt);
#ifdef USE_ESP_AFE_MIC_LAYOUT
  afe.set_mic_spacing_mm(47.5f);
#endif
  afe.aec_enabled_ = true;
  afe.processing_request_ = 1;
#if defined(USE_ESP_AFE_AECNET1) && ESP_AFE_AECNET1_TYPE == 3
  afe.set_afe_type(AFE_TYPE_FD);
  assert(afe.recreate_instance_(false) && afe.afe_config_->aec_mode == AEC_MODE_AECNET1);
  check_pcm(afe, expected_fmt);
  if (mics == 1) {
    const unsigned before = builds;
    assert(!afe.reinit_by_name("far_field_high_perf"));
    assert(builds == before && afe.afe_config_->aec_mode == AEC_MODE_AECNET1);
  } else {
    assert(afe.reinit_by_name("far_field_high_perf") && afe.afe_config_->aec_mode == AEC_MODE_DR_HIGH_PERF);
  }
  assert(afe.reinit_by_name("fd_low_cost") && afe.afe_config_->aec_mode == AEC_MODE_AECNET1);
  check_pcm(afe, expected_fmt);
  afe.cleanup();
  assert(!live_config && !live_manager && !live_allocations);
  return;
#elif defined(USE_ESP_AFE_AECNET1)
  afe.set_afe_type(AFE_TYPE_FAR_FIELD);
  afe.set_ns_enabled(true);
  assert(!afe.is_ns_enabled());
  failure = "model";
  assert(!afe.recreate_instance_(false) && !afe.is_initialized() && !live_config && !live_manager);
  failure.clear();
  assert(afe.recreate_instance_(false) && afe.afe_config_->aec_mode == AEC_MODE_AECNET1);
  check_pcm(afe, expected_fmt);
#else
  afe.set_ns_enabled(false);
#endif
  assert(afe.reinit_by_name("fd_high_perf"));
  assert(afe.get_mode_name() == "fd_high_perf" && afe.afe_config_->aec_mode == 6);
  check_pcm(afe, expected_fmt);

#ifdef USE_ESP_AUDIO_STACK_SR_V3
  if (mics == 1) {
    const unsigned before = builds;
    assert(!afe.reinit_by_name("far_field_high_perf") && !afe.reinit_by_name("far_field_low_cost"));
    assert(builds == before && afe.get_mode_name() == "fd_high_perf");
    check_pcm(afe, expected_fmt);
    afe.cleanup();
    assert(!live_config && !live_manager && !live_allocations);
    return;
  }
  for (const char *why : {"invalid-config", "wrong-type"}) {
    const unsigned before = builds;
    failure = why;
    assert(!afe.reinit_by_name("far_field_high_perf"));
    assert(builds == before + 1 && afe.get_mode_name() == "fd_high_perf");
    assert(afe.afe_config_->afe_type == AFE_TYPE_FD && afe.afe_config_->aec_mode == 6);
    check_pcm(afe, expected_fmt);
    failure.clear();
  }
#ifdef USE_ESP_AFE_AECNET1
  assert(afe.feature_control(AudioFeature::NS) == FeatureControl::NOT_SUPPORTED);
  assert(!afe.enable_ns() && !afe.is_ns_enabled());
  for (const char *why : {"bundle", "model", "engine", "downgrade", "aec-off", "second-ns", "se-off", "shape"}) {
    const unsigned before = builds;
    failure = why;
    assert(!afe.reinit_by_name("far_field_low_cost"));
    assert(afe.get_mode_name() == "fd_high_perf" && afe.afe_config_->aec_mode == 6);
    assert(builds == before + (failure == "shape" ? 2 : 1));
    check_pcm(afe, expected_fmt);
    failure.clear();
  }
#else
  assert(afe.feature_control(AudioFeature::NS) == FeatureControl::RESTART_REQUIRED);
  assert(afe.enable_ns() && afe.is_ns_enabled());
#endif
  for (const char *preset : {"far_field_low_cost", "far_field_high_perf"}) {
    assert(afe.reinit_by_name(preset) && afe.get_mode_name() == preset);
    const bool high = !std::strcmp(preset, "far_field_high_perf");
    const auto *cfg = afe.afe_config_;
    assert(cfg->afe_type == AFE_TYPE_FAR_FIELD && cfg->afe_mode == int(high));
#ifdef USE_ESP_AFE_AECNET1
    assert(cfg->aec_mode == AEC_MODE_AECNET1 && !cfg->ns_init && !afe.enable_ns());
#else
    assert(cfg->aec_mode == (high ? AEC_MODE_DR_HIGH_PERF : AEC_MODE_DR_LOW_COST) && cfg->ns_init);
#endif
    check_pcm(afe, expected_fmt);
  }
  assert(afe.reinit_by_name("fd_low_cost") && afe.get_mode_name() == "fd_low_cost");
  assert(afe.afe_config_->aec_mode == 5);
  check_pcm(afe, expected_fmt);

  // A failed rollback must never send unprocessed microphone audio.
  failure = "all-drivers";
  assert(!afe.reinit_by_name("far_field_high_perf"));
  assert(!afe.is_initialized() && !afe.afe_manager_ && !live_config);
  int16_t in[512], out[256];
  std::fill_n(in, 512, 1234);
  std::fill_n(out, 256, 5678);
  assert(!afe.process(in, in, out, mics));
  for (auto v : out) assert(v == 0);
  failure.clear();
  assert(afe.reinit_by_name("fd_low_cost"));
  check_pcm(afe, expected_fmt);
#else
  assert(!afe.reinit_by_name("far_field_low_cost") && !afe.reinit_by_name("far_field_high_perf"));
  assert(afe.get_mode_name() == "fd_high_perf");
#endif
  afe.cleanup();
  assert(!live_config && !live_manager && !live_allocations);
}

int main() {
#if !defined(USE_ESP_AFE_MIC_LAYOUT) && (!defined(USE_ESP_AFE_AECNET1) || ESP_AFE_AECNET1_TYPE == 3)
  exercise(1, nullptr, "MR");
  exercise(1, "MNR", "MNR");
#endif
  exercise(2, nullptr, "MMR");
  exercise(2, "MMNR", "MMNR");
}
