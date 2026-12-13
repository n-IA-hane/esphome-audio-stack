"""The P4 wake adapter conditions a separate copy at the microphone rate."""

from pathlib import Path
import subprocess


def test_wake_level_preserves_continuity_and_bounds_extreme_input(tmp_path):
    source = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"
    (tmp_path / "test.cpp").write_text(r"""
#include "wake_presence.h"
#include <cassert>
#include <array>
using esphome::esp_audio_stack::WakePresence;
int main() {
  WakePresence filter;
  filter.set_limit(20);
  std::array<int16_t,256> input{}, output{};
  input.fill(150);
  auto original=input;
  filter.convert(input.data(),output.data(),input.size());
  assert(input==original && output[0]>output[1]);
  int16_t steady=output.back();
  assert(steady>2800 && steady<=3000);
  filter.convert(input.data(),output.data(),input.size());
  assert(output.front()==steady);
  for(unsigned i=0;i<256;i++)input[i]=i%2 ? -32768 : 32767;
  filter.convert(input.data(),output.data(),input.size());
  for(unsigned i=0;i<256;i++){
    assert(std::abs(int(output[i]))<=16384);
    assert((output[i]<0)==(input[i]<0));
  }
  filter.reset();
  input.fill(0);
  filter.convert(input.data(),output.data(),input.size());
  for(auto sample:output)assert(sample==0);
}
""")
    subprocess.run(
        ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-DUSE_ESP_AFE_P4_MONO_NS",
         "-DUSE_ESP_AUDIO_STACK_WAKE_CALIBRATION", "-I", str(source), "test.cpp", "-o", "test"],
        cwd=tmp_path, check=True,
    )
    subprocess.run([str(tmp_path / "test")], check=True)
