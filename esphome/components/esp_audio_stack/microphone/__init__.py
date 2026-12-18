# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

"""ESP Audio Stack Microphone Platform - Wraps full-duplex bus as standard ESPHome microphone"""

import math

import esphome.codegen as cg
from esphome.components import audio, microphone, speaker
from esphome.components.esp32 import add_idf_component, get_esp32_variant
from esphome.components.esp32.const import VARIANT_ESP32P4, VARIANT_ESP32S3
import esphome.final_validate as fv
import esphome.config_validation as cv
from esphome.core import CORE
from esphome.const import (
    CONF_BITS_PER_SAMPLE,
    CONF_ID,
    CONF_NUM_CHANNELS,
    CONF_SAMPLE_RATE,
)

from .. import CONF_ESP_AUDIO_STACK_ID, ESPAudioStack, esp_audio_stack_ns
from ..audio_format import final_validate_facade, set_facade_limits

DEPENDENCIES = ["esp_audio_stack"]
CODEOWNERS = ["@n-IA-hane"]

ESPAudioStackMicrophone = esp_audio_stack_ns.class_(
    "ESPAudioStackMicrophone",
    microphone.Microphone,
    cg.Component,
    cg.Parented.template(ESPAudioStack),
)


def _set_stream_limits(config):
    set_facade_limits(config, microphone=True)
    if WAKE_CHANNELS in config:
        audio.set_stream_limits(min_channels=3, max_channels=3)(config)
    return config


def _reject_child_audio_overrides(config):
    """The audio stack microphone format is owned by the shared full-duplex bus.

    `microphone.MICROPHONE_SCHEMA` inherits the generic audio keys, but applying
    them on the child would be misleading: the C++ stream format is derived from
    the parent `esp_audio_stack` bus and `output_sample_rate`.
    """
    invalid = [
        key
        for key in (CONF_SAMPLE_RATE, CONF_BITS_PER_SAMPLE, CONF_NUM_CHANNELS)
        if key in config
    ]
    if invalid:
        fields = ", ".join(invalid)
        raise cv.Invalid(
            f"{fields} must be configured on esp_audio_stack, not on "
            "microphone.platform: esp_audio_stack. The audio stack microphone "
            "publishes the parent output stream."
        )
    return config


WAKE_FILTER = "wake_filter"
WAKE_CHANNELS = "wake_channels"
PLAYBACK_MODEL = "playback_model"
_MODEL_DATA = "esp_audio_stack.wake_mask"
WakeFilter = esp_audio_stack_ns.class_("WakeFilter")
WakeChannels = esp_audio_stack_ns.class_("WakeChannels")


def enable_wake_pair(config):
    """Request both processed signals before validating a microphone source."""
    if WAKE_FILTER not in config:
        raise cv.Invalid("Paired wake audio requires a wake_filter microphone")
    audio.set_stream_limits(min_channels=2, max_channels=2)(config)


def _validate_wake_channels(config, full):
    source = fv.get_declaring_config(config[WAKE_CHANNELS]["source"])
    stack = fv.get_declaring_config(config[CONF_ESP_AUDIO_STACK_ID])
    if (
        WAKE_FILTER in source
        or WAKE_CHANNELS in source
        or source.get(CONF_ESP_AUDIO_STACK_ID) != config[CONF_ESP_AUDIO_STACK_ID]
    ):
        raise cv.Invalid("source must be an ordinary microphone on the same Audio Stack")
    if sum(WAKE_CHANNELS in mic for mic in full["microphone"]) != 1:
        raise cv.Invalid("Only one wake_channels microphone is supported")
    processor = stack.get("processor_id")
    afe = fv.get_declaring_config(processor) if processor is not None else {}
    if (
        "esp_afe" not in full
        or afe.get("mic_num") != 2
        or not afe.get("se_enabled")
        or stack.get("mic_mix") != "passthrough"
        or config[audio.CONF_MAX_SAMPLE_RATE] != 16000
    ):
        raise cv.Invalid("wake_channels requires a 16 kHz dual esp_afe with SE and mic_mix: passthrough")


