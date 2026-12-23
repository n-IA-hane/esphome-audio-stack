# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

import math
from pathlib import Path

from esphome import automation
import esphome.codegen as cg
from esphome.components import microphone, psram
from esphome.components.esp32 import add_idf_component
import esphome.config_validation as cv
import esphome.final_validate as fv
from esphome.const import CONF_ID, CONF_MICROPHONE, CONF_MODE, CONF_MODEL, CONF_TYPE, Framework
from esphome.core import CORE

CODEOWNERS = ["@n-IA-hane"]
DEPENDENCIES = ["esp32"]

_SUPPORTED_VARIANTS = ("ESP32S3", "ESP32P4")


def _validate_esp32_variant(config):
    if CORE.is_esp32:
        from esphome.components import esp32

        variant = esp32.get_esp32_variant()
        if variant not in _SUPPORTED_VARIANTS:
            raise cv.Invalid(
                f"esp_afe requires {' or '.join(_SUPPORTED_VARIANTS)}, got {variant}"
            )
    return config


def _neural_defaults(config):
    if isinstance(config, dict) and cv.boolean(config.get(CONF_AECNET1, False)):
        config = config.copy()
        config.setdefault(CONF_TYPE, "far_field" if cv.int_(config.get(CONF_MIC_NUM, 1)) == 2 else "fd")
        config.setdefault(CONF_NS_ENABLED, False)
    return config


def _validate_feature_config(config):
    if config[CONF_TYPE] == "far_field" and config[CONF_MIC_NUM] != 2:
        raise cv.Invalid("far_field requires mic_num: 2. Use type: fd with one microphone.", path=[CONF_TYPE])
    if config[CONF_AECNET1]:
        if config[CONF_TYPE] not in ("fd", "far_field"):
            raise cv.Invalid("aecnet1 requires type: fd or far_field", path=[CONF_TYPE])
        if config[CONF_NS_ENABLED]:
            raise cv.Invalid("AECNet1 includes noise suppression. Set ns_enabled: false.", path=[CONF_NS_ENABLED])
    if CONF_MIC_SPACING_MM in config:
        if config[CONF_MIC_NUM] != 2 or not math.isfinite(config[CONF_MIC_SPACING_MM]):
            raise cv.Invalid("mic_spacing_mm requires two microphones and a finite distance",
                             path=[CONF_MIC_SPACING_MM])

    if config[CONF_SE_ENABLED] and config[CONF_MIC_NUM] < 2:
        raise cv.Invalid("se_enabled requires mic_num: 2")
    if config[CONF_MIC_NUM] >= 2 and not config[CONF_SE_ENABLED]:
        raise cv.Invalid(
            "dual-mic esp_afe requires se_enabled: true (SE/BSS is structural)"
        )
    fmt = config[CONF_INPUT_FORMAT].lower()
    if fmt != "auto" and fmt.count("m") != config[CONF_MIC_NUM]:
        raise cv.Invalid(f"input_format: {fmt} requires mic_num: {fmt.count('m')}", path=[CONF_INPUT_FORMAT])
    if config[CONF_OUTPUT_PREBUFFER_FRAMES] > 0 and config[CONF_MIC_NUM] < 2:
        raise cv.Invalid("output_prebuffer_frames requires mic_num: 2")
    return config


AudioProcessor = cg.esphome_ns.namespace("audio_core").class_("AudioProcessor")

esp_afe_ns = cg.esphome_ns.namespace("esp_afe")
EspAfe = esp_afe_ns.class_("EspAfe", cg.Component, AudioProcessor)
SetModeAction = esp_afe_ns.class_("SetModeAction", automation.Action)

