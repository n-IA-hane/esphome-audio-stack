"""Exercise the real AFE builder and mode changes without vendor binaries."""
from pathlib import Path
import subprocess

import pytest

from afe_admission_support import afe_sources
from test_afe_rebuild_runtime import rebuild_source
from test_volume_reference_runtime import method

FIXTURES = Path(__file__).parent / "fixtures"


def afe_source():
    # Keep the existing host scheduler, allocator and rings, replacing the
    # previous fake builder with the real one and adapting only its vendor API.
    host = rebuild_source().replace("uint8_t data[128]", "uint8_t data[8192]")
    host = host[:host.index("struct afe_pcm_config_t")] + (
        FIXTURES / "afe_v3_vendor.inc"
    ).read_text() + host[host.index("struct esp_gmf_payload_t"):]
    manager = afe_sources("afe_manager.cpp")
    core = afe_sources("esp_afe.cpp")
    header = afe_sources("esp_afe.h")
    api = "\n".join(method(header, signature) for signature in (
        "bool is_se_enabled()", "bool is_ns_enabled()", "std::string get_mode_name()",
        "void set_mic_num(", "void set_ns_enabled(", "void set_afe_type(",
    ))
    api += "\n#ifdef USE_ESP_AFE_MIC_LAYOUT\n" + method(header, "void set_mic_spacing_mm(") + "\n#endif\n"
    host = host.replace("bool is_se_enabled()const{return se_enabled_;}", api)
    declarations = """
 int mic_num_ = 1, aec_filter_length_ = 4, aec_nlp_level_ = 1;
 int vad_mode_ = 3, vad_min_speech_ms_ = 128, vad_min_noise_ms_ = 1000, vad_delay_ms_ = 128;
 bool vad_mute_playback_ = false, vad_enable_channel_trigger_ = false;
 int agc_compression_gain_ = 9, agc_target_level_ = 3, memory_alloc_mode_ = 3;
 int task_core_ = 1, task_priority_ = 5, ringbuf_size_ = 8;
 int feed_task_priority_ = 5, feed_task_core_ = 0, feed_task_stack_size_ = 4096;
 int fetch_task_priority_ = 5, fetch_task_core_ = 1, fetch_task_stack_size_ = 4096;
 float afe_linear_gain_ = 1, mic_spacing_mm_ = 0;
 char input_format_override_[5]{};
 void set_input_format_override(const char *);
 int afe_mic_channels_() const;
 aec_mode_t derive_aec_mode_() const;
 static int effective_feed_task_stack_size(int, const afe_config_t *);
 void configure_afe_features_(afe_config_t *, int);
 bool build_instance_(AfeInstance *);
 void destroy_instance_(AfeInstance *);
 bool reconfigure(int, int);
 bool reinit_by_name(const char *);
 FrameSpec frame_spec() const;
 FeatureControl feature_control(AudioFeature) const;
 bool enable_ns();
 """
    host = host[:host.index(" int afe_mic_channels_()const")] + declarations + host[host.index(" bool start_pipeline_();"):]
    stack = manager[manager.index("template<typename Setting>"):manager.index("int EspAfe::effective_feed_task_stack_size")]
    presets = core[core.index("struct AfeModePreset"):core.index("void EspAfe::set_input_format_override")]
    functions = [method(manager, name) for name in (
        "int EspAfe::effective_feed_task_stack_size", "aec_mode_t EspAfe::derive_aec_mode_",
        "int EspAfe::afe_mic_channels_", "void EspAfe::configure_afe_features_",
        "bool EspAfe::build_instance_", "void EspAfe::destroy_instance_",
    )]
    functions.extend(method(core, name) for name in (
        "void EspAfe::set_input_format_override", "bool EspAfe::reconfigure(",
        "bool EspAfe::reinit_by_name(const char", "bool EspAfe::enable_ns()",
        "FeatureControl EspAfe::feature_control(", "FrameSpec EspAfe::frame_spec(",
    ))
    checks = (FIXTURES / "afe_v3_runtime.cpp").read_text()
    processor = FIXTURES.parents[1] / "esphome/components/esp_audio_stack/audio_core_processor.h"
    return "\n".join([f'#include "{processor}"', host, stack, presets, *functions, checks])


SR3 = "-DUSE_ESP_AUDIO_STACK_SR_V3"
NEURAL = "-DUSE_ESP_AFE_AECNET1"


@pytest.mark.parametrize("flags", [
    pytest.param(["-DCONFIG_IDF_TARGET_ESP32P4"], id="p4-es"),
    pytest.param([SR3], id="dr"),
    pytest.param([SR3, NEURAL, "-DESP_AFE_AECNET1_TYPE=4"], id="neural"),
    pytest.param([SR3, NEURAL, "-DESP_AFE_AECNET1_TYPE=3"], id="neural-fd"),
    pytest.param([SR3, NEURAL, "-DESP_AFE_AECNET1_TYPE=4", "-DUSE_ESP_AFE_MIC_LAYOUT"], id="neural-spacing"),
])
def test_afe_layout_reconfigure_and_rollback(tmp_path, flags):
    source = tmp_path / "afe.cpp"
    source.write_text(afe_source())
    binary = tmp_path / "afe"
    built = subprocess.run(["g++", "-std=c++17", "-fsanitize=address,undefined", *flags,
                            str(source), "-o", str(binary)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
