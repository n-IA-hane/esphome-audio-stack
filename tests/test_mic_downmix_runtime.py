"""Exercise production channel conversion and optional mono delivery."""

from pathlib import Path
import subprocess

import pytest

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module", params=[False, True, "wake", "primary"],
                ids=["passthrough", "average", "wake", "primary"])
def converter(tmp_path_factory, request):
    path = tmp_path_factory.mktemp("mic-delivery")
    source = (
        ROOT / "esphome/components/esp_audio_stack/audio_effects_rate_converter.cpp"
    ).read_text()
    header = (ROOT / "esphome/components/esp_audio_stack/esp_audio_stack.h").read_text()
    declarations = header[header.index("class AudioEffectsRateConverterImpl;"):header.index("/// Full-duplex I2S")]
    implementation = source[source.index("namespace {"):source.index("#endif  // esp-audio-libs headers available")]
    pipeline = (ROOT / "esphome/components/esp_audio_stack/audio_pipeline.cpp").read_text()
    tdm = method(pipeline, "bool ESPAudioStack::process_rx_tdm_(")
    cpp = path / "conversion.cpp"
    cpp.write_text(
        (ROOT / "tests/fixtures/rate_conversion.cpp").read_text()
        + "\n#include <memory>\n#define USE_ESP_AUDIO_STACK_MULTI_RX\n"
        + f'\n#include "{ROOT / "esphome/components/esp_audio_stack/audio_buffer_requirements.h"}"\n'
        + declarations
        + implementation
        + r"""
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
using esphome::esp_audio_stack::WakeInputPlanes;
struct AudioTaskCtx {
  struct { uint8_t stride, mic_slots[2], reference_slot; } rx_layout;
  int tdm_second_mic_slot=0;
  bool use_tdm_ref=true,processor_planar_input=false;
  unsigned processor_mic_channels=1,rx_rate_converter_channels=3,i2s_bps;
  size_t input_frame_size;
  int16_t *rx_buffer,*processor_mic_buffer,*mic_buffer,*spk_ref_buffer,*processor_input;
};
struct ESPAudioStack {
  MultiChannelAudioEffectsRateConverter &rx_rate_converter_;
  void fail_audio_session_(const char*) { assert(false); }
  bool process_rx_tdm_(AudioTaskCtx &);
};
"""
        + tdm
        + r"""
#endif
int16_t value(unsigned slot,unsigned frame){return int16_t((slot%2 ? -1 : 1)*(300*(slot+1)+7*frame));}
int main(int argc,char**argv){
  assert(argc>=6&&argc<=8);unsigned bits=std::atoi(argv[1]),ratio=std::atoi(argv[2]),mics=std::atoi(argv[3]),ref=std::atoi(argv[4]);
  bool memory=std::atoi(argv[5]);constexpr size_t count=16;unsigned channels=mics+ref,stride=argc>=7 ? std::atoi(argv[6]) : 4;bool borrow=argc==8&&std::atoi(argv[7]);
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
  assert(average_microphones(INT16_MIN,INT16_MIN)==INT16_MIN);
  assert(average_microphones(INT16_MAX,INT16_MAX)==INT16_MAX);
  assert(average_microphones(INT16_MIN,INT16_MAX)==0);
  assert(average_microphones(-2,-1)==-1);
#endif
  uint8_t offsets[3]={2,0,1};if(stride==2){offsets[0]=1;offsets[1]=0;}if(mics==1&&ref)offsets[1]=1;
  {
    MultiChannelAudioEffectsRateConverter c;
    c.init(ratio,channels,16000*ratio,16000,3,1,false);
    std::vector<int16_t> in16(count*ratio*stride),mono(count+2,12345),interleaved(count*mics,12345),reference(count+2,12345);
    std::vector<int32_t> in32(in16.size());
    if(borrow)
      assert(c.prepare(count*ratio,count,channels,stride,bits==32,mono.data()+1,ref?reference.data()+1:nullptr,mics));
    else
      assert(c.prepare(count*ratio,count,channels,stride,bits==32));
    if(memory){
      size_t expected=(bits==32 ? count*ratio*stride*2 : 0);
      if(ratio>1){
        expected+=count*channels*sizeof(int16_t);
        if(stride!=channels)expected+=count*ratio*channels*sizeof(int16_t);
      }
      assert(live_bytes()==expected&&"only necessary conversion buffers may be allocated");
    }
    for(unsigned i=0;i<count*ratio;++i)for(unsigned ch=0;ch<stride;++ch){in16[i*stride+ch]=value(ch,i);in32[i*stride+ch]=int32_t(value(ch,i))*65536+17;}
    int16_t *stereo=nullptr;
#ifndef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
    if(mics==2)stereo=interleaved.data();
#endif
    unsigned before=allocation_calls;
    for(unsigned cycle=0;cycle<3;++cycle){
      bool ok=bits==32 ? c.process_multi_32(in32.data(),count,stride,offsets,stereo,mono.data()+1,ref ? reference.data()+1:nullptr,mics)
                      : c.process_multi(in16.data(),count,stride,offsets,stereo,mono.data()+1,ref ? reference.data()+1:nullptr,mics);
      assert(ok&&allocation_calls==before);
      for(unsigned i=0;i<count;++i){
        int16_t expected=value(offsets[0],i*ratio);
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
        if(mics==2)expected=(int32_t(expected)+value(offsets[1],i*ratio))/2;
#endif
        assert(mono[i+1]==expected);
        if(ref)assert(reference[i+1]==value(offsets[mics],i*ratio));
        if(stereo)for(unsigned ch=0;ch<mics;++ch)assert(stereo[i*mics+ch]==value(offsets[ch],i*ratio));
      }
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
      if(mics==2 && ref && !borrow){
        using esphome::esp_audio_stack::WakeInputPlanes;
        assert(WakeInputPlanes::from(nullptr,nullptr,count).secondary==nullptr);
        int16_t storage[2*count+2]{},sum[count]{},feedback[count]{};
        auto planes=WakeInputPlanes::from(sum,storage+1,count);
        ESPAudioStack stack{c};
        AudioTaskCtx ctx{};
        ctx.rx_layout={uint8_t(stride),{offsets[0],offsets[1]},offsets[2]};
        ctx.i2s_bps=bits/8;
        ctx.input_frame_size=count;
        ctx.rx_buffer=bits==32 ? reinterpret_cast<int16_t *>(in32.data()) : in16.data();
        ctx.processor_input=ctx.mic_buffer=sum;
        ctx.spk_ref_buffer=feedback;
        ctx.processor_mic_buffer=cycle==0 ? nullptr : storage+1;
        assert(stack.process_rx_tdm_(ctx) && ctx.processor_input==sum);
        for(unsigned i=0;i<count;++i){
          assert(sum[i]==mono[i+1] && feedback[i]==reference[i+1]);
          if(!cycle)continue;
          assert(planes.primary[i]==value(offsets[0],i*ratio));
          assert(planes.secondary[i]==value(offsets[1],i*ratio));
        }
        assert(storage[0]==0 && storage[WakeInputPlanes::EXTRA_PLANES*count+1]==0 && allocation_calls==before);
      }
#endif
      assert(mono.front()==12345&&mono.back()==12345&&reference.front()==12345&&reference.back()==12345);
    }
  }
  assert(allocations.empty());
}
"""
    )
    executable = path / "conversion"
    args = ["g++", "-std=c++17", "-O2"]
    if request.param in (True, "wake"):
        args.append("-DUSE_ESP_AUDIO_STACK_MIC_DOWNMIX")
    if request.param in ("wake", "primary"):
        args.append("-DUSE_ESP_AUDIO_STACK_WAKE_FILTER")
    result = subprocess.run(
        [*args, str(cpp), "-o", str(executable)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return executable


@pytest.mark.parametrize("bits", [16, 32])
@pytest.mark.parametrize("ratio", [1, 2, 3])
@pytest.mark.parametrize("mics,reference", [(1, 0), (1, 1), (2, 0), (2, 1)])
def test_delivery_preserves_samples_reference_and_preallocated_work(
    converter, bits, ratio, mics, reference
):
    result = subprocess.run(
        [str(converter), str(bits), str(ratio), str(mics), str(reference), "0"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("bits", [16, 32])
@pytest.mark.parametrize("ratio", [1, 3])
@pytest.mark.parametrize("stride", [3, 4])
def test_conversion_allocates_only_needed_scratch(converter, bits, ratio, stride):
    result = subprocess.run(
        [str(converter), str(bits), str(ratio), "2", "1", "1", str(stride)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("bits", [16, 32])
@pytest.mark.parametrize("ratio", [1, 3])
def test_codec_free_left_right_slots_reuse_same_converter(converter, bits, ratio):
    result = subprocess.run(
        [str(converter), str(bits), str(ratio), "2", "0", "1", "2"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "layout", [{"tdm_mic_slots": [0, 2]}, {"rx_mic_slots": ["left", "right"]}]
)
def test_downmix_schema_accepts_mono_backend_and_rejects_dual_backend(
    monkeypatch, layout
):
    from test_std_dual_mic import schema
    from esphome.core import ID
    import esphome.final_validate as fv
    from esphome import config_validation as cv

    monkeypatch.setattr(schema, "get_esp32_variant", lambda: "ESP32S3")
    token = fv.full_config.set(
        {
            "esp_afe": [
                {"id": ID("mono"), "mic_num": 1},
                {"id": ID("dual"), "mic_num": 2},
            ]
        }
    )
    try:
        for processor in [None, ID("mono")]:
            config = {"mic_mix": "average", **layout}
            if processor is not None:
                config["processor_id"] = processor
            assert schema._final_validate(config) is config
        with pytest.raises(cv.Invalid, match="delivers mono") as invalid:
            schema._final_validate(
                {"mic_mix": "average", "processor_id": ID("dual"), **layout}
            )
        assert invalid.value.path == ["mic_mix"]
        assert "se_enabled: false" in str(invalid.value)
        with pytest.raises(cv.Invalid, match="two microphone"):
            schema._final_validate({"mic_mix": "average", "tdm_mic_slots": [0]})
        with pytest.raises(cv.Invalid, match="two microphone"):
            schema._final_validate(
                {
                    "mic_mix": "average",
                    "use_stereo_aec_reference": True,
                    "rx_mic_slots": ["left", "right"],
                }
            )
    finally:
        fv.full_config.reset(token)


@pytest.mark.parametrize("bits", [16, 32])
@pytest.mark.parametrize("ratio", [1, 2, 3, 6])
@pytest.mark.parametrize("mics,reference", [(1, 0), (1, 1), (2, 0), (2, 1)])
@pytest.mark.parametrize("stride", [4, 8])
def test_borrowed_outputs_preserve_frames_without_duplicate_allocations(
    converter, bits, ratio, mics, reference, stride
):
    result = subprocess.run(
        [str(converter), str(bits), str(ratio), str(mics), str(reference), "1", str(stride), "1"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
