"""Build flags for the production speaker write gate with host RTOS primitives."""
from pathlib import Path


_HEADERS = Path(__file__).parent / "fixtures/speaker_sync"
SPEAKER_GATE_FLAGS = ["-I" + str(_HEADERS), "-include", str(_HEADERS / "host.h")]


def speaker_api_flags(tmp_path, facade):
    """Use ESPHome's real Speaker, version, audio types and the facade's API guards."""
    import esphome
    from esphome.writer import generate_version_h

    upstream = Path(esphome.__file__).resolve().parent
    core = tmp_path / "esphome/core"
    core.mkdir(parents=True)
    (core / "version.h").write_text(generate_version_h())
    (core / "defines.h").write_text("#pragma once\n")
    (core / "helpers.h").write_text("""#pragma once
#define ESPDEPRECATED(msg, when) __attribute__((deprecated(msg)))
template<typename T> struct CallbackManager {
  unsigned frames = 0, calls = 0;
  template<typename F> void add(F &&) {}
  void call(uint32_t count, int64_t) { frames += count; ++calls; }
};
""")
    guards = tmp_path / "speaker_api.h"
    guards.write_text(facade[facade.index('#include "esphome/core/version.h"'):
                             facade.index("namespace esphome::esp_audio_stack")])
    return [
        *SPEAKER_GATE_FLAGS, "-I", str(tmp_path), "-isystem", str(upstream.parent),
        "-include", str(guards), str(upstream / "components/audio/audio.cpp"),
    ]
