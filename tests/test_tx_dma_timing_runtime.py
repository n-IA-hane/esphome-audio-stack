"""Reproduce playback gaps and final credit loss using the production DMA owner.

The input is continuous, nonzero 48 kHz mono. The host schedules RX completions
every 16 ms and independently advances TX interrupts during one delayed period.
This is a deterministic schedule, not a measurement of device scheduling.
"""

import subprocess

import pytest

from test_tx_dma_completion_runtime import COMPONENT, completion_source
from test_volume_reference_runtime import method


@pytest.fixture(scope="module")
def speaker_source():
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    header = (COMPONENT / "esp_audio_stack.h").read_text()
    speaker = (COMPONENT / "speaker/esp_audio_stack_speaker.cpp").read_text()
    start = pipeline.index("    if (ctx.clock_only_tx) {")
    end = pipeline.index("    if (ctx.need_rx_processing && refill_first", start)
    code = completion_source().split("int main(")[0]
    code = code.replace("struct AudioTaskCtx{", """struct AudioTaskCtx{
    bool speaker_running=true, speaker_paused=false, speaker_underrun=false;
    bool need_tx_audio=true, clock_only_tx=false, use_tdm_bus=true;
    int32_t hot_output_volume_q31=INT32_MAX;
    size_t bus_frame_size=768, speaker_frame_bytes=1536, tdm_tx_frame_bytes=1536;
    size_t speaker_got=0, num_ch=1, i2s_bps=2;
    int16_t samples[768]{};
    int16_t *spk_buffer=samples;
""")
    extra = r"""
  struct Ring {
    size_t bytes=0;
    size_t read(void *dst, size_t limit, unsigned) {
      const auto got = std::min(bytes, limit);
      memset(dst, 0x5a, got);
      bytes -= got;
      return got;
    }
  } ring;
  Ring *speaker_buffer_=&ring;
  size_t get_speaker_buffer_available() const { return ring.bytes; }
  bool saw_pending_on_handoff=false;
  void notify_speaker_writers_() {
    assert(has_pending_speaker_output());
    saw_pending_on_handoff = true;
  }
  bool format_tx_frame_(AudioTaskCtx &, void **, size_t *);
  void process_tx_path_(AudioTaskCtx &);
  void process_tx_clock_only_(AudioTaskCtx &);
  void run_tx_period(AudioTaskCtx &ctx) {
""" + pipeline[start:end] + "  }\n" + method(header, "bool has_pending_speaker_output()")
    code = code.replace("bool write_tx_frame_(", extra + "\n  bool write_tx_frame_(", 1)
    code += """
namespace esp_audio_libs::gain {
  template<class... T> void apply(T...) { assert(false); }
}
struct ESPAudioStackSpeaker {
  ESPAudioStack *parent_;
  bool has_buffered_data() const;
};
"""
    code += method(speaker, "bool ESPAudioStackSpeaker::has_buffered_data() const")
    for signature in ("bool ESPAudioStack::format_tx_frame_(", "void ESPAudioStack::process_tx_clock_only_(",
                      "void ESPAudioStack::process_tx_path_("):
        code += "\n" + method(pipeline, signature)
    return code