def _check_weights(values):
    if (
        not all(math.isfinite(x) for x in values)
        or not 0.001 < math.hypot(*values) <= 8
    ):
        raise cv.Invalid("Expected finite, non-degenerate wake filter coefficients")
    return values


def _validate_residual(data):
    if not all(math.isfinite(x) for x in data) or max(data) <= 0:
        raise cv.Invalid("Invalid residual spectrum")
    return data


_PROFILE_SCHEMA = cv.Schema(
    {
        cv.Required("slots"): cv.All(
            cv.ensure_list(cv.int_range(min=0, max=15)), cv.Length(min=3, max=3)
        ),
        cv.Required("mic_gain_db"): cv.one_of(
            *range(0, 31, 3), 34.5, 36, 37.5, float=True
        ),
        cv.Required("reference_gain_db"): cv.one_of(
            *range(0, 31, 3), 34.5, 36, 37.5, float=True
        ),
        cv.Optional("mic_balance"): cv.float_range(min=0.1, max=10),
        cv.Optional("residual"): cv.All(
            cv.ensure_list(cv.float_range(min=0, max=100)),
            cv.Length(min=129, max=129),
            _validate_residual,
        ),
        cv.Required("weights"): cv.All(
            cv.ensure_list(cv.float_),
            cv.Length(min=208, max=208),
            _check_weights,
        ),
    }
)

_WAKE_FILTER_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(WakeFilter),
        cv.GenerateID("residual_id"): cv.declare_id(cg.float_),
        cv.GenerateID("weights_id"): cv.declare_id(cg.float_),
        cv.Optional("max_gain", default=1): cv.int_range(min=1, max=32),
        cv.Required("source"): cv.use_id(ESPAudioStackMicrophone),
        cv.Required("calibration"): cv.Any(cv.one_of("automatic"), _PROFILE_SCHEMA),
        cv.Optional(PLAYBACK_MODEL): cv.file_,
        cv.Optional("initial_profile"): _PROFILE_SCHEMA,
        cv.Optional("speaker"): cv.use_id(speaker.Speaker),
        cv.Optional("can_calibrate"): cv.returning_lambda,
    }
)


