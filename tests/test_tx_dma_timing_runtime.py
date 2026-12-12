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
def timing_binary(tmp_path_factory):
    directory = tmp_path_factory.mktemp("tx-timing")
    source = directory / "timing.cpp"
    binary = directory / "timing"
    pending = method((COMPONENT / "esp_audio_stack.h").read_text(), "bool has_pending_speaker_output()")
    code = completion_source().split("int main(")[0]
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
  bool saw_pending_on_handoff=false;
  std::vector<uint8_t> block=std::vector<uint8_t>(768 * 2, 0x5a);
  void advance(int until);
  void process_rx_path_(ESPAudioStack &) { advance(deadline); }
  void drain_rx_minimal_(ESPAudioStack &) { assert(false); }
  void process_tx_clock_only_(ESPAudioStack &) { assert(false); }
  void process_tx_path_(ESPAudioStack &) {
    if (writes == 0) saw_pending_on_handoff = has_pending_speaker_output();
    ++writes;
    AudioTaskCtx tx;
    assert(write_tx_dma_blocks_(tx, block.data(), block.size(), block.size()));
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
    code = code.replace("struct ESPAudioStack{", "struct ESPAudioStack{\n" + pending + task)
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


def test_reset_during_refill_does_not_leave_phantom_output(timing_binary):
    result = subprocess.check_output([timing_binary, "384", "0", "reset"], text=True)
    assert int(result) == 0
