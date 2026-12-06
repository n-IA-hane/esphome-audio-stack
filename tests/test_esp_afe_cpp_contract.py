#!/usr/bin/env python3
"""Static contract checks for the ESP AFE processor."""

from __future__ import annotations

import ast
from pathlib import Path
from test_volume_reference_runtime import method


ROOT = Path(__file__).resolve().parents[1]
AFE = ROOT / "esphome" / "components" / "esp_afe"
AEC = ROOT / "esphome" / "components" / "esp_aec"


def read(name: str) -> str:
    return (AFE / name).read_text(encoding="utf-8")


def read_aec(name: str) -> str:
    return (AEC / name).read_text(encoding="utf-8")


def test_aec_is_initialized_for_live_control() -> None:
    cpp = read("afe_manager.cpp") + read("afe_manager_features.h")
    assert "cfg->aec_init = true;" in cpp
    assert "ESP_AFE_FEATURE_AEC, enabled" in cpp


def test_gmf_dual_mic_feed_uses_direct_ring_slots() -> None:
    cpp = read("afe_manager.cpp") + read("afe_stream.cpp")
    header = read("esp_afe.h")

    assert "xRingbufferSendAcquire" in cpp
    assert "xRingbufferSendComplete" in cpp
    assert "acquire_gmf_feed_slot_" in header
    assert "commit_gmf_feed_slot_" in header

    gmf_start = cpp.index("constexpr bool needs_feed_staging = false;")
    gmf_end = cpp.index("instance->feed_buf = feed_buf;", gmf_start)
    gmf_build = cpp[gmf_start:gmf_end]
    assert "constexpr bool needs_feed_staging = false;" in gmf_build
    assert "if (needs_feed_staging)" in gmf_build
    assert "Failed to allocate staged feed buffer" in gmf_build

    process = cpp[cpp.index("bool EspAfe::process(") :]
    assert "void *gmf_slot = this->staged_feed_slot_;" in process
    assert "this->staged_feed_slot_ = static_cast<int16_t *>(gmf_slot);" in process
    assert "staged_feed_slot_{nullptr}" in header
    assert "stage_afe_input_frame(static_cast<int16_t *>(gmf_slot)" in process


def test_gmf_output_bridge_preserves_frame_boundaries_and_optional_reserve() -> None:
    init = read("__init__.py")
    cpp = read("afe_stream.cpp")
    header = read("esp_afe.h")
    ring = (
        ROOT
        / "esphome"
        / "components"
        / "esp_audio_stack"
        / "audio_core_ring_buffer_caps.h"
    ).read_text(encoding="utf-8")

    assert 'CONF_OUTPUT_PREBUFFER_FRAMES = "output_prebuffer_frames"' in init
    assert "cv.Optional(CONF_OUTPUT_PREBUFFER_FRAMES, default=0)" in init
    assert "output_prebuffer_frames requires mic_num: 2" in init
    assert "set_output_prebuffer_frames" in header

    process = method(read("afe_stream.cpp"), "bool EspAfe::process_(")
    # Native DSP prebuffer duration is exercised by test_afe_prebuffer_runtime;
    # it must not shrink to the smaller transport slice.
    assert "this->fetch_output_ring_->available() >= output_bytes" in process
    assert "static_cast<size_t>(this->output_prebuffer_frames_) + 1U" in process
    assert "this->fetch_output_ring_->read(reinterpret_cast<uint8_t *>(out), output_bytes, 0)" in process

    output_start = cpp.index("esp_gmf_err_io_t EspAfe::gmf_output_release_(")
    output = cpp[output_start : cpp.index("\n#endif", output_start)]
    assert "write_without_replacement(load->buf, load->valid_size, 0, false)" in output
    assert "output size is not frame-aligned" not in output
    assert "size_t nosplit_items_waiting() const;" in ring
    assert "vRingbufferGetInfo(this->handle_()" in ring