@pytest.fixture(scope="module")
def timing_binary(tmp_path_factory, speaker_source):
    directory = tmp_path_factory.mktemp("tx-timing")
    source = directory / "timing.cpp"
    binary = directory / "timing"
    code = speaker_source
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    begin = pipeline.index("    if (ctx.need_rx_processing) {", pipeline.index("// Snapshot atomic state"))
    end = pipeline.index("\n#ifdef USE_AUDIO_PROCESSOR", begin)
    # Use the production order, advancing the DMA clock while the microphone
    # consumer holds the audio task. RX itself completes on schedule.
    task = r"""
  bool need_rx_processing=true, need_rx_drain=false, need_tx_audio=true, clock_only_tx=false;
  bool use_tdm_ref=false, use_stereo_aec_ref=false;
  int deadline=0, period=0, late_us=0;
  unsigned callbacks=0, writes=0;
  void advance(int until);
  void process_rx_path_(ESPAudioStack &) { advance(deadline); }
  void drain_rx_minimal_(ESPAudioStack &) { assert(false); }
  void process_tx_clock_only_(ESPAudioStack &) { assert(false); }
  void process_tx_path_(ESPAudioStack &) {
    AudioTaskCtx tx;
    ring.bytes = tx.speaker_frame_bytes;
    process_tx_path_(tx);
    assert(tx.speaker_got == tx.speaker_frame_bytes);
    ++writes;
  }
  void process_aec_and_callbacks_(ESPAudioStack &) {
    ++callbacks;
    if (!use_tdm_ref && !use_stereo_aec_ref) assert(callbacks == writes + 1);
    advance(deadline + late_us);
  }
  void run() {
    auto &ctx = *this;
    do {
""" + pipeline[begin:end] + r"""
    } while (false);
  }
"""
    code = code.replace("struct ESPAudioStack{", "struct ESPAudioStack{\n" + task)
    source.write_text(code + r"""
Rig *active;
void ESPAudioStack::advance(int until) {
  while (now_us + period <= until) active->irq();
}
void refill_while_blocked(Queue *q) {
  if (q != active->stack.tx_free_queue_ || !q->items.empty()) return;
  before_receive = nullptr;
  active->irq();
  before_receive = refill_while_blocked;
}

int main(int argc, char **argv) {
  assert(argc == 4);
  const std::string scenario(argv[3]);
  const unsigned frames = std::stoul(argv[1]);
  const int late_us = std::stoi(argv[2]);
  const unsigned bytes = 2 * frames;
  const int period = frames * 1000000LL / 48000;
  Rig rig;
  active = &rig;
  auto &stack = rig.stack;
  stack.tx_completion_tracking_active_ = false;
  stack.sample_rate_ = 48000;
  stack.tx_logical_frame_size_ = 768;
  stack.tx_completion_dma_frames_ = frames;
  stack.tx_completion_dma_buffer_bytes_ = rig.driver.buf_size = bytes;
  rig.pcm.assign(Rig::N, std::vector<uint8_t>(bytes));
  assert(stack.prepare_tx_completion_tracking_());
  stack.tx_completion_tracking_active_ = true;
  std::vector<uint8_t> block(768 * 2, 0x5a);

  if (scenario == "finish") {
    // At graceful finish, after the last EOF and before the audio owner
    // resumes, a drained ring and no pending output let the facade stop.
    assert(stack.write_tx_dma_blocks_(rig.ctx, block.data(), bytes, bytes));
    for (unsigned i = 0; i <= Rig::N; ++i) rig.irq();
    assert(rig.actual_frames == frames);
    if (!stack.has_pending_speaker_output()) {
      // service_speaker_reset_ precedes drain_tx_completion_events_.
      stack.reset_tx_playback_();
    }
    rig.drain();
    assert(!stack.has_pending_speaker_output());
    printf("%u %u\n", rig.actual_frames, stack.notified);
    return 0;
  }

  before_receive = refill_while_blocked;
  if (scenario == "reset") {
    completion_rig = &rig;
    completion_observer = reset_playback_observer;
  }
  auto &task = stack;
  task.period = period;
  task.use_tdm_ref = frames == 384 && scenario == "hardware";
  task.use_stereo_aec_ref = frames == 768;
  for (int q = 1; q <= 10; ++q) {
    task.deadline = q * 16000;
    task.late_us = q == 5 ? late_us : 0;
    rig.drain();
    task.run();
    assert(task.callbacks == unsigned(q));
  }
  before_receive = nullptr;
  for (unsigned i = 0; i < Rig::N + stack.tx_staging_capacity_; ++i) rig.irq();
  rig.drain();
  if (scenario == "reset") {
    assert(!completion_observer);
    printf("%d\n", int(stack.has_pending_speaker_output()));
    return 0;
  }
  assert(!stack.has_pending_speaker_output());
  assert(rig.actual_frames == 7680 && stack.notified == 7680);
  assert(rig.physical_timestamps == stack.credited_timestamps);
  int gap_us = 0;
  for (size_t i = 1; i < rig.physical_timestamps.size(); ++i)
    gap_us += rig.physical_timestamps[i] - rig.physical_timestamps[i-1] - period;
  printf("%d\n", scenario == "software" ? int(task.saw_pending_on_handoff) : gap_us);
}
""")
    subprocess.run(["g++", "-std=c++17", str(source), "-o", str(binary)], check=True)
    return binary


@pytest.mark.parametrize("frames,delay", [(384, 7000), (768, 9000), (384, 9000)])
def test_continuous_pcm_has_no_silent_descriptors(timing_binary, frames, delay):
    gap = subprocess.check_output([timing_binary, str(frames), str(delay), "hardware"], text=True)
    assert int(gap) == 0, f"{gap.strip()} us of silence inside continuous PCM"