def _validate_wake_filter(config, full):
    profile = config[WAKE_FILTER]
    auto = profile["calibration"] == "automatic"
    if PLAYBACK_MODEL in profile:
        if not auto or get_esp32_variant() != VARIANT_ESP32S3 or config[audio.CONF_MAX_SAMPLE_RATE] != 16000:
            raise cv.Invalid("playback_model requires ESP32-S3, automatic calibration and 16 kHz microphone output")
        from .playback_model import load_playback_model

        # Keep the validated snapshot out of the config dump and use the exact
        # same bytes for generation even if the local file changes afterwards.
        CORE.data[_MODEL_DATA] = load_playback_model(profile[PLAYBACK_MODEL])
    cal = profile.get("initial_profile") if auto else profile["calibration"]
    if auto:
        if "speaker" not in profile or "can_calibrate" not in profile:
            raise cv.Invalid(
                "automatic calibration requires a dedicated mixer speaker and can_calibrate"
            )
        if cal and not {"residual", "mic_balance"} <= cal.keys():
            raise cv.Invalid(
                "initial_profile requires a residual spectrum and mic_balance"
            )
    elif any(key in profile for key in ("speaker", "initial_profile", "can_calibrate")):
        raise cv.Invalid("Calibration controls require calibration: automatic")
    if (
        cal
        and (profile["max_gain"] != 1 or "mic_balance" in cal)
        and "residual" not in cal
    ):
        raise cv.Invalid(
            "mic_balance or max_gain requires a calibrated residual spectrum"
        )
    if get_esp32_variant() not in (VARIANT_ESP32S3, VARIANT_ESP32P4):
        raise cv.Invalid("wake_filter requires ESP32-S3 or ESP32-P4")

    def entries(key):
        value = full.get(key, [])
        return [value] if isinstance(value, dict) else value

    mics = entries("microphone")
    if sum(WAKE_FILTER in m for m in mics) != 1:
        raise cv.Invalid("Only one calibrated wake microphone is supported")
    stack_id = config[CONF_ESP_AUDIO_STACK_ID]
    source = next((m for m in mics if m.get(CONF_ID) == profile["source"]), {})
    if WAKE_FILTER in source or WAKE_CHANNELS in source or source.get(CONF_ESP_AUDIO_STACK_ID) != stack_id:
        raise cv.Invalid(
            "source must be an ordinary microphone on the same Audio Stack"
        )
    stack = next((s for s in entries("esp_audio_stack") if s[CONF_ID] == stack_id), {})
    if "esp_audio_capture" in full or stack.get("enable_test_input"):
        raise cv.Invalid(
            "wake_filter needs planar audio. Disable capture and test input after calibration"
        )
    if auto:
        mixers = [s for s in entries("speaker") if s.get("platform") == "mixer"]
        port = next(
            (
                port
                for mix in mixers
                for port in mix.get("source_speakers", [])
                if port.get(CONF_ID) == profile["speaker"]
            ),
            {},
        )
        if (
            port.get(CONF_SAMPLE_RATE),
            port.get(CONF_BITS_PER_SAMPLE),
            port.get(CONF_NUM_CHANNELS),
        ) != (48000, 16, 1):
            raise cv.Invalid(
                "automatic calibration needs a dedicated 48 kHz mono 16-bit mixer input"
            )
    afe = next(
        (a for a in entries("esp_afe") if a[CONF_ID] == stack.get("processor_id")), {}
    )
    dual_afe = afe.get("mic_num") == 2 and stack.get("mic_mix") == "passthrough"
    # WakeInputPlanes retains both physical inputs before mixing for the processor.
    averaged_afe = afe.get("mic_num") == 1 and stack.get("mic_mix") == "average"
    mono_aec = any(
        a[CONF_ID] == stack.get("processor_id") for a in entries("esp_aec")
    )
    slots = [*stack.get("tdm_mic_slots", []), stack.get("tdm_ref_slot")]
    if (
        not (dual_afe or averaged_afe or mono_aec)
        or len(slots) != 3
        or not stack.get("use_tdm_reference")
        or stack.get("output_sample_rate") != 16000
        or stack.get("sample_rate") != 48000
        or (cal is not None and slots != cal["slots"])
    ):
        raise cv.Invalid(
            "wake_filter requires a matching 48/16 kHz dual TDM slot order and reference with dual or averaged AFE or standalone AEC"
        )
    controls = {
        key
        for n in entries("number")
        if n.get(CONF_ESP_AUDIO_STACK_ID) == stack_id
        for key in n
    }
    if not {"input_pga", "reference_pga"} <= controls:
        raise cv.Invalid("wake_filter requires input_pga and reference_pga controls")