def test_dual_mic_agc_runs_after_complete_gmf_frame_assembly() -> None:
    cpp = read("afe_manager.cpp") + read("afe_stream.cpp") + read("esp_afe.cpp")
    header = read("esp_afe.h")

    assert "esp_agc_open(AGC_MODE_2, 16000)" in cpp
    assert "set_agc_config(this->post_afe_agc_" in cpp
    assert "esp_agc_process(this->post_afe_agc_" in cpp
    assert "kPostAfeAgcQuantumSamples = 160" in header
    assert "USE_ESP_AFE_POST_AGC" in header

    config = cpp[cpp.index("const bool use_post_afe_agc") : cpp.index("cfg->afe_perferred_core")]
    assert "afe_mic_channels >= 2" in config
    assert "&& !use_post_afe_agc" in config

    process = method(read("afe_stream.cpp"), "bool EspAfe::process_(")
    read_pos = process.index("fetch_output_ring_->read")
    complete = process.index("if (got == output_bytes)", read_pos)
    agc = process.index("process_post_afe_agc_frame_", complete)
    assert read_pos < complete < agc

    output_start = cpp.index("esp_gmf_err_io_t EspAfe::gmf_output_release_(")
    output = cpp[output_start : cpp.index("\n#endif", output_start)]
    assert "process_post_afe_agc_frame_" not in output
    assert "write_without_replacement(load->buf, load->valid_size" in output


def test_manager_features_are_ready_before_callbacks_can_run() -> None:
    cpp = read("afe_manager_features.h") + read("afe_manager.cpp")
    header = read("esp_afe.h")

    assert "cfg->vad_init = true;" in cpp
    assert "gmf_vad_state_pending_" not in header + cpp
    helper_start = cpp.index("inline esp_gmf_err_t apply_vad_intent(")
    helper = cpp[helper_start : cpp.index("\n}\n", helper_start)]
    assert "esp_gmf_afe_manager_enable_features(manager, ESP_AFE_FEATURE_VAD, enabled)" in helper
    install = cpp[cpp.index("bool EspAfe::install_instance_(") : cpp.index("EspAfe::AfeInstance EspAfe::detach_instance_")]
    assert install.index("apply_vad_intent(this->afe_manager_, this->vad_enabled_.load(") < install.index("this->start_pipeline_()")
    assert install.index("ESP_AFE_FEATURE_AEC") < install.index("this->start_pipeline_()")
    assert "cfg->wakenet_init = false;" in cpp
    assert "cfg->wakenet_model_name = nullptr;" in cpp
    assert "cfg->wakenet_model_name_2 = nullptr;" in cpp


def test_manager_has_no_parallel_gmf_element_or_wakeup_pipeline() -> None:
    cpp = "\n".join(path.read_text() for path in AFE.glob("*.cpp"))
    header = read("esp_afe.h")
    for forbidden in ("esp_gmf_afe_init", "esp_gmf_afe_set_output_callback", "esp_gmf_pipeline_",
                      "esp_gmf_task_", "esp_gmf_port_", "esp_gmf_element_", "gmf_event_cb_",
                      "vcmd_detect_en", "mn_language"):
        assert forbidden not in cpp + header
    assert "esp_gmf_afe_manager_set_read_cb" in cpp
    assert "esp_gmf_afe_manager_set_result_cb" in cpp