CONF_ESP_AFE_ID = "esp_afe_id"
CONF_MIC_NUM = "mic_num"
CONF_AEC_ENABLED = "aec_enabled"
CONF_AECNET1 = "aecnet1"
CONF_MIC_SPACING_MM = "mic_spacing_mm"
CONF_AEC_FILTER_LENGTH = "aec_filter_length"
CONF_AEC_NLP_LEVEL = "aec_nlp_level"
CONF_SE_ENABLED = "se_enabled"
CONF_NS_ENABLED = "ns_enabled"
CONF_VAD_ENABLED = "vad_enabled"
CONF_AGC_ENABLED = "agc_enabled"
CONF_POST_AFE_AGC_SUPPORT = "post_afe_agc_support"
CONF_AGC_COMPRESSION_GAIN = "agc_compression_gain"
CONF_AGC_TARGET_LEVEL = "agc_target_level"
CONF_VAD_MODE = "vad_mode"
CONF_VAD_MIN_SPEECH_MS = "vad_min_speech_ms"
CONF_VAD_MIN_NOISE_MS = "vad_min_noise_ms"
CONF_VAD_DELAY_MS = "vad_delay_ms"
CONF_VAD_MUTE_PLAYBACK = "vad_mute_playback"
CONF_VAD_ENABLE_CHANNEL_TRIGGER = "vad_enable_channel_trigger"
CONF_CONTINUOUS_VAD = "continuous_vad"
CONF_MEMORY_ALLOC_MODE = "memory_alloc_mode"
CONF_AFE_LINEAR_GAIN = "afe_linear_gain"
CONF_TASK_CORE = "task_core"
CONF_TASK_PRIORITY = "task_priority"
CONF_RINGBUF_SIZE = "ringbuf_size"
CONF_FEED_TASK_CORE = "feed_task_core"
CONF_FEED_TASK_PRIORITY = "feed_task_priority"
CONF_FEED_TASK_STACK_SIZE = "feed_task_stack_size"
CONF_FETCH_TASK_CORE = "fetch_task_core"
CONF_FETCH_TASK_PRIORITY = "fetch_task_priority"
CONF_FETCH_TASK_STACK_SIZE = "fetch_task_stack_size"
CONF_RECONFIGURE_TASK_CORE = "reconfigure_task_core"
CONF_RECONFIGURE_TASK_PRIORITY = "reconfigure_task_priority"
CONF_RECONFIGURE_TASK_STACK_SIZE = "reconfigure_task_stack_size"
CONF_RECONFIGURE_TASK_STACK_MEMORY = "reconfigure_task_stack_memory"
CONF_FEED_BUF_IN_PSRAM = "feed_buf_in_psram"
CONF_FEED_RING_IN_PSRAM = "feed_ring_in_psram"
CONF_FETCH_RING_IN_PSRAM = "fetch_ring_in_psram"
CONF_INPUT_FORMAT = "input_format"
CONF_OUTPUT_PREBUFFER_FRAMES = "output_prebuffer_frames"
CONF_GMF_SOURCE = "gmf_source"
CONF_WAKENET = "wakenet"
CONF_ON_WAKE_WORD_DETECTED = "on_wake_word_detected"

# Intersection of Kconfig options and model directories in pinned ESP-SR 2.6.2.
# Validate without downloading the IDF component during ESPHome configuration.
WAKENET_MODELS = """
wn10_alexa wn10_de_halloesp wn10_deepseek wn10_dou4bao1dou4bao1 wn10_en_heybuddy wn10_es_holaesp
wn10_fr_bonjouresp wn10_heyhermes wn10_heynova wn10_heypamet wn10_hiesp wn10_hilexin_int16
wn10_himuse wn10_ja_airisu wn10_ja_konnichihaesp wn10_mosaico wn10_nihaoxiaozhi
wn10_nihaoxiaozhi_int16 wn10_pt_olaesp wn10_ru_privetesp wn10_shuang1er2 wn10_sophia
wn10_tu2tu2ni3hao3 wn10_xiaoaitongxue wn10_xiaoaitongxue_int16 wn10s_hilexin wn9_alexa
wn9_astrolabe_tts wn9_bluechip_tts2 wn9_computer_tts wn9_hai1xiao3ou1_tts3 wn9_hai1xiao3xiang4_tts3
wn9_haixiaowu_tts wn9_heyily_tts2 wn9_heyivy_tts2 wn9_heykira_tts3 wn9_heyprinter_tts
wn9_heywanda_tts wn9_heywillow_tts wn9_hiandy_tts2 wn9_hiesp wn9_hifairy_tts2 wn9_hijason_tts2
wn9_hijolly_tts2 wn9_hijoy_tts wn9_hilexin wn9_hilili_tts wn9_himfive wn9_himiaomiao_tts
wn9_hitelly_tts wn9_hiwalle_tts2 wn9_jarvis_tts wn9_linaiban_tts2 wn9_miaomiaotongxue_tts
wn9_mycroft_tts wn9_ni3hao3xiao3mai4_tts2 wn9_ni3hao3xiao3rui4_tts3 wn9_nihaobaiying_tts2
wn9_nihaodongdong_tts2 wn9_nihaomiaoban_tts2 wn9_nihaoxiaoan_tts2 wn9_nihaoxiaoxin_tts
wn9_nihaoxiaoyi_tts2 wn9_nihaoxiaozhi_tts wn9_sophia_tts wn9_xiao3feng1xiao3feng1_tts3
wn9_xiao3jia1xiao3jia1_tts3 wn9_xiaoaitongxue wn9_xiaobinxiaobin_tts wn9_xiaojianxiaojian_tts2
wn9_xiaokangtongxue_tts2 wn9_xiaolongxiaolong_tts wn9_xiaoluxiaolu_tts2 wn9_xiaomeitongxue_tts
wn9_xiaomingtongxue_tts2 wn9_xiaosurou_tts2 wn9_xiaotexiaote_tts2 wn9_xiaoyaxiaoya_tts2
wn9_xiaoyutongxue_tts2 wn9l_fr_bonjouresp_tts3 wn9l_histackchan_tts3 wn9l_ja_konnichihaesp_tts3
wn9l_ni3hao3xing1bao3_tts3 wn9l_nihaoxiaozhi_tts3 wn9l_xiaoaitongxue wn9s_hiesp wn9s_hijason
wn9s_hilexin wn9s_nihaoxiaozhi
""".split()

