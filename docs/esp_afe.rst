ESP AFE
=======

.. seo::
    :description: Espressif AFE processor for ESP Audio Stack.
    :image: microphone.svg

The ``esp_afe`` component wraps the Espressif Audio Front End pipeline behind
the audio-processor interface used by
:doc:`esp_audio_stack </components/esp_audio_stack>`.

It provides AEC, noise suppression, VAD, AGC and optional dual-mic Speech
Enhancement/BSS. Use it when a product needs more than standalone echo
cancellation.

Single-mic and dual-mic profiles use the GMF AFE manager directly. Its feed and
fetch workers exchange audio with ESP-SR, which may create its own algorithm
worker. The parent audio task retains its hardware cadence. Input staging and
the existing output byte stream adapt changes in ESP-SR block sizes without
resizing the live I2S/DMA frame.

GMF staging reserves one input-ring item across transport frames and commits
it only when the native AFE block is complete. No separate feed scratch buffer
is allocated. Normal Audio Stack input can keep microphone channels separate
until this assembly; diagnostic capture and writable test input retain their
interleaved contract.

Development sources require ESPHome **2026.12.0 or newer**, ESP-IDF and PSRAM.
The parent Audio Stack owns the bus and sample-rate conversion.

.. code-block:: yaml

    esp_afe:
      id: afe_processor
      type: sr
      mode: low_cost
      aec_enabled: true
      ns_enabled: true
      vad_enabled: true

    esp_audio_stack:
      id: audio_stack
      processor_id: afe_processor
      sample_rate: 48000
      output_sample_rate: 16000
      # bus, codec and reference options...

Configuration variables:
------------------------

- **id** (*Optional*, :ref:`config-id`): Manually specify the processor ID.
- **type** (*Optional*, string) selects ``sr`` (default), ``vc``, ``fd`` or
  ``far_field``. The latter requires two microphones and ESP-SR 3 on S3 or production P4.
- **aecnet1** (*Optional*, boolean) enables neural echo cancellation on
  ESP-SR 3. Defaults to ``false``. When enabled, omit the WebRTC NS switch
  and leave ``ns_enabled`` off. Choose ``fd`` or ``far_field``. With no explicit
  type the model selects ``fd`` for one microphone and ``far_field`` for two.
- **mic_spacing_mm** (*Optional*, float) gives the measured distance
  between two microphones in millimetres. Requires ESP-SR 3.
- **mode** (*Optional*, string): ``low_cost`` or ``high_perf``. Defaults to
  ``low_cost``.
- **input_format** (*Optional*, string): ESP-SR input layout. Leave ``auto`` for
  normal configs; explicit values include ``mr``, ``mnr``, ``mmr`` and
  ``mmnr``.
- **aec_enabled**, **ns_enabled**, **vad_enabled**, **agc_enabled**
  (*Optional*, boolean): Enable or disable individual AFE stages.
- **aec_filter_length** (*Optional*, int): ESP-SR filter-length parameter,
  ``1`` to ``8``. Defaults to ``4``; effective time coverage is engine
  dependent.
- **aec_nlp_level** (*Optional*, string): ``normal``, ``aggressive`` or
  ``very_aggressive``. Defaults to ``aggressive``.
- **mic_num** (*Optional*, int): Number of microphone channels, ``1`` or ``2``.
- **se_enabled** (*Optional*, boolean): Enable dual-mic Speech Enhancement/BSS.
- **vad_mode**, **vad_min_speech_ms**, **vad_min_noise_ms**, **vad_delay_ms**
  (*Optional*): VAD aggressiveness and transition timing.
- **vad_mute_playback**, **vad_enable_channel_trigger**, **continuous_vad**
  (*Optional*, boolean): Optional VAD playback/channel/standby behavior.
- **agc_compression_gain**, **agc_target_level** (*Optional*, int): AGC level
  controls. NS/AGC changes rebuild the AFE. The supported dual-mic path applies
  the public WebRTC AGC to complete processed mono frames after the AFE. This adds a
  fixed 10 ms causal delay.
- **memory_alloc_mode** (*Optional*, string): ``more_internal``,
  ``internal_psram_balance`` or ``more_psram``. Defaults to ``more_psram``.
- **afe_linear_gain** (*Optional*, float): Output multiplier, ``0.1`` to
  ``10.0``. Defaults to ``1.0``.
- **ringbuf_size** (*Optional*, int): Requested ESP-SR ring size, ``2`` to
  ``32``. The single-mic configuration normalizes values below ``16`` to ``16``.
- **task_core** / **task_priority** (*Optional*, int): ESP-SR SE/BSS worker
  placement.
- **feed_task_core**, **feed_task_priority**, **feed_task_stack_size** and the
  matching ``fetch_task_*`` options (*Optional*, int): GMF manager feed/fetch
  task settings.
- **reconfigure_task_core**, **reconfigure_task_priority** and
  **reconfigure_task_stack_size** (*Optional*, int): Configuration worker
  settings, default ``0``, ``4`` and ``12288`` bytes. Core ``-1`` allows either core.
- **reconfigure_task_stack_memory** (*Optional*, string): ``auto`` (default),
  ``internal``, or ``psram``. Auto uses external memory when the SDK permits it,
  with an internal fallback. An explicit PSRAM request requires configured
  PSRAM and fails if that memory cannot be allocated.
- **feed_ring_in_psram**, **fetch_ring_in_psram** (*Optional*, boolean):
  Place the input or output ring in PSRAM. Both default to internal RAM.
- **feed_buf_in_psram** (*Optional*, boolean): Accepted for compatibility
  and ignored. The input ring holds partial and complete feed blocks.
- **output_prebuffer_frames** (*Optional*, int): Keep ``0`` to preserve the
  zero-reserve bridge. Values ``1`` or ``2`` add fixed processed-audio latency
  on the asynchronous dual-mic GMF path so bounded scheduler jitter does not
  become a silent output frame.

Dual-mic Speech Enhancement requires ``mic_num: 2``, ``se_enabled: true``
and two real microphone inputs: ``tdm_mic_slots`` for TDM, or
``rx_mic_slots: [left, right]`` with ``rx_slot_mode: stereo`` for standard I2S.
The parent supplies either a software playback reference or the configured
hardware reference. Standard-I2S pairs use left/right slots directly.

Maintained Intercom FULL presets choose SR HIGH initially and offer SR LOW/HIGH.
Their VoIP-only presets retain FD choices. These package defaults are separate
from the standalone component defaults above.

``esp_afe.set_mode`` Action
---------------------------

Queues an AFE type/mode rebuild. Stop and wait for ``esp_audio_stack`` first;
then wait for ``is_reconfigure_idle()`` and check
``get_last_reconfigure_ok()`` before restarting audio. Rebuild duration is
target dependent and can extend to hundreds of milliseconds on a dual-mic GMF
graph.

.. code-block:: yaml

    on_...:
      - esp_afe.set_mode:
          id: afe_processor
          mode: fd_high_perf

See Also
--------

- :doc:`/components/esp_audio_stack`
- :doc:`/components/esp_aec`
- :apiref:`esp_afe/esp_afe.h`
- :ghedit:`Edit`

Optional dual-mic AGC compilation: `post_afe_agc_support` accepts `auto`
(default), `true`, or `false`. Auto includes support when dual-mic AGC starts
enabled or has an AGC switch. Use true for later activation from a lambda.
False rejects enabled AGC and its switch. The optional adapter uses 640 bytes
of PCM state plus the AGC handle, with a fixed 10 ms delay.