def test_esp_afe_uses_current_espressif_afe_dependencies() -> None:
    init = read("__init__.py")
    aec_init = read_aec("__init__.py")

    dependencies = []
    for source in (init, aec_init):
        dependencies.append([
            {keyword.arg: keyword.value.value for keyword in node.keywords
             if isinstance(keyword.value, ast.Constant)}
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "add_idf_component"
        ])
    afe_dependencies, aec_dependencies = dependencies
    gmf = next(item for item in afe_dependencies
               if item.get("name") == "espressif/gmf_ai_audio" and "repo" in item)
    assert (gmf["repo"], gmf["ref"], gmf["path"]) == (
        "https://github.com/espressif/esp-gmf.git",
        "5adde3e2a214d643635ae036e30c2fa5e89f41b3",
        "elements/gmf_ai_audio",
    )
    assert {"name": "espressif/esp-sr", "ref": "2.6.0"} in afe_dependencies
    assert {"name": "espressif/esp-dl", "ref": "3.3.15"} in afe_dependencies
    assert not (AFE / "idf_components" / "gmf_ai_audio").exists()
    assert 'ref="0.8.3"' not in init
    assert {"name": "espressif/esp-sr", "ref": "2.6.0"} in aec_dependencies
    assert {"name": "espressif/esp-dl", "ref": "3.3.15"} in aec_dependencies
    assert 'ref="^2.4.4"' not in aec_init
    assert 'name="espressif/esp-dsp"' not in init + aec_init
    assert 'path=source' in init


def test_afe_rebuild_timeout_never_destroys_a_busy_instance() -> None:
    cpp = read("esp_afe.cpp")
    rebuild = cpp[
        cpp.index("bool EspAfe::recreate_instance_(") :
        cpp.index("\nbool EspAfe::", cpp.index("bool EspAfe::recreate_instance_(") + 1)
    ]

    quiesce = cpp[cpp.index("bool EspAfe::quiesce_process_(") : cpp.index("bool EspAfe::recreate_instance_(")]
    timeout = quiesce.index("Drain timeout waiting for process() to quiesce")
    abort = quiesce.index("if (!drained)")
    detach = rebuild.index("AfeInstance old = this->detach_instance_()")
    assert timeout < abort
    assert rebuild.index("if (!this->quiesce_process_(DRAIN_WAIT_TIMEOUT)) return false;") < detach
    assert "this->drain_request_.store(false, std::memory_order_seq_cst);" in quiesce[abort:]
    assert "return drained;" in quiesce[abort:]
    wait = quiesce[quiesce.index("this->process_drain_waiter_.store(waiter") : timeout]
    assert wait.count("this->process_busy_.load(std::memory_order_seq_cst)") >= 2


def test_rebuild_state_is_published_without_racing_live_afe_fields() -> None:
    cpp = read("esp_afe.cpp")
    header = read("esp_afe.h")

    assert "std::atomic<bool> instance_ready_{false};" in header
    assert "std::atomic<int> last_spec_process_size_{0};" in header
    assert "std::atomic<int> last_spec_fetch_size_{0};" in header
    assert "return this->instance_ready_.load(std::memory_order_acquire);" in header

    frame_spec = cpp[cpp.index("FrameSpec EspAfe::frame_spec() const") : cpp.index("\nFeatureControl EspAfe::")]
    assert "process_chunksize_" not in frame_spec
    assert "fetch_chunksize_" not in frame_spec
    assert frame_spec.count(".load(std::memory_order_acquire)") == 3

    process = method(read("afe_stream.cpp"), "bool EspAfe::process_(")
    busy = process.index("this->process_busy_.store(true, std::memory_order_seq_cst);")
    drain = process.index("this->drain_request_.load(std::memory_order_seq_cst)")
    first_live_size = process.index("int qs = this->process_chunksize_")
    assert busy < drain < first_live_size

    setter = cpp[cpp.index("void EspAfe::set_processing_active") : cpp.index("\nbool EspAfe::retire_processing_session_")]
    assert "ScopedLock" not in setter and "this->start_pipeline_()" not in setter
    assert "xTaskNotifyGive(this->reconfigure_task_handle_)" in setter
    service_start = cpp.index("bool EspAfe::service_processing_request_")
    service = cpp[service_start : cpp.index("\n}\n", service_start) + 2]
    assert service.index("ScopedLock lock") < service.index("this->start_pipeline_()")

    release = cpp[cpp.index("void EspAfe::release_runtime_buffers_()") : cpp.index("\nEspAfe::~EspAfe()")]
    assert "this->direct_feed_signal_ = nullptr;" not in release