WAKENET_SCHEMA = cv.Schema(
    {
        cv.Required(CONF_MODEL): cv.one_of(*WAKENET_MODELS, lower=True),
        cv.GenerateID(CONF_MICROPHONE): cv.use_id(microphone.Microphone),
        cv.Required(CONF_ON_WAKE_WORD_DETECTED): automation.validate_automation(single=True),
    }
)

AFE_TYPES = {
    "far_field": 4,  # AFE_TYPE_FAR_FIELD, one output for the external detector
    "sr": 0,  # AFE_TYPE_SR: speech recognition, linear AEC (preserves spectrum for MWW)
    "vc": 1,  # AFE_TYPE_VC: voice communication, nonlinear AEC (residual suppressor)
    "fd": 3,  # AFE_TYPE_FD: full-audio stack pipeline (esp-sr 2.4+), NLP baked in for two-way speech
}

AFE_MODES = {
    "low_cost": 0,  # AFE_MODE_LOW_COST
    "high_perf": 1,  # AFE_MODE_HIGH_PERF
}

AEC_NLP_LEVELS = {
    "normal": 0,
    "aggressive": 1,
    "very_aggressive": 2,
}

MEMORY_ALLOC_MODES = {
    "more_internal": 1,
    "internal_psram_balance": 2,
    "more_psram": 3,
}

INPUT_FORMATS = {
    "auto": "",
    "mr": "MR",
    "mnr": "MNR",
    "mmr": "MMR",
    "mmnr": "MMNR",
}


def _validate_task_layout(config):
    if config[CONF_FEED_TASK_CORE] == config[CONF_FETCH_TASK_CORE]:
        raise cv.Invalid(
            "feed_task_core and fetch_task_core must be different; "
            "Espressif GMF AFE troubleshooting recommends separate cores "
            "to avoid AFE task watchdog timeouts"
        )
    return config


def _validate_reconfigure_memory(config):
    if config[CONF_RECONFIGURE_TASK_STACK_MEMORY] == 2:
        cv.requires_component("psram")(True)
    return config


