"""Exercise the actual calibration producer against a backpressured mixer port."""

from array import array
from pathlib import Path
import subprocess

DSP = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"


def test_excitation(tmp_path):
    core = tmp_path / "esphome/core"
    core.mkdir(parents=True)
    (core / "defines.h").write_text("#define USE_ESP_AUDIO_STACK_WAKE_CALIBRATION\n")
    (core / "hal.h").write_text("""
#include <cstdint>
static uint32_t now = UINT32_MAX - 1000;
inline uint32_t millis() { return now; }
""")
    port = tmp_path / "esphome/components/speaker"
    port.mkdir(parents=True)
    (port / "speaker.h").write_text("""
#include <cassert>
#include <cstdint>
#include <functional>
#include <vector>
namespace esphome::audio {
struct AudioStreamInfo {
  AudioStreamInfo(int bits, int channels, int rate) {
    assert(bits == 16 && channels == 1 && rate == 48000);
  }
};
}
namespace esphome::speaker {
struct Speaker {
  std::function<void(uint32_t, int64_t)> played;
  std::vector<uint8_t> data;
  bool running=false, stopped=true, muted=false, paused=false, invalid=false;
  unsigned starts=0, finishes=0, stops=0, calls=0;
  size_t capacity=0;
  float volume=.4f;
  void add_audio_output_callback(decltype(played) f) { assert(!played); played=f; }
  void set_audio_stream_info(const audio::AudioStreamInfo &) { assert(stopped); }
  bool is_stopped() const { return stopped; }
  bool is_running() const { return running; }
  bool has_buffered_data() const { return false; }
  bool get_mute_state() { return muted; }
  bool get_pause_state() const { return paused; }
  float get_volume() { return volume; }
  void start() { ++starts; stopped=false; data.clear(); }
  void stop() { ++stops; stopped=true; running=false; }
  void finish() { ++finishes; running=false; }
  size_t play(const uint8_t *src, size_t n, unsigned ticks) {
    assert(ticks==0 && running && ++calls<=8 && n<=960);
    if (invalid) return 1;
    n=std::min(n,capacity);
    data.insert(data.end(),src,src+n);
    capacity-=n;
    return n;
  }
};
}
""")
    source = tmp_path / "main.cpp"
    source.write_text("""
#include "wake_excitation.h"
#include <cstdio>
using namespace esphome;
using Source = esp_audio_stack::WakeExcitation;
using Result = Source::Result;
int main() {
  speaker::Speaker s;
  Source x;
  int16_t scratch[480];
  assert(!x.begin(false,scratch));
  x.setup(&s);
  x.setup(&s);
  assert(!x.begin(false,nullptr));
  s.stopped=false;
  assert(!x.begin(false,scratch));
  x.cancel();
  assert(!s.stops);
  s.stopped=true;
  s.muted=true;
  assert(!x.begin(false,scratch));
  s.muted=false;
  s.volume=0;
  assert(!x.begin(false,scratch));
  s.volume=.4f;
  for (int pass=0; pass<3; ++pass) {
    assert(x.begin(pass==1,scratch) && !x.begin(false,scratch) && !x.ready_to_record());
    assert(x.pump(false)==Result::RUNNING);
    s.running=true;
    unsigned played=0;
    for (unsigned step=0; s.running; ++step) {
      // Include a zero write, partial writes and slower display loops.
      s.capacity=pass==0 ? (step==0 ? 0 : 4214) : 9600;
      s.calls=0;
      assert(x.pump(false)==Result::RUNNING);
      assert(s.data.size()/2-played<=180*48);
      unsigned dt = step%5==4 ? 55 : 16;
      now+=dt;
      unsigned count=std::min<unsigned>(dt*48, s.data.size()/2-played);
      s.played(count,0);
      played+=count;
      assert(x.ready_to_record()==(played>=650*48));
    }
    assert(s.finishes==unsigned(pass+1) && s.data.size()==5400*48*2);
    assert(x.pump(false)==Result::RUNNING);
    s.played(s.data.size()/2-played,0);
    s.stopped=true;
    assert(x.pump(false)==Result::DONE && !x.ready_to_record());
    std::fwrite(s.data.data(),1,s.data.size(),stdout);
  }
  assert(!s.stops);
  assert(x.begin(false,scratch));
  assert(x.pump(true)==Result::FAILED && s.stops==1);
  assert(x.begin(false,scratch));
  now+=7501;
  assert(x.pump(false)==Result::FAILED && s.stops==2);
  assert(x.begin(false,scratch));
  s.running=true;
  s.calls=0;
  s.invalid=true;
  assert(x.pump(false)==Result::FAILED && s.stops==3);
  assert(x.begin(false,scratch));
  s.paused=true;
  assert(x.pump(false)==Result::FAILED && s.stops==4);
  s.paused=false;
  assert(x.begin(false,scratch));
  x.cancel();
  x.cancel();
  assert(s.stops==5);
  assert(x.begin(false,scratch));
  s.running=true;
  s.invalid=false;
  s.calls=0;
  s.capacity=400;
  assert(x.pump(false)==Result::RUNNING);
  s.running=false;
  s.stopped=true;
  assert(x.pump(false)==Result::FAILED && s.stops==6);
  assert(x.begin(false,scratch));
  s.running=true;
  unsigned sent=0;
  while (s.running) {
    s.calls=0;
    s.capacity=9600;
    assert(x.pump(false)==Result::RUNNING);
    unsigned n=s.data.size()/2;
    if (s.running) s.played(n-sent,0);
    sent=n;
  }
  // An early stop which loses the final DAC notification cannot pass.
  s.stopped=true;
  assert(x.pump(false)==Result::FAILED);
}
""")
    binary = tmp_path / "excitation"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{tmp_path}",
            f"-I{DSP}",
            source,
            "-o",
            binary,
        ],
        check=True,
    )
    pcm = array("h", subprocess.check_output([binary]))
    size = 5400 * 48
    assert len(pcm) == 3 * size
    first, second = pcm[:size], pcm[size : 2 * size]
    assert pcm[2 * size :] == first

    def rms(samples):
        return (sum(x * x for x in samples) / len(samples)) ** 0.5

    for noise in (first, second):
        assert not any(noise[: 250 * 48]) and noise[-1] == 0
        assert max(map(abs, noise)) <= 19456
        steady = noise[650 * 48 : -100 * 48]
        # About -16 dBFS RMS. Speech-like modulation must leave both
        # quieter and louder syllables without silent gaps or excess DC.
        level = rms(steady)
        assert 4800 < level < 5400
        assert abs(sum(steady) / len(steady)) < 15
        levels = [rms(steady[i : i + 2400]) for i in range(0, len(steady), 2400)]
        assert 1500 < min(levels) < level / 2 and max(levels) > 1.3 * level
        # A 1 ms moving average retains most of the low voice band,
        # but must not remove all variation from the higher bands.
        low = [sum(steady[i : i + 48]) / 48 for i in range(0, len(steady), 48)]
        assert 0.70 < rms(low) / level < 0.8
    assert abs(sum(a * b for a, b in zip(first, second))) < 0.02 * sum(
        a * a for a in first
    )