@pytest.mark.parametrize("frames", [384, 768])
def test_graceful_finish_preserves_final_credit(timing_binary, frames):
    result = subprocess.check_output([timing_binary, str(frames), "0", "finish"], text=True)
    played, notified = map(int, result.split())
    assert notified == played


def test_ring_handoff_stays_pending_and_software_reference_uses_previous_tx(timing_binary):
    result = subprocess.check_output([timing_binary, "384", "0", "software"], text=True)
    assert int(result) == 1


@pytest.mark.parametrize("policy", ["previous_frame", "ring_buffer"])
def test_software_reference_lead_depends_on_pending_clock_silence(tmp_path, speaker_source, policy):
    """Measure TX-side lead only. RX backlog, converter delay and acoustics are excluded."""
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    extra = r"""
  struct ReferenceRing {
    int16_t samples[512]{};
    size_t bytes = 0;
    size_t available() const { return bytes; }
    void write(const void *src, size_t n) {
      assert(!bytes && n == sizeof(samples));
      memcpy(samples, src, n);
      bytes = n;
    }
    void read(void *dest, size_t n, unsigned) {
      assert(bytes == n);
      memcpy(dest, samples, n);
      bytes = 0;
    }
  } reference;
  ReferenceRing *aec_ref_ring_buffer_ = &reference;
  int16_t saved[512]{};
  int16_t *direct_aec_ref_ = saved;
  bool direct_aec_ref_valid_ = false;
  struct Converter {
    bool process(const int16_t *in, int16_t *out, size_t frames) {
      // Only a constant marker or silence crosses this zero-delay adapter.
      assert(frames == 1536);
      for (size_t i = 0; i < frames / 3; ++i) out[i] = in[i * 3];
      return true;
    }
  } play_ref_rate_converter_;
  void fail_audio_session_(const char *) { assert(false); }
  void save_tx_reference_(AudioTaskCtx &, const int16_t *);
  void fill_mono_aec_reference_(AudioTaskCtx &);
"""
    code = speaker_source.replace("struct AudioTaskCtx{", """struct AudioTaskCtx{
    bool processor_enabled = true, mic_running = true;
    size_t input_frame_bytes = 1024;
    int16_t *spk_ref_buffer = nullptr;
""").replace("  void process_tx_path_(", extra + "  void process_tx_path_(")
    for signature in ("void ESPAudioStack::save_tx_reference_(", "void ESPAudioStack::fill_mono_aec_reference_("):
        code += "\n" + method(pipeline, signature)
    source = tmp_path / "reference.cpp"
    source.write_text(code + r"""
int main() {
  for (bool queued_silence : {false, true}) {
    now_us = 0;
    Rig rig;
    auto &stack = rig.stack;
    auto &ctx = rig.ctx;
    constexpr unsigned frames = 1536, bytes = frames * 2;
    constexpr int period_us = 32000;
    int16_t reference[512]{}, speaker[frames]{};
    ctx.use_tdm_bus = false;
    ctx.bus_frame_size = frames;
    ctx.speaker_frame_bytes = bytes;
    ctx.spk_buffer = speaker;
    ctx.spk_ref_buffer = reference;
    stack.tx_completion_tracking_active_ = false;
    stack.sample_rate_ = 48000;
    stack.tx_logical_frame_size_ = stack.tx_completion_dma_frames_ = frames;
    stack.tx_completion_dma_buffer_bytes_ = rig.driver.buf_size = bytes;
    rig.pcm.assign(Rig::N, std::vector<uint8_t>(bytes));
    assert(stack.prepare_tx_completion_tracking_());
    stack.tx_completion_tracking_active_ = true;
    if (queued_silence) stack.process_tx_clock_only_(ctx);
    stack.fill_mono_aec_reference_(ctx);
    assert(reference[0] == 0);
    stack.ring.bytes = bytes;
    stack.process_tx_path_(ctx);
    rig.irq();
    stack.fill_mono_aec_reference_(ctx);
    assert(reference[0] == 0x5a5a && reference[511] == 0x5a5a);
    assert(rig.actual_frames == 0 && stack.notified == 0);
    auto reference_time = now_us;
    for (unsigned i = 0; i <= Rig::N; ++i) rig.irq();
    rig.drain();
    assert(rig.actual_frames == frames && stack.notified == frames);
    assert(rig.first_actual == stack.notified_timestamp);
    // The host descriptor timestamp is its last sample, not the onset.
    printf("%lld\n", static_cast<long long>(rig.first_actual - period_us - reference_time));
  }
}
""")
    binary = tmp_path / "reference"
    flag = "RING_REF" if policy == "ring_buffer" else "PREVIOUS_FRAME_REF"
    subprocess.run(["g++", "-std=c++17", "-DUSE_ESP_AUDIO_STACK_MONO_REF",
                    f"-DUSE_ESP_AUDIO_STACK_{flag}", source, "-o", binary], check=True)
    leads = subprocess.check_output([binary], text=True, timeout=5).splitlines()
    assert list(map(int, leads)) == [32000, 64000]