CONFIG_SCHEMA = cv.All(
    cv.require_esphome_version(2026, 12, 0),
    cv.only_with_framework(Framework.ESP_IDF),
    cv.requires_component(psram.DOMAIN),
    _neural_defaults,
    cv.Schema(
        {
            # Development override for an identified, unpublished GMF candidate.
            # The path is the gmf_ai_audio component directory, not another engine.
            cv.Optional(CONF_GMF_SOURCE): cv.directory,
            cv.GenerateID(): cv.declare_id(EspAfe),
            cv.Optional(CONF_WAKENET): WAKENET_SCHEMA,
            cv.Optional(CONF_TYPE, default="sr"): cv.enum(AFE_TYPES, lower=True),
            cv.Optional(CONF_MODE, default="low_cost"): cv.enum(AFE_MODES, lower=True),
            cv.Optional(CONF_MIC_NUM, default=1): cv.int_range(min=1, max=2),
            cv.Optional(CONF_AEC_ENABLED, default=True): cv.boolean,
            cv.Optional(CONF_AECNET1, default=False): cv.boolean,
            cv.Optional(CONF_MIC_SPACING_MM): cv.float_range(min=0, min_included=False),
            cv.Optional(CONF_AEC_FILTER_LENGTH, default=4): cv.int_range(min=1, max=8),
            cv.Optional(CONF_AEC_NLP_LEVEL, default="aggressive"): cv.enum(
                AEC_NLP_LEVELS, lower=True
            ),
            cv.Optional(CONF_SE_ENABLED, default=False): cv.boolean,
            cv.Optional(CONF_NS_ENABLED, default=True): cv.boolean,
            cv.Optional(CONF_VAD_ENABLED, default=False): cv.boolean,
            cv.Optional(CONF_VAD_MODE, default=3): cv.int_range(min=0, max=4),
            cv.Optional(CONF_VAD_MIN_SPEECH_MS, default=128): cv.int_range(
                min=32, max=60000
            ),
            cv.Optional(CONF_VAD_MIN_NOISE_MS, default=1000): cv.int_range(
                min=64, max=60000
            ),
            cv.Optional(CONF_VAD_DELAY_MS, default=128): cv.int_range(min=0, max=60000),
            cv.Optional(CONF_VAD_MUTE_PLAYBACK, default=False): cv.boolean,
            cv.Optional(CONF_VAD_ENABLE_CHANNEL_TRIGGER, default=False): cv.boolean,
            # When true, VAD is allowed to keep the microphone path alive
            # without an external consumer. Default false keeps VAD available as
            # a runtime feature, but prevents boot/background mic ownership.
            cv.Optional(CONF_CONTINUOUS_VAD, default=False): cv.boolean,
            cv.Optional(CONF_AGC_ENABLED, default=True): cv.boolean,
            cv.Optional(CONF_POST_AFE_AGC_SUPPORT, default="auto"): cv.Any(
                cv.boolean, cv.one_of("auto", lower=True)
            ),
            cv.Optional(CONF_AGC_COMPRESSION_GAIN, default=9): cv.int_range(
                min=0, max=30
            ),
            cv.Optional(CONF_AGC_TARGET_LEVEL, default=3): cv.int_range(min=0, max=31),
            cv.Optional(CONF_MEMORY_ALLOC_MODE, default="more_psram"): cv.enum(
                MEMORY_ALLOC_MODES, lower=True
            ),
            cv.Optional(CONF_AFE_LINEAR_GAIN, default=1.0): cv.float_range(
                min=0.1, max=10.0
            ),
            cv.Optional(CONF_TASK_CORE, default=1): cv.int_range(min=0, max=1),
            cv.Optional(CONF_TASK_PRIORITY, default=5): cv.int_range(min=1, max=24),
            cv.Optional(CONF_RINGBUF_SIZE, default=8): cv.int_range(min=2, max=32),
            # Official esp_gmf_afe_manager task knobs. Espressif defaults put
            # feed and fetch on different cores to avoid AFE task watchdog
            # contention under load.
            cv.Optional(CONF_FEED_TASK_CORE, default=0): cv.int_range(min=0, max=1),
            cv.Optional(CONF_FEED_TASK_PRIORITY, default=5): cv.int_range(
                min=1, max=23
            ),
            cv.Optional(CONF_FEED_TASK_STACK_SIZE, default=3072): cv.int_range(
                min=1024, max=16384
            ),
            cv.Optional(CONF_FETCH_TASK_CORE, default=1): cv.int_range(min=0, max=1),
            cv.Optional(CONF_FETCH_TASK_PRIORITY, default=5): cv.int_range(
                min=1, max=23
            ),
            cv.Optional(CONF_FETCH_TASK_STACK_SIZE, default=3072): cv.int_range(
                min=1024, max=16384
            ),
            cv.Optional(CONF_RECONFIGURE_TASK_CORE, default=0): cv.int_range(min=-1, max=1),
            cv.Optional(CONF_RECONFIGURE_TASK_PRIORITY, default=4): cv.int_range(min=1, max=23),
            cv.Optional(CONF_RECONFIGURE_TASK_STACK_SIZE, default=12288): cv.int_range(min=4096, max=32768),
            cv.Optional(CONF_RECONFIGURE_TASK_STACK_MEMORY, default="auto"): cv.enum(
                {"auto": 0, "internal": 1, "psram": 2}, lower=True
            ),
            # Layout uses one M per physical microphone and one R for playback.
            # An optional N reserves an unused input channel.
            cv.Optional(CONF_INPUT_FORMAT, default="auto"): cv.enum(
                INPUT_FORMATS, lower=True
            ),
            # Buffer placement knobs. Default false = internal RAM (fastest on
            # Core 0); set true to free internal at the cost of PSRAM traffic.
            #   feed_buf_in_psram   : accepted for compatibility. The feed ring owns all staging.
            #   feed_ring_in_psram  : ~12 KB staging ring written every frame (~20 us/frame)
            #   fetch_ring_in_psram : ~4 KB output ring read every frame (~6.8 us/frame)
            cv.Optional(CONF_FEED_BUF_IN_PSRAM, default=False): cv.boolean,
            cv.Optional(CONF_FEED_RING_IN_PSRAM, default=False): cv.boolean,
            cv.Optional(CONF_FETCH_RING_IN_PSRAM, default=False): cv.boolean,
            # The dual-mic GMF path is asynchronous. An opt-in processed-frame
            # reserve absorbs bounded scheduler jitter without blocking the
            # realtime audio consumer. Zero preserves the existing behavior.
            cv.Optional(CONF_OUTPUT_PREBUFFER_FRAMES, default=0): cv.int_range(
                min=0, max=2
            ),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _validate_esp32_variant,
    _validate_feature_config,
    _validate_task_layout,
    _validate_reconfigure_memory,
)


def _post_agc_required(config):
    if config[CONF_MIC_NUM] < 2:
        return False
    switches = fv.full_config.get().get("switch", [])
    has_switch = any(
        switch.get("platform") == "esp_afe"
        and switch.get(CONF_ESP_AFE_ID) == config[CONF_ID]
        and "agc" in switch
        for switch in switches
    )
    requested = config[CONF_AGC_ENABLED] or has_switch
    support = config[CONF_POST_AFE_AGC_SUPPORT]
    if support is False and requested:
        raise cv.Invalid("post_afe_agc_support: false conflicts with dual-mic AGC or its switch")
    return support is True or (support == "auto" and requested)


def _final_validate_sr3(config):
    needs_v3 = config[CONF_AECNET1] or config[CONF_TYPE] == "far_field" or CONF_MIC_SPACING_MM in config
    if not needs_v3:
        return config

    from esphome.components.esp_audio_stack.esp_sr import is_legacy_p4

    if is_legacy_p4(fv.full_config.get()):
        raise cv.Invalid("far_field, aecnet1 and mic_spacing_mm need ESP-SR 3. "
                         "ESP32-P4 engineering samples use ESP-SR 2.6.2.")
    if config[CONF_AECNET1] and any(
        item.get("platform") == "esp_afe" and item.get(CONF_ESP_AFE_ID) == config[CONF_ID] and "ns" in item
        for item in fv.full_config.get().get("switch", [])
    ):
        raise cv.Invalid("Remove the esp_afe ns switch. AECNet1 includes noise suppression.")
    return config


def _final_validate_wakenet(config):
    if wake := config.get(CONF_WAKENET):
        full = fv.full_config.get()
        mic = next((m for m in full.get("microphone", []) if m[CONF_ID] == wake[CONF_MICROPHONE]), {})
        stacks = full.get("esp_audio_stack", [])
        if isinstance(stacks, dict):
            stacks = [stacks]
        if "wake_filter" in mic or not any(
            stack.get("processor_id") == config[CONF_ID]
            and stack[CONF_ID] == mic.get("esp_audio_stack_id")
            for stack in stacks
        ):
            raise cv.Invalid("wakenet requires the ordinary microphone on the Audio Stack using this esp_afe")
    return config


def _final_validate_post_agc(config):
    config[CONF_POST_AFE_AGC_SUPPORT] = _post_agc_required(config)
    return config


FINAL_VALIDATE_SCHEMA = cv.All(_final_validate_sr3, _final_validate_wakenet, _final_validate_post_agc)


def _manager_adapter(source):
    """Use only the manager from a local GMF override, without its SR2 manifest."""
    adapter = Path(__file__).parent / "idf_components" / "audio_stack_afe_manager"
    if not source:
        return adapter
    from esphome.helpers import copy_file_if_changed

    local = Path(CORE.relative_build_path("audio_stack_afe_manager"))
    files = ("src/esp_gmf_afe_manager.c", "include/esp_gmf_afe_manager.h", "LICENSE")
    for name in files:
        path = Path(source) / name
        if not path.is_file():
            raise cv.Invalid(f"gmf_source is missing {name}", path=[CONF_GMF_SOURCE])
        copy_file_if_changed(path, local / name)
    copy_file_if_changed(adapter / "CMakeLists.txt", local / "CMakeLists.txt")
    return local


async def to_code(config):
    from esphome.components.esp_audio_stack.esp_sr import add_esp_sr_dependencies, is_legacy_p4

    legacy = is_legacy_p4()
    if config[CONF_MIC_NUM] == 1 and legacy:
        cg.add_define("USE_ESP_AFE_P4_MONO_NS")

    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)

    if wake := config.get(CONF_WAKENET):
        from esphome.components.esp_audio_stack.esp_sr import add_wakenet

        model = wake[CONF_MODEL]
        add_wakenet(model)
        mic = await cg.get_variable(wake[CONF_MICROPHONE])
        cg.add(var.set_wakenet(model, mic))
        await automation.build_automation(
            var.get_wake_word_detected_trigger(),
            [(cg.std_string, "wake_word")],
            wake[CONF_ON_WAKE_WORD_DETECTED],
        )

    if config[CONF_AECNET1]:
        from esphome.components.esp_audio_stack.esp_sr import add_aecnet1

        add_aecnet1()
        cg.add_define("ESP_AFE_AECNET1_TYPE", AFE_TYPES[config[CONF_TYPE]])
    if CONF_MIC_SPACING_MM in config:
        cg.add_define("USE_ESP_AFE_MIC_LAYOUT")
        cg.add(var.set_mic_spacing_mm(config[CONF_MIC_SPACING_MM]))
    cg.add(var.set_afe_type(config[CONF_TYPE]))
    cg.add(var.set_afe_mode(config[CONF_MODE]))
    cg.add(var.set_mic_num(config[CONF_MIC_NUM]))
    cg.add(var.set_aec_enabled(config[CONF_AEC_ENABLED]))
    cg.add(var.set_aec_filter_length(config[CONF_AEC_FILTER_LENGTH]))
    cg.add(var.set_aec_nlp_level(config[CONF_AEC_NLP_LEVEL]))
    cg.add(var.set_se_enabled(config[CONF_SE_ENABLED]))
    cg.add(var.set_ns_enabled(config[CONF_NS_ENABLED]))
    cg.add(var.set_vad_enabled(config[CONF_VAD_ENABLED]))
    cg.add(var.set_vad_mode(config[CONF_VAD_MODE]))
    cg.add(var.set_vad_min_speech_ms(config[CONF_VAD_MIN_SPEECH_MS]))
    cg.add(var.set_vad_min_noise_ms(config[CONF_VAD_MIN_NOISE_MS]))
    cg.add(var.set_vad_delay_ms(config[CONF_VAD_DELAY_MS]))
    cg.add(var.set_vad_mute_playback(config[CONF_VAD_MUTE_PLAYBACK]))
    cg.add(var.set_vad_enable_channel_trigger(config[CONF_VAD_ENABLE_CHANNEL_TRIGGER]))
    cg.add(var.set_continuous_vad(config[CONF_CONTINUOUS_VAD]))
    cg.add(var.set_agc_enabled(config[CONF_AGC_ENABLED]))
    cg.add(var.set_agc_compression_gain(config[CONF_AGC_COMPRESSION_GAIN]))
    cg.add(var.set_agc_target_level(config[CONF_AGC_TARGET_LEVEL]))
    cg.add(var.set_memory_alloc_mode(config[CONF_MEMORY_ALLOC_MODE]))
    cg.add(var.set_afe_linear_gain(config[CONF_AFE_LINEAR_GAIN]))
    cg.add(var.set_task_core(config[CONF_TASK_CORE]))
    cg.add(var.set_task_priority(config[CONF_TASK_PRIORITY]))
    cg.add(var.set_ringbuf_size(config[CONF_RINGBUF_SIZE]))
    cg.add(var.set_feed_task_core(config[CONF_FEED_TASK_CORE]))
    cg.add(var.set_feed_task_priority(config[CONF_FEED_TASK_PRIORITY]))
    # Match the ESP-Skainet AFE example's feed and fetch budgets for WakeNet.
    # Keep higher user settings and the normal GMF defaults for other profiles.
    feed_size = config[CONF_FEED_TASK_STACK_SIZE]
    fetch_size = config[CONF_FETCH_TASK_STACK_SIZE]
    if CONF_WAKENET in config or config[CONF_AECNET1]:
        feed_size = max(feed_size, 8192)
        fetch_size = max(fetch_size, 4096)
    cg.add(var.set_feed_task_stack_size(feed_size))
    cg.add(var.set_fetch_task_core(config[CONF_FETCH_TASK_CORE]))
    cg.add(var.set_fetch_task_priority(config[CONF_FETCH_TASK_PRIORITY]))
    cg.add(var.set_fetch_task_stack_size(fetch_size))
    cg.add(var.set_reconfigure_task_core(config[CONF_RECONFIGURE_TASK_CORE]))
    cg.add(var.set_reconfigure_task_priority(config[CONF_RECONFIGURE_TASK_PRIORITY]))
    cg.add(var.set_reconfigure_task_stack_size(config[CONF_RECONFIGURE_TASK_STACK_SIZE]))
    cg.add(var.set_reconfigure_task_stack_memory(config[CONF_RECONFIGURE_TASK_STACK_MEMORY]))
    if config[CONF_RECONFIGURE_TASK_STACK_MEMORY] == 2:
        psram.request_external_task_stack()
    cg.add(var.set_input_format_override(config[CONF_INPUT_FORMAT]))
    cg.add(var.set_feed_ring_in_psram(config[CONF_FEED_RING_IN_PSRAM]))
    cg.add(var.set_fetch_ring_in_psram(config[CONF_FETCH_RING_IN_PSRAM]))
    cg.add(var.set_output_prebuffer_frames(config[CONF_OUTPUT_PREBUFFER_FRAMES]))

    cg.add_define("USE_AUDIO_PROCESSOR")
    if config[CONF_POST_AFE_AGC_SUPPORT]:
        cg.add_define("USE_ESP_AFE_POST_AGC")

    source = config.get(CONF_GMF_SOURCE)
    if legacy and source:
        add_idf_component(name="espressif/gmf_ai_audio", path=source)
    elif legacy:
        add_idf_component(
            name="espressif/gmf_ai_audio",
            repo="https://github.com/espressif/esp-gmf.git",
            ref="622c7e1e0e0ed1a9742b51d5f00a118baf554700",  # Official GMF v1.2
            path="elements/gmf_ai_audio",
        )
    else:
        add_idf_component(name="espressif/gmf_core", ref="1.2.0")
        add_idf_component(
            name="audio_stack_afe_manager",
            path=str(_manager_adapter(source)),
        )
    add_esp_sr_dependencies()
    if legacy:
        # ESP-SR 3 ships its own Kconfig-driven model dispatchers.
        add_idf_component(
            name="esp_sr_model_selection",
            path=str(Path(__file__).parent / "idf_components" / "esp_sr_model_selection"),
        )


@automation.register_action(
    "esp_afe.set_mode",
    SetModeAction,
    cv.Schema(
        {
            cv.GenerateID(): cv.use_id(EspAfe),
            cv.Required(CONF_MODE): cv.templatable(cv.string),
        }
    ),
    synchronous=True,
)
async def set_mode_action_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    parent = await cg.get_variable(config[CONF_ID])
    cg.add(var.set_parent(parent))
    templ = await cg.templatable(config[CONF_MODE], args, cg.std_string)
    cg.add(var.set_mode(templ))
    return var