CONFIG_SCHEMA = cv.All(
    microphone.MICROPHONE_SCHEMA.extend(
        {
            cv.GenerateID(): cv.declare_id(ESPAudioStackMicrophone),
            cv.Exclusive(WAKE_FILTER, "wake_audio"): _WAKE_FILTER_SCHEMA,
            cv.Exclusive(WAKE_CHANNELS, "wake_audio"): cv.Schema(
                {
                    cv.GenerateID(): cv.declare_id(WakeChannels),
                    cv.Required("source"): cv.use_id(ESPAudioStackMicrophone),
                }
            ),
            cv.GenerateID(CONF_ESP_AUDIO_STACK_ID): cv.use_id(ESPAudioStack),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _reject_child_audio_overrides,
    _set_stream_limits,
)


def _final_validate(config):
    if WAKE_FILTER in config:
        _validate_wake_filter(config, fv.full_config.get())
    if WAKE_CHANNELS in config:
        _validate_wake_channels(config, fv.full_config.get())
    # A consumer may already have requested the pair in its own final validator.
    paired = config[audio.CONF_MAX_CHANNELS] == 2
    final_validate_facade(config, microphone=True)
    if paired:
        enable_wake_pair(config)
    if WAKE_CHANNELS in config:
        audio.set_stream_limits(min_channels=3, max_channels=3)(config)
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await microphone.register_microphone(var, config)

    parent = await cg.get_variable(config[CONF_ESP_AUDIO_STACK_ID])
    cg.add(var.set_parent(parent))

    if WAKE_CHANNELS in config:
        profile = config[WAKE_CHANNELS]
        cg.add_define("USE_ESP_AUDIO_STACK_WAKE_CHANNELS")
        src = await cg.get_variable(profile["source"])
        stack = fv.get_declaring_config(config[CONF_ESP_AUDIO_STACK_ID], CORE.config)
        afe = await cg.get_variable(stack["processor_id"])
        channels = cg.new_Pvariable(profile[CONF_ID])
        cg.add(afe.set_wake_channels(channels))
        cg.add(var.set_wake_channels(channels, src))
        cg.add(parent.set_wake_channels(var))

    if WAKE_FILTER in config:
        profile = config[WAKE_FILTER]
        auto = profile["calibration"] == "automatic"
        cal = profile.get("initial_profile") if auto else profile["calibration"]
        cg.add_define("USE_ESP_AUDIO_STACK_WAKE_FILTER")
        if config[audio.CONF_MAX_CHANNELS] == 2:
            cg.add_define("USE_ESP_AUDIO_STACK_WAKE_PAIR")
            cg.add(var.set_multichannel(True))
        add_idf_component(name="espressif/esp-dsp", ref="1.8.2")
        src = await cg.get_variable(profile["source"])
        filt = cg.new_Pvariable(profile[CONF_ID])
        if cal:
            weights = cg.progmem_array(profile["weights_id"], cal["weights"], align=16)
            cg.add(
                filt.configure(
                    var, src, weights, cal["mic_gain_db"], cal["reference_gain_db"]
                )
            )
        else:
            cg.add(filt.configure_uncalibrated(var, src))
        if auto or "residual" in cal:
            cg.add_define("USE_ESP_AUDIO_STACK_WAKE_SPECTRUM")
            spectrum = (
                cg.progmem_array(profile["residual_id"], cal["residual"], align=16)
                if cal
                else cg.nullptr
            )
            cg.add(filt.set_residual_profile(spectrum))
            if PLAYBACK_MODEL in profile:
                from .playback_model import ARRAY_LENGTHS

                cg.add_define("USE_ESP_AUDIO_STACK_WAKE_MASK")
                if "micro_wake_word" not in CORE.config:
                    add_idf_component(name="espressif/esp-nn", ref="1.5.0")
                model = CORE.data[_MODEL_DATA]
                arrays = []
                for name in ARRAY_LENGTHS:
                    ctype = cg.int8 if name in ("w1", "w2") else cg.float_
                    array_id = cg.unique_global_id(f"wake_mask_{name}", ctype)
                    arrays.append(cg.progmem_array(array_id, model[name], align=16))
                # Older v1 files omit the ramp and keep the original setter call.
                cg.add(
                    filt.set_playback_model(
                        model["checksum"], model["floor"], *arrays, *model.get("reference_rms", ())
                    )
                )
            cg.add(filt.set_output_limit(profile["max_gain"]))
        if auto or "mic_balance" in cal:
            cg.add_define("USE_ESP_AUDIO_STACK_WAKE_TRACKING")
            if cal:
                cg.add(filt.set_balance(cal["mic_balance"]))
        if auto:
            cg.add_define("USE_ESP_AUDIO_STACK_WAKE_CALIBRATION")
            stacks = CORE.config["esp_audio_stack"]
            if not isinstance(stacks, list):
                stacks = [stacks]
            stack = next(
                s for s in stacks if s[CONF_ID] == config[CONF_ESP_AUDIO_STACK_ID]
            )
            a, b = stack["tdm_mic_slots"]
            output = await cg.get_variable(profile["speaker"])
            guard = await cg.process_lambda(
                profile["can_calibrate"], [], return_type=cg.bool_
            )
            cg.add(
                filt.configure_calibration(
                    parent, output, guard, a, b, stack["tdm_ref_slot"]
                )
            )
        cg.add(parent.set_wake_filter(filt))
