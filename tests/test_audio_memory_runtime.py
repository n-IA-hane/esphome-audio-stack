"""Memory optimizations preserve public bounds and cold-owner allocation contracts."""
from pathlib import Path
import subprocess

import pytest

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "esphome/components/esp_audio_stack"


def compile_run(tmp_path, source, *flags):
    cpp = tmp_path / "memory.cpp"
    cpp.write_text(source)
    exe = tmp_path / "memory"
    result = subprocess.run(["g++", "-std=c++20", "-O1", "-fsanitize=address,undefined",
                             *flags, str(cpp), "-o", str(exe)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    result = subprocess.run([str(exe)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_callback_reserve_uses_lifetime_bound_and_keeps_unknown_processor_fallback(tmp_path):
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    code = r"""
#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdint>
#define USE_AUDIO_PROCESSOR
constexpr size_t DEFAULT_AUDIO_FRAME_SAMPLES=256;
struct Spec {size_t input_samples=0,output_samples=0;};
namespace esp_audio_stack {using FrameSpec=Spec;}
struct Processor {size_t maximum=0,output=0;size_t maximum_output_samples()const{return maximum;}Spec frame_spec()const{return {output,output};}};
struct ESPAudioStack {Processor *processor_=nullptr;size_t get_mic_callback_buffer_size()const;};
""" + method(pipeline, "size_t ESPAudioStack::get_mic_callback_buffer_size() const") + r"""
int main(){
 ESPAudioStack s;assert(s.get_mic_callback_buffer_size()==512);
 Processor p;s.processor_=&p;
 assert(s.get_mic_callback_buffer_size()==2048); // late/custom processor
 p.maximum=256;assert(s.get_mic_callback_buffer_size()==512); // known before setup
 p.output=256;assert(s.get_mic_callback_buffer_size()==512);
 p.maximum=0;p.output=2048;assert(s.get_mic_callback_buffer_size()==4096);
 p.maximum=1024;p.output=512;assert(s.get_mic_callback_buffer_size()==2048);
}
"""
    compile_run(tmp_path, code)


@pytest.mark.parametrize("downmix", [False, True])
def test_working_buffers_follow_direction_and_mono_delivery_without_hot_growth(tmp_path, downmix):
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    helpers = pipeline[pipeline.index("static constexpr size_t AUDIO_BUFFER_ALIGN"):
                       pipeline.index("size_t ESPAudioStack::get_mic_callback_buffer_size")]
    code = f'#include "{COMPONENT / "audio_buffer_requirements.h"}"\nusing esphome::esp_audio_stack::AudioBufferRequirements;\n' + r"""
#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <map>
#include <cstring>
#define USE_AUDIO_PROCESSOR
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
constexpr unsigned MALLOC_CAP_SPIRAM=1,MALLOC_CAP_INTERNAL=2,MALLOC_CAP_8BIT=4;
std::map<void*,size_t> allocations;unsigned allocation_calls=0;
void *heap_caps_malloc(size_t n,unsigned){++allocation_calls;auto *p=malloc(n);if(p)allocations[p]=n;return p;}
void *heap_caps_aligned_alloc(size_t a,size_t n,unsigned){++allocation_calls;void *p=nullptr;if(posix_memalign(&p,a,n))return nullptr;allocations[p]=n;return p;}
void heap_caps_free(void*p){if(p){assert(allocations.erase(p));free(p);}}
size_t live_bytes(){size_t n=0;for(auto [p,s]:allocations)n+=s;return n;}
struct AudioTaskCtx {
 bool processor_spec_loaded=true,processor_planar_input=false,mic_separate=true,use_tdm_bus=true,use_stereo_aec_ref=false,use_tdm_ref=true,rx_slot_mode_stereo=false;
 unsigned speaker_channels=1,num_ch=1,ratio=1,i2s_bps=2;
 size_t rx_frame_bytes=1536,input_frame_bytes=512,speaker_frame_bytes=512,bus_frame_bytes=512,output_frame_bytes=512,bus_frame_size=256;
};
struct ESPAudioStack {
 bool buffers_in_psram_=true,audio_buffers_allocated_=false,rx=true;
 int tdm_second_mic_slot_=2;void *processor_=this;
 bool has_rx_input_()const{return rx;}
 int16_t *prealloc_rx_buffer_=nullptr,*prealloc_mic_buffer_=nullptr,*prealloc_processor_mic_buffer_=nullptr,
 *prealloc_spk_buffer_=nullptr,*prealloc_spk_ref_buffer_=nullptr,*prealloc_tx_ref_mono_buffer_=nullptr,*prealloc_aec_output_=nullptr;
 size_t prealloc_rx_buffer_bytes_=0,prealloc_mic_buffer_bytes_=0,prealloc_processor_mic_buffer_bytes_=0,
 prealloc_spk_buffer_bytes_=0,prealloc_spk_ref_buffer_bytes_=0,prealloc_tx_ref_mono_buffer_bytes_=0,prealloc_aec_output_bytes_=0;
 void release_audio_buffers_();bool allocate_audio_buffers_(AudioTaskCtx&);
};
""" + helpers
    code += method(pipeline, "void ESPAudioStack::release_audio_buffers_()")
    code += method(pipeline, "bool ESPAudioStack::allocate_audio_buffers_(")
    code += r"""
int main(){
 ESPAudioStack s;AudioTaskCtx c;
 assert(s.allocate_audio_buffers_(c));
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
 assert(s.prealloc_processor_mic_buffer_==nullptr);
#else
 assert(s.prealloc_processor_mic_buffer_bytes_==1024);
#endif
 const auto before=allocation_calls;const auto bytes=live_bytes();
 for(unsigned i=0;i<10;++i)assert(s.allocate_audio_buffers_(c));
 assert(allocation_calls==before&&live_bytes()==bytes);s.release_audio_buffers_();assert(allocations.empty());
#ifndef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
 // An opted-in planar processor borrows one secondary plane, not a duplicate
 // primary plus secondary interleaved buffer. The reserve remains reusable.
 c.processor_planar_input=true;assert(s.allocate_audio_buffers_(c));
 assert(s.prealloc_processor_mic_buffer_bytes_==512);
 const auto planar_before=allocation_calls;
 for(unsigned i=0;i<10;++i)assert(s.allocate_audio_buffers_(c));
 assert(allocation_calls==planar_before);s.release_audio_buffers_();assert(allocations.empty());
#endif
 // Output-only hardware keeps its TX workspace but allocates no absent RX.
 s.rx=false;s.processor_=nullptr;s.tdm_second_mic_slot_=-1;c.processor_spec_loaded=false;
 c.use_tdm_ref=false;c.use_tdm_bus=false;c.rx_frame_bytes=512;
 assert(s.allocate_audio_buffers_(c));
 assert(!s.prealloc_rx_buffer_&&!s.prealloc_mic_buffer_&&s.prealloc_spk_buffer_);
 assert(live_bytes()==512);s.release_audio_buffers_();assert(allocations.empty());
}
"""
    compile_run(tmp_path, code, *(["-DUSE_ESP_AUDIO_STACK_MIC_DOWNMIX"] if downmix else []))


@pytest.mark.parametrize("enabled", [False, True])
def test_disabled_afe_counters_take_no_instance_storage_and_keep_telemetry_defaults(tmp_path, enabled):
    stub = tmp_path / "esphome/core/log.h"
    stub.parent.mkdir(parents=True)
    stub.write_text("#pragma once\n#define ESPHOME_LOG_LEVEL_DEBUG 4\n#define ESPHOME_LOG_LEVEL 4\n")
    header = ROOT / "esphome/components/esp_afe/afe_diagnostic_counter.h"
    code = '#include "' + str(header) + '"\n' + r"""
#include <cassert>
using namespace esphome::esp_afe;
struct Storage {
 unsigned live=7;
 [[no_unique_address]] AfeDiagnosticCounter<uint32_t,1> first{0};
 [[no_unique_address]] AfeDiagnosticCounter<uint32_t,2> second{0};
 [[no_unique_address]] AfeDiagnosticCounter<float,3,1> free{1.0f};
};
int main(){
 Storage s;s.first.store(9);s.second.fetch_add(3);s.free.store(0.25f);
#ifdef USE_ESP_AUDIO_STACK_TELEMETRY
 static_assert(sizeof(Storage)==16);assert(s.first.load()==9&&s.second.load()==3&&s.free.load()==0.25f);
#else
 static_assert(sizeof(Storage)==4);assert(s.first.load()==0&&s.second.load()==0&&s.free.load()==1.0f);
#endif
 assert(s.live==7);
}
"""
    compile_run(tmp_path, code, "-I" + str(tmp_path), *(["-DUSE_ESP_AUDIO_STACK_TELEMETRY"] if enabled else []))


def test_rate_converter_reuses_same_format_and_reopens_on_reset_failure(tmp_path):
    source = (COMPONENT / "audio_effects_rate_converter.cpp").read_text()
    helpers = source[source.index("namespace {"):source.index("}  // namespace")+len("}  // namespace")]
    fixture = (ROOT / "tests/fixtures/rate_conversion.cpp").read_text()
    fixture = fixture.replace("int esp_ae_rate_cvt_open(", "unsigned opens=0,resets=0,closes=0;bool reset_failure=false;\nint esp_ae_rate_cvt_open(")
    fixture = fixture.replace("*h=new esp_ae_rate_cvt_cfg_t(*c);return 0;", "++opens;*h=new esp_ae_rate_cvt_cfg_t(*c);return 0;")
    fixture = fixture.replace("int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){return 0;}", "int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){++resets;return reset_failure?1:0;}")
    fixture = fixture.replace("void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t h){delete h;}", "void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t h){++closes;delete h;}")
    code = fixture + helpers + r"""
int main(){
 {RateCvtHandle c;c.init(3,48000,16000,3,3,1);assert(c.ready());assert(opens==1&&resets==0);
  for(unsigned i=0;i<20;++i){c.init(3,48000,16000,3,3,1);assert(c.ready());}
  assert(opens==1&&resets==20&&closes==0);
  c.init(2,32000,16000,3,3,1);assert(c.ready());assert(opens==2&&closes==1);
  reset_failure=true;c.init(2,32000,16000,3,3,1);assert(closes==2&&c.ready()&&opens==3);
  reset_failure=false;c.reset();assert(opens==3&&closes==2);
 }assert(closes==3);
}
"""
    compile_run(tmp_path, code)


def mono_converter_fixture():
    source = (COMPONENT / "audio_effects_rate_converter.cpp").read_text()
    helpers = source[source.index("namespace {"):source.index("}  // namespace") + len("}  // namespace")]
    start = source.index("class AudioEffectsRateConverterImpl {")
    mono = source[start:source.index("\n};", start) + len("\n};")]
    fixture = (ROOT / "tests/fixtures/rate_conversion.cpp").read_text()
    fixture = fixture.replace(
        "unsigned allocation_calls=0;",
        "unsigned allocation_calls=0,free_calls=0,rate_open_calls=0,rate_opens=0,rate_resets=0,rate_closes=0,"
        "bit_opens=0,bit_closes=0;bool rate_open_failure=false;",
    )
    fixture = fixture.replace(
        "void heap_caps_free(void*p){allocations.erase(p);std::free(p);}",
        "void heap_caps_free(void*p){if(p){++free_calls;assert(allocations.erase(p)==1);}std::free(p);}",
    )
    fixture = fixture.replace(
        "*h=new esp_ae_bit_cvt_cfg_t(*c);return 0;",
        "++bit_opens;*h=new esp_ae_bit_cvt_cfg_t(*c);return 0;",
    )
    fixture = fixture.replace(
        "void esp_ae_bit_cvt_close(esp_ae_bit_cvt_handle_t h){delete h;}",
        "void esp_ae_bit_cvt_close(esp_ae_bit_cvt_handle_t h){++bit_closes;delete h;}",
    )
    fixture = fixture.replace(
        "*h=new esp_ae_rate_cvt_cfg_t(*c);return 0;",
        "++rate_open_calls;if(rate_open_failure)return 1;++rate_opens;*h=new esp_ae_rate_cvt_cfg_t(*c);return 0;",
    )
    fixture = fixture.replace(
        "int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){return 0;}",
        "int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){++rate_resets;return 0;}",
    )
    fixture = fixture.replace(
        "void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t h){delete h;}",
        "void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t h){++rate_closes;delete h;}",
    )
    return fixture + helpers + "\n" + mono


@pytest.mark.parametrize("ratio", [1, 3, 6])
def test_mono_converter_reserves_only_32bit_scratch_and_retains_it_between_formats(tmp_path, ratio):
    # The Espressif stub checks wrapper routing and exact output samples, not DSP quality.
    code = mono_converter_fixture() + r"""
int main(){
 constexpr size_t ratio=TEST_RATIO,quantum=256,in_count=quantum*ratio;
 std::vector<int16_t> input16(in_count),out(quantum);
 std::vector<int32_t> input32(in_count);
 for(size_t i=0;i<in_count;++i){
   input16[i]=static_cast<int16_t>(static_cast<int>(i*193%65536)-32768);
   input32[i]=static_cast<int32_t>(input16[i])*65536+static_cast<int32_t>(i%65536);
 }
 const auto expected_rate_opens=ratio>1?1u:0u;
 {
   AudioEffectsRateConverterImpl c;c.init(ratio,16000*ratio,16000,3,1,false);
   assert(c.prepare(in_count,false));
   assert(allocation_calls==0&&live_bytes()==0); // 16-bit samples go directly to the rate converter.
   assert(rate_open_calls==expected_rate_opens&&rate_opens==expected_rate_opens&&bit_opens==0);
   auto check_output=[&]{for(size_t i=0;i<quantum;++i)assert(out[i]==input16[i*ratio]);};
   for(unsigned frame=0;frame<128;++frame){
     assert(c.process(input16.data(),out.data(),in_count));check_output();
     assert(allocation_calls==0&&rate_opens==expected_rate_opens);
   }
   assert(c.prepare(in_count,true));
   // 48 -> 16 kHz with a 256-sample output quantum requires exactly 1536 scratch bytes.
   const auto expected_scratch=ratio>1?in_count*sizeof(int16_t):0;
   assert(live_bytes()==expected_scratch&&allocation_calls==(ratio>1?1u:0u));
   assert(rate_open_calls==expected_rate_opens&&rate_opens==expected_rate_opens&&bit_opens==1);
   const auto warm_allocations=allocation_calls;
   for(unsigned frame=0;frame<128;++frame){
     assert(c.process_strided_32(input32.data(),out.data(),quantum,1,0));check_output();
   }
   assert(c.prepare(in_count,false));
   for(unsigned frame=0;frame<128;++frame){
     assert(c.process_strided(input16.data(),out.data(),quantum,1,0));check_output();
   }
   assert(c.prepare(in_count,true));
   for(unsigned frame=0;frame<128;++frame){
     assert(c.process_strided_32(input32.data(),out.data(),quantum,1,0));check_output();
   }
   assert(live_bytes()==expected_scratch&&allocation_calls==warm_allocations&&free_calls==0);
   assert(rate_open_calls==expected_rate_opens&&rate_opens==expected_rate_opens&&rate_resets==0&&rate_closes==0);
   assert(bit_opens==1&&bit_closes==0);
 }
 assert(allocations.empty()&&free_calls==(ratio>1?1u:0u));
 assert(rate_closes==expected_rate_opens&&bit_closes==1);
}
"""
    compile_run(tmp_path, code, f"-DTEST_RATIO={ratio}")


def test_mono_16bit_prepare_still_reports_rate_converter_open_failure(tmp_path):
    code = mono_converter_fixture() + r"""
int main(){
 AudioEffectsRateConverterImpl c;c.init(3,48000,16000,3,1,false);
 rate_open_failure=true;
 assert(!c.prepare(768,false));
 assert(rate_open_calls==1&&rate_opens==0&&bit_opens==0);
 assert(allocation_calls==0&&allocations.empty());
}
"""
    compile_run(tmp_path, code)


@pytest.mark.parametrize("dual", [False, True])
def test_clock_only_capture_omits_playback_ring_but_direct_cpp_output_keeps_it(tmp_path, dual):
    owner = (COMPONENT / "esp_audio_stack.cpp").read_text()
    header = (COMPONENT / "esp_audio_stack.h").read_text()
    ring = method(owner, "  if (this->has_tx_output_())")
    code = r"""
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <memory>
constexpr size_t SPEAKER_BUFFER_MIN_BYTES=2048;
#define ESP_LOGE(...) ((void)0)
size_t ring_bytes=0;unsigned calls=0;
enum class RingBufferPolicy { INTERNAL, PREFER_PSRAM };
RingBufferPolicy last_policy;
std::shared_ptr<int> create_ring_buffer(size_t n,RingBufferPolicy policy,const char*) {
  ++calls; ring_bytes=n; last_policy=policy; return std::make_shared<int>(1);
}
struct ESPAudioStack {
 struct Gate { bool setup(){return true;} } speaker_write_gate_;
 bool speaker_buffer_in_psram_=true;
 int din_pin_=4,dout_pin_=-1;bool dual_i2s_bus_=false;
 struct Bus{int din_pin=-1,dout_pin=-1;}rx_bus_,tx_bus_;
 unsigned sample_rate_=16000,speaker_buffer_duration_ms_=500;
 size_t speaker_buffer_size_=0;std::shared_ptr<int>speaker_buffer_;
 unsigned get_speaker_channels()const{return 1;}void mark_failed(){assert(false);}
""" + method(header, "  bool has_rx_input_() const") + method(header, "  bool has_tx_output_() const")
    code += "void setup_ring(){" + ring + "}\n};\n"
    code += r"""
int main(){
 ESPAudioStack s;
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
 s.dual_i2s_bus_=true;s.rx_bus_.din_pin=4;
#endif
 assert(s.has_rx_input_());s.setup_ring();assert(calls==0&&!s.speaker_buffer_&&s.speaker_buffer_size_==0);
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
 s.tx_bus_.dout_pin=8;
#else
 s.dout_pin_=8;
#endif
 // No facade is necessary for advanced C++ play() callers with physical TX.
 s.setup_ring();assert(calls==1&&s.speaker_buffer_&&ring_bytes==16000);
 assert(last_policy==RingBufferPolicy::PREFER_PSRAM);
 s.speaker_buffer_in_psram_=false;s.sample_rate_=48000;s.setup_ring();assert(ring_bytes==48000 && last_policy==RingBufferPolicy::INTERNAL);
}
"""
    compile_run(tmp_path, code, *(["-DUSE_ESP_AUDIO_STACK_DUAL_BUS"] if dual else []))


@pytest.mark.parametrize("wide_tx", [False, True])
def test_buffer_requirements_follow_the_actual_session_geometry(tmp_path, wide_tx):
    header = COMPONENT / "audio_buffer_requirements.h"
    code = f'#include "{header}"\n' + r'''
#include <cassert>
using esphome::esp_audio_stack::AudioBufferRequirements;
struct Frame {
 size_t rx_frame_bytes=2048, input_frame_bytes=512, speaker_frame_bytes=768;
 size_t bus_frame_bytes=768, output_frame_bytes=320, bus_frame_size=384;
 unsigned speaker_channels=1, num_ch=2, i2s_bps=4;
 bool mic_separate=true, processor_planar_input=false, use_tdm_bus=false;
 bool use_stereo_aec_ref=false, use_tdm_ref=false;
};
int main() {
 Frame frame;
 auto mono=AudioBufferRequirements::for_frame(frame,true,true,false);
 assert(mono.rx_bytes==2048 && mono.mic_bytes==512 && mono.processor_mic_bytes==0);
 assert(mono.spk_bytes==768 && mono.spk_ref_bytes==512 && mono.aec_output_bytes==320);
 auto interleaved=AudioBufferRequirements::for_frame(frame,true,true,true);
 assert(interleaved.processor_mic_bytes==1024);
 frame.processor_planar_input=true;
 auto planar=AudioBufferRequirements::for_frame(frame,true,true,true);
 assert(planar.processor_mic_bytes==512 && planar.tx_ref_mono_bytes==0);
 auto playback=AudioBufferRequirements::for_frame(frame,false,false,false);
 assert(playback.rx_bytes==0 && playback.mic_bytes==0 && playback.spk_ref_bytes==0);
 assert(playback.spk_bytes==768 && playback.aec_output_bytes==0);
#ifdef USE_ESP_AUDIO_STACK_STEREO_TX
 assert(playback.tx_interleave_bytes==1536 && playback.tx_32_bytes==3072);
 frame.use_tdm_bus=true;
 auto tdm=AudioBufferRequirements::for_frame(frame,true,true,true);
 assert(tdm.tx_interleave_bytes==0 && tdm.tx_32_bytes==1536);
#endif
}
'''
    flags = ("-DUSE_ESP_AUDIO_STACK_STEREO_TX", "-DUSE_ESP_AUDIO_STACK_32BIT") if wide_tx else ()
    compile_run(tmp_path, code, *flags)


@pytest.mark.parametrize("wake", [False, True])
def test_mono_aec_reserves_two_planes_only_for_wake_filter(tmp_path, wake):
    header = COMPONENT / "audio_buffer_requirements.h"
    code = f'#include "{header}"\n' + r"""
#include <cassert>
using namespace esphome::esp_audio_stack;
struct Frame {
 size_t rx_frame_bytes=6144, input_frame_bytes=512, speaker_frame_bytes=1536;
 size_t bus_frame_bytes=1536, output_frame_bytes=512;
 unsigned speaker_channels=1;
 bool mic_separate=true, processor_planar_input=false, use_tdm_bus=true;
 bool use_stereo_aec_ref=false, use_tdm_ref=true;
};
int main() {
 Frame f;
 auto req=AudioBufferRequirements::for_frame(f,true,true,true);
 assert(req.mic_bytes==512 && req.spk_ref_bytes==512 && req.aec_output_bytes==512);
 assert(AudioBufferRequirements::for_frame(f,true,false,true).processor_mic_bytes==0);
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
 assert(req.processor_mic_bytes==1024);
 int16_t storage[512]{}, mono[256]{};
 auto pair=WakeInputPlanes::from(nullptr,storage,256);
 assert(pair.primary==storage && pair.secondary==storage+256);
 pair.primary[0]=INT16_MIN; pair.secondary[0]=INT16_MAX;
 pair.primary[1]=-2; pair.secondary[1]=-1;
 pair.primary[2]=pair.secondary[2]=INT16_MIN;
 pair.primary[255]=pair.secondary[255]=INT16_MAX;
 pair.mix_into(mono,256);
 assert(mono[0]==0 && mono[1]==-1 && mono[2]==INT16_MIN && mono[255]==INT16_MAX);
#else
 assert(req.processor_mic_bytes==0);
#endif
}
"""
    flags = ["-DUSE_ESP_AUDIO_STACK_MIC_DOWNMIX"]
    if wake:
        flags.append("-DUSE_ESP_AUDIO_STACK_WAKE_FILTER")
    compile_run(tmp_path, code, *flags)


def test_rate_converter_capacity_is_separate_from_delivered_frame(tmp_path):
    """48 kHz TDM, 16 kHz AFE and a 256-sample period with the 1.4.6 capacity check."""
    source = (COMPONENT / "audio_effects_rate_converter.cpp").read_text()
    multi = method(source, "class MultiChannelAudioEffectsRateConverterImpl") + ";\n"
    code = mono_converter_fixture() + "\n" + multi + r"""
int main() {
  constexpr size_t n=256, input=3*n;
  rate_extra=128;
  std::vector<int16_t> mono(input), first(n+2,1234), second(n+2,1234), ref(n+2,1234);
  std::vector<int32_t> wide(input);
  for(size_t i=0;i<input;++i) {
    mono[i]=i;
    wide[i]=int32_t(mono[i])*65536;
  }
  int16_t *a=first.data()+1, *b=second.data()+1, *r=ref.data()+1;
  const uint8_t offsets[]={0,2,1};
  // Three packed slots can feed the SDK directly. The four-slot layout must
  // select only the active channels and exclude the unused slot before SRC.
  for(size_t stride : {3,4}) {
    std::vector<int16_t> tdm(input*stride,-1234);
    for(size_t i=0;i<input;++i) {
      tdm[i*stride]=i; tdm[i*stride+2]=1000+i; tdm[i*stride+1]=2000+i;
    }
    MultiChannelAudioEffectsRateConverterImpl c;
    c.init(3,3,48000,16000,3,1,false);
    assert(c.prepare(input,n,3,stride,false));
    assert(live_bytes()==(stride==3 ? 2304 : 6912));
    const auto allocs=allocation_calls,queries=rate_queries;
    const auto rates=interleaved_rate_calls,splits=deinterleaves;
    const uint8_t invalid[]={0,2,static_cast<uint8_t>(stride)};
    assert(!c.process_planar(tdm.data(),n,stride,invalid,a,b,r,2));
    assert(interleaved_rate_calls==rates && deinterleaves==splits);
    auto convert=[&]{return c.process_planar(tdm.data(),n,stride,offsets,a,b,r,2);};
    for(int pass=0;pass<4;++pass) {
      assert(convert());
      assert((last_rate_input==tdm.data())==(stride==3));
      for(size_t i=0;i<n;++i)assert(a[i]==3*i && b[i]==1000+3*i && r[i]==2000+3*i);
    }
    assert(interleaved_rate_calls==rates+4 && deinterleaves==splits+4);
    a[0]=b[0]=r[0]=42;
    rate_short_frame=true;
    assert(!convert());
    rate_short_frame=false;
    rate_process_failure=true;
    assert(!convert());
    rate_process_failure=false;
    assert(deinterleaves==splits+4 && a[0]==42 && b[0]==42 && r[0]==42);
    deinterleave_failure=true;
    assert(!convert());
    deinterleave_failure=false;
    assert(convert());
    assert(allocation_calls==allocs && rate_queries==queries && queries>0);
  }
  for(bool is_wide : {false,true}) {
    AudioEffectsRateConverterImpl c;
    c.init(3,48000,16000,3,1,false);
    assert(c.prepare(input,is_wide));
    const auto allocs=allocation_calls,queries=rate_queries;
    for(int pass=0;pass<4;++pass) {
      assert(is_wide ? c.process_strided_32(wide.data(),a,n,1,0) : c.process(mono.data(),a,input));
      for(size_t i=0;i<n;++i)assert(a[i]==3*i);
    }
    assert(allocation_calls==allocs && rate_queries==queries);
    rate_short_frame=true;
    a[0]=42;
    assert(!c.process(mono.data(),a,input) && a[0]==42);
    rate_short_frame=false;
  }
  assert(first.front()==1234 && first.back()==1234 && second.front()==1234 && second.back()==1234);
  assert(ref.front()==1234 && ref.back()==1234 && allocations.empty());
  rate_query_failure=true;
  AudioEffectsRateConverterImpl c;
  c.init(3,48000,16000,3,1,false);
  assert(!c.prepare(input,false));
}
"""
    compile_run(tmp_path, code)


def test_rate_converter_buffer_placement_and_preparation_failure(tmp_path):
    """Include the public wrappers so the configured heap must reach each allocation."""
    header = (COMPONENT / "esp_audio_stack.h").read_text()
    source = (COMPONENT / "audio_effects_rate_converter.cpp").read_text()
    fixture = (ROOT / "tests/fixtures/rate_conversion.cpp").read_text()
    declarations = header[header.index("class AudioEffectsRateConverterImpl;"):header.index("/// Full-duplex I2S")]
    implementation = source[source.index("namespace {"):source.index("#endif  // esp-audio-libs headers available")]
    # Compile the actual setup and session calls with the production converter signatures.
    setup = method((COMPONENT / "esp_audio_stack.cpp").read_text(), "void ESPAudioStack::setup()")
    session = method((COMPONENT / "audio_pipeline.cpp").read_text(), "bool ESPAudioStack::prepare_audio_context_(")

    def init_calls(body, names):
        calls = []
        for name in names:
            start = body.index(f"this->{name}_rate_converter_.init(")
            calls.append(body[start:body.index(";", start) + 1])
        return "\n".join(calls)

    code = fixture + "\n#include <memory>\n" + declarations + implementation + r"""
struct Pipeline {
  AudioEffectsRateConverter mic_rate_converter_, play_ref_rate_converter_;
  MultiChannelAudioEffectsRateConverter rx_rate_converter_;
  uint32_t rate_conversion_ratio_=3, sample_rate_=48000;
  uint8_t rate_cvt_complexity_=3, rate_cvt_perf_type_=1;
  bool buffers_in_psram_=false;
  uint32_t get_output_sample_rate() const { return 16000; }
  void setup() {
""" + init_calls(setup, ("mic", "play_ref")) + r"""
  }
  void session() {
    struct { unsigned ratio=3, rx_rate_converter_channels=3; } ctx;
""" + init_calls(session, ("mic", "play_ref", "rx")) + r"""
  }
};
int main() {
  constexpr size_t input=768, n=256;
  rate_extra=128;  // SDK requires capacity for 384 samples per output.
  int16_t tdm[input*4]{}, first[n], second[n], ref[n];
  int32_t wide[input*4]{};
  const uint8_t offsets[]={0,2,1};
  {
    Pipeline pipeline;
    for(bool psram : {true,false,true}) {
      pipeline.buffers_in_psram_=psram;
      expected_caps=(psram ? MALLOC_CAP_SPIRAM : MALLOC_CAP_INTERNAL) | MALLOC_CAP_8BIT;
      const auto before=allocation_calls;
      pipeline.setup();
      assert(pipeline.mic_rate_converter_.prepare(input,true));
      assert(pipeline.play_ref_rate_converter_.prepare(input,false));
      pipeline.session();
      assert(pipeline.mic_rate_converter_.prepare(input,true));
      assert(pipeline.play_ref_rate_converter_.prepare(input,false));
      assert(pipeline.rx_rate_converter_.prepare(input,n,3,4,true,first,ref,2,second));
      // Mono scratch + two mono outputs + TDM scratch + packed input and output.
      assert(allocation_calls==before+6);
    }
  }
  assert(allocations.empty());
  for(bool psram : {false,true}) {
    expected_caps=(psram ? MALLOC_CAP_SPIRAM : MALLOC_CAP_INTERNAL) | MALLOC_CAP_8BIT;
    for(size_t stride : {3,4})for(bool wide_input : {false,true}) {
      MultiChannelAudioEffectsRateConverter c;
      if(psram)c.init(3,3,48000,16000,3,1,true);
      else c.init(3,3,48000,16000);
      assert(c.prepare(input,n,3,stride,wide_input,first,ref,2,second));
      assert(live_bytes()==(stride==3 ? 2304 : 6912)+(wide_input ? input*stride*sizeof(int16_t) : 0));
      const auto prepared=allocation_calls;
      for(int frame=0;frame<8;++frame)
        assert(wide_input ? c.process_planar_32(wide,n,stride,offsets,first,second,ref,2)
                          : c.process_planar(tdm,n,stride,offsets,first,second,ref,2));
      assert(allocation_calls==prepared);
    }
    assert(allocations.empty());
    {
      AudioEffectsRateConverter c;
      if(psram)c.init(3,48000,16000,3,1,true);
      else c.init(3,48000,16000);
      assert(c.prepare(input,true));
      assert(live_bytes()==(input+n+rate_extra)*sizeof(int16_t));
      const auto prepared=allocation_calls;
      for(int frame=0;frame<8;++frame)assert(c.process_strided_32(wide,first,n,1,0));
      assert(allocation_calls==prepared);
    }
    assert(allocations.empty());
  }
  {
    MultiChannelAudioEffectsRateConverter c;
    c.init(3,3,48000,16000,3,1,true);
    fail_allocation=allocation_calls+2;
    assert(!c.prepare(input,n,3,4,false,first,ref,2,second));
    assert(allocation_calls==fail_allocation);
    assert(c.prepare(input,n,3,4,false,first,ref,2,second));
    assert(live_bytes()==6912);
  }
  assert(allocations.empty());
}
"""
    compile_run(tmp_path, code, "-DUSE_ESP_AUDIO_STACK_MONO_RX", "-DUSE_ESP_AUDIO_STACK_MULTI_RX")


def test_primary_aec_keeps_one_extra_plane_and_conditions_both_inputs(tmp_path):
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    code = (
        f'#include "{COMPONENT / "audio_buffer_requirements.h"}"\n'
        f'#include "{COMPONENT / "audio_core_audio_utils.h"}"\n'
        + r"""
#include <cassert>
#include <cstring>
using namespace esphome::esp_audio_stack;
namespace esp_audio_libs::gain {
void apply(void*src,void*dst,int32_t gain,size_t samples,size_t){
 auto*in=static_cast<int16_t*>(src);auto*out=static_cast<int16_t*>(dst);
 for(size_t i=0;i<samples;i++)out[i]=int16_t((int64_t(in[i])*gain)>>31);
}
}
struct AudioTaskCtx {
 size_t rx_frame_bytes=12288,input_frame_bytes=1024,speaker_frame_bytes=3072;
 size_t bus_frame_bytes=3072,output_frame_bytes=1024,input_frame_size=512;
 unsigned speaker_channels=1,processor_mic_channels=1;
 bool mic_separate=true,use_tdm_bus=true,use_stereo_aec_ref=false,use_tdm_ref=true;
 bool processor_planar_input=false,correct_dc_offset=false;
 int32_t input_gain_q31=INT32_MAX;
 float input_gain_boost=1;
 int16_t *mic_buffer=nullptr,*processor_mic_buffer=nullptr;
};
struct ESPAudioStack {
 DcBlockerState dc_primary_,dc_secondary_;
 void apply_input_conditioning_(AudioTaskCtx&);
};
"""
        + method(pipeline, "void ESPAudioStack::apply_input_conditioning_(")
        + r"""
int main() {
 AudioTaskCtx ctx;
 auto req=AudioBufferRequirements::for_frame(ctx,true,true,true);
 assert(req.mic_bytes==1024 && req.processor_mic_bytes==1024);
 int16_t a[512],b[512];
 ctx.mic_buffer=a;ctx.processor_mic_buffer=b;
 auto planes=WakeInputPlanes::from(a,b,512);
 assert(planes.primary==a && planes.secondary==b);
 for(int i=0;i<512;i++){a[i]=400;b[i]=-200;}
 ESPAudioStack stack{};
 ctx.input_gain_boost=2;stack.apply_input_conditioning_(ctx);
 assert(a[511]==800 && b[511]==-400);
 ctx.input_gain_boost=1;ctx.input_gain_q31=1<<30;
 stack.apply_input_conditioning_(ctx);
 assert(a[511]==400 && b[511]==-200);
 ctx.input_gain_q31=0;stack.apply_input_conditioning_(ctx);
 for(int i=0;i<512;i++)assert(a[i]==0 && b[i]==0);
}
"""
    )
    compile_run(tmp_path, code, "-DUSE_ESP_AUDIO_STACK_WAKE_FILTER")


def test_software_reference_prepares_sdk_history_before_first_speaker_period(tmp_path):
    """Model a lazy SDK buffer and check the production preparation and TX paths."""
    header = (COMPONENT / "esp_audio_stack.h").read_text()
    source = (COMPONENT / "audio_effects_rate_converter.cpp").read_text()
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    fixture = (ROOT / "tests/fixtures/rate_conversion.cpp").read_text()
    fixture = fixture.replace(
        "int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){return 0;}",
        """bool history=false, reset_error=false, realtime=false;
unsigned growth=0, resets=0;
int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t){
  ++resets; history=false; return reset_error ? -1 : 0;
}""",
    ).replace(
        "++interleaved_rate_calls;",
        """++interleaved_rate_calls;
  if (!growth) {
    if (realtime) return -3;
    ++growth;
    for (size_t i=0;i<n;++i) assert(static_cast<int16_t*>(in)[i]==0);
  }
  history=true;""",
    )
    declarations = header[header.index("class AudioEffectsRateConverterImpl;"):header.index("/// Full-duplex I2S")]
    implementation = source[source.index("namespace {"):source.index("#endif  // esp-audio-libs headers available")]
    code = fixture + "\n#include <memory>\n#include <atomic>\n" + declarations + implementation + r"""
struct AudioTaskCtx {
  size_t bus_frame_size=768, input_frame_bytes=512;
  bool use_stereo_aec_ref=false, use_tdm_ref=false, processor_enabled=true;
};
struct ESPAudioStack {
  AudioEffectsRateConverter play_ref_rate_converter_;
  int16_t prealloc_spk_buffer_[768], prealloc_spk_ref_buffer_[256], direct_aec_ref_[256];
  bool direct_aec_ref_valid_=false, error=false;
  std::atomic<bool> audio_stack_running_{true};
  void set_i2s_error_(bool value) { error=value; }
  void fail_audio_session_(const char *);
  void save_tx_reference_(AudioTaskCtx &, const int16_t *);
  bool prepare(AudioTaskCtx &ctx, bool processor_buffers_needed=true) {
""" + method(pipeline, "auto prepare_rate_converters =") + r""";
    return prepare_rate_converters();
  }
};
""" + method(pipeline, "void ESPAudioStack::save_tx_reference_(") + "\n" + method(
        pipeline, "void ESPAudioStack::fail_audio_session_("
    ) + r"""
int main() {
  AudioTaskCtx c;
  for(unsigned extra : {0u, 128u}) {
    ESPAudioStack s;
    rate_extra=extra; growth=resets=0; realtime=history=false;
    s.play_ref_rate_converter_.init(3,48000,16000);
    std::fill_n(s.prealloc_spk_buffer_,768,123);
    std::fill_n(s.direct_aec_ref_,256,456);
    c.use_tdm_ref=true; assert(s.prepare(c)); c.use_tdm_ref=false;
    c.use_stereo_aec_ref=true; assert(s.prepare(c)); c.use_stereo_aec_ref=false;
    assert(s.prepare(c,false) && growth==0);
    assert(s.prepare(c));
    // Only the existing output-capacity adapter may allocate wrapper memory.
    assert(live_bytes()==(extra ? (256+extra)*sizeof(int16_t) : 0));
    for(auto sample : s.direct_aec_ref_) assert(sample==456);
    const auto allocations_before=allocation_calls;
    realtime=true;
    int16_t speech[768];
    std::fill_n(speech,768,321);
    assert(!history && !s.direct_aec_ref_valid_);
    s.save_tx_reference_(c,speech);
    assert(s.direct_aec_ref_valid_ && !s.error && s.audio_stack_running_);
    assert(growth==1 && resets==1 && allocation_calls==allocations_before);
    for(auto sample : s.direct_aec_ref_) assert(sample==321);
    rate_process_failure=true;
    s.save_tx_reference_(c,speech);
    assert(!s.direct_aec_ref_valid_ && s.error && !s.audio_stack_running_);
    realtime=false;
    assert(!s.prepare(c));
    rate_process_failure=false;
    reset_error=true; assert(!s.prepare(c)); reset_error=false;
    assert(s.prepare(c) && !history);
  }
  assert(allocations.empty());
  ESPAudioStack bypass;
  bypass.play_ref_rate_converter_.init(1,16000,16000);
  const auto before=interleaved_rate_calls;
  c.bus_frame_size=256;
  assert(bypass.prepare(c) && before==interleaved_rate_calls);
}
"""
    compile_run(tmp_path, code, "-DUSE_ESP_AUDIO_STACK_MONO_REF")