def test_reset_during_refill_does_not_leave_phantom_output(timing_binary):
    result = subprocess.check_output([timing_binary, "384", "0", "reset"], text=True)
    assert int(result) == 0

@pytest.fixture(scope="module")
def finish_binary(tmp_path_factory, speaker_source):
    code = speaker_source
    directory = tmp_path_factory.mktemp("speaker-finish")
    source = directory / "finish.cpp"
    binary = directory / "finish"
    source.write_text(code + r"""
Rig *active;
bool prior_audio=false, callback_seen=false;
std::vector<int> pending;

void poll_at_refill(Queue *q) {
  auto &stack = active->stack;
  if (q != stack.tx_free_queue_) return;
  assert(stack.get_speaker_buffer_available() == 0);
  pending.push_back(ESPAudioStackSpeaker{&stack}.has_buffered_data());
  if (prior_audio && pending.size() == 1) {
    // The last real descriptor finishes between the two completion drains.
    active->irq();
    assert(stack.tx_completion_pending_real_records_ == 0);
    assert(!callback_seen && stack.has_pending_speaker_output());
  } else if (q->items.empty()) {
    active->irq();
  }
}

int main(int argc, char **argv) {
  assert(argc == 3);
  const unsigned frames = std::stoul(argv[1]);
  const std::string scenario(argv[2]);
  prior_audio = scenario == "callback";
  Rig rig;
  active = &rig;
  auto &stack = rig.stack;
  auto &ctx = rig.ctx;
  stack.tx_completion_tracking_active_ = false;
  stack.sample_rate_ = 48000;
  stack.tx_logical_frame_size_ = 768;
  stack.tx_completion_dma_frames_ = 384;
  stack.tx_completion_dma_buffer_bytes_ = rig.driver.buf_size = 768;
  rig.pcm.assign(Rig::N, std::vector<uint8_t>(768));
  assert(stack.prepare_tx_completion_tracking_());
  stack.tx_completion_tracking_active_ = true;

  // Occupy both staging slots so the audio task has to wait for DMA space.
  std::vector<uint8_t> initial(1536);
  if (prior_audio) std::fill_n(initial.begin(), 768, 0x5a);
  assert(stack.write_tx_dma_blocks_(ctx, initial.data(), initial.size(), prior_audio ? 768 : 0));
  if (prior_audio) {
    rig.irq();
    rig.irq();
    completion_observer = [] {
      assert(active->stack.has_pending_speaker_output());
      callback_seen = true;
    };
  }
  stack.ring.bytes = frames * 2;
  ctx.clock_only_tx = scenario == "clock";
  ctx.need_tx_audio = ctx.speaker_running = !ctx.clock_only_tx;
  before_receive = poll_at_refill;
  stack.run_tx_period(ctx);
  before_receive = nullptr;
  assert(pending.size() == 2 && callback_seen == prior_audio);
  assert(ctx.speaker_got == frames * 2);
  assert(stack.has_pending_speaker_output() == (frames != 0));
  for (unsigned i = 0; i < Rig::N + 2; ++i) rig.irq();
  rig.drain();
  assert(!stack.has_pending_speaker_output());
  assert(rig.actual_frames == frames + (prior_audio ? 384 : 0));
  assert(stack.notified == rig.actual_frames);
  printf("%d %d\n", pending[0], pending[1]);
}
""")
    subprocess.run(["g++", "-std=c++17", str(source), "-o", str(binary)], check=True)
    return binary


@pytest.mark.parametrize(
    "frames,scenario,expected",
    [
        (0, "empty", [0, 0]),
        (0, "clock", [0, 0]),
        (768, "full", [1, 1]),
        (160, "partial", [1, 1]),
        (0, "callback", [1, 0]),
    ],
)
def test_finish_observes_only_undelivered_audio(finish_binary, frames, scenario, expected):
    result = subprocess.check_output([finish_binary, str(frames), scenario], text=True)
    assert list(map(int, result.split())) == expected
