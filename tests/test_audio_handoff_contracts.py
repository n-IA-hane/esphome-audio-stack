"""Exercise live production methods at RX/TX, consumer and reference boundaries.

Only I/O, scheduler and DSP algorithms are adapters. Method bodies are loaded
from the current checkout, never from the audit's frozen reproductions.
"""

from pathlib import Path
import subprocess

from speaker_gate_host import SPEAKER_GATE_FLAGS

import pytest

from test_volume_reference_runtime import method
from test_audio_failure_runtime import failure_source

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "esphome/components/esp_audio_stack"


def run_cpp(tmp_path, source, *flags):
    cpp = tmp_path / "contract.cpp"
    cpp.write_text(source)
    binary = tmp_path / "contract"
    result = subprocess.run(
        ["g++", "-std=c++17", "-pthread", *(SPEAKER_GATE_FLAGS if "HostSpeakerGate" in source else ()), *flags, str(cpp), "-o", str(binary)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("failed_direction", ["rx", "tx"])
@pytest.mark.parametrize("invalid_state", [False, True])
def test_directional_io_failure_is_not_cleared_by_other_direction(tmp_path, failed_direction, invalid_state):
    from test_tx_dma_completion_runtime import completion_source
    pipeline=(COMPONENT/'audio_pipeline.cpp').read_text()
    code=completion_source().split('int main(int argc,char**argv)')[0]
    code=code.replace('struct AudioTaskCtx{uint8_t speaker_channels=1;',
                      'struct AudioTaskCtx{int16_t storage[8]{},*rx_buffer=storage;size_t rx_frame_bytes=16,rx_pending_bytes=0,bus_frame_size=8;int64_t rx_capture_time_us=0;int consecutive_rx_errors=0,invalid_rx_state_errors=0;uint8_t speaker_channels=1;')
    code=code.replace(' bool write_tx_frame_(AudioTaskCtx&',
                      ' bool read_rx_frame_(AudioTaskCtx&,const char*);void *rx_handle_=this;\n'
                      ' std::atomic<uint32_t>rx_dma_buffers_dropped_{0};\n'
                      ' void update_rx_capture_time_(AudioTaskCtx&,size_t,uint32_t){}\n'
                      ' bool write_tx_frame_(AudioTaskCtx&')
    adapter="int rx_error=0;int i2s_channel_read(void*,void*,size_t n,size_t *read,unsigned){*read=rx_error?0:n;return rx_error;}\n"
    # The actual RX method is added after its adapter; TX uses its new DMA owner.
    pos=code.index('struct ESPAudioStack{')
    code=code[:pos]+adapter+code[pos:]
    code+=method(pipeline,'bool ESPAudioStack::read_rx_frame_(')+'\n'
    if failed_direction=='rx':
        code+=f'int main(){{Rig r;rx_error={2 if invalid_state else 1};\n'+r"""
 for(unsigned i=0;i<101;i++){r.irq();r.drain();r.stack.read_rx_frame_(r.ctx,"test");if(r.stack.audio_stack_running_)r.write(false);}
 assert(r.stack.has_i2s_error_&&!r.stack.audio_stack_running_&&"healthy TX must not mask failed RX");
}
"""
    elif invalid_state:
        code+=r"""
int main(){Rig r;i2s_event_data_t bad{nullptr,r.pcm[0].data(),1};r.stack.tx_on_sent_callback(&r.driver,&bad,&r.stack);
 r.stack.drain_tx_completion_events_();assert(!r.stack.read_rx_frame_(r.ctx,"healthy"));
 assert(r.stack.has_i2s_error_&&!r.stack.audio_stack_running_&&"healthy RX must not mask TX geometry failure");}
"""
    else:
        code+=r"""
int main(){Rig r;for(unsigned i=0;i<Rig::N;i++)r.write(false);
 uint8_t pcm[Rig::BYTES]{};assert(!r.stack.write_tx_dma_blocks_(r.ctx,pcm,Rig::BYTES,0));
 assert(!r.stack.read_rx_frame_(r.ctx,"healthy"));
 assert(r.stack.has_i2s_error_&&!r.stack.audio_stack_running_&&"missing TX clock must end bounded admission");}
"""
    run_cpp(tmp_path,code)


def test_last_microphone_stop_unregisters_even_after_failed_session(tmp_path):
    code = failure_source().replace(
        "void unregister_mic_consumer(void*){}",
        "unsigned unregisters=0;void unregister_mic_consumer(void*){++unregisters;}",
    )
    code += r"""
int main(){
 ESPAudioStack p;p.start();p.service_audio_lifecycle_();p.finish_audio_lifecycle_();
 ESPAudioStackMicrophone m{&p};
 p.fail_audio_session_("RX");p.service_audio_lifecycle_();p.finish_audio_lifecycle_();
 m.loop();assert(m.parent_registered_ && m.active_listeners_==1);
 m.stop();m.loop();
 assert(m.active_listeners_==0 && !m.parent_registered_ && p.unregisters==1);
 for(int i=0;i<4;i++)m.loop();assert(p.unregisters==1);
 m.start();m.loop();p.service_audio_lifecycle_();p.finish_audio_lifecycle_();m.loop();
 assert(m.active_listeners_==1 && m.parent_registered_ && m.state_==microphone::STATE_RUNNING);
}
"""
    run_cpp(tmp_path, code)


@pytest.mark.parametrize("kind", ["microphone", "speaker"])
@pytest.mark.parametrize("background", [False, True])
def test_idle_callback_handoff_preserves_current_consumer_and_pcm_admission(tmp_path, kind, background):
    code = failure_source().replace(
        "#include <algorithm>", "#include <algorithm>\n#include <mutex>",
    ).replace(
        "struct Callback {unsigned count=0;void call(){++count;}};",
        "struct Callback {unsigned count=0;std::function<void()> fn;void call(){++count;if(fn)fn();}};\n"
        "struct ScopedLock {std::unique_lock<std::mutex> lock;ScopedLock(std::mutex*m):lock(*m){}};",
    ).replace(
        "Callback start_callback_,idle_callback_",
        "std::mutex registry_mutex;std::mutex*mic_consumers_mutex_=&registry_mutex;"
        "void*mic_consumers_[MAX_LISTENERS]{};size_t mic_consumer_count_=0;\n"
        "  Callback mic_start_callback_,mic_idle_callback_;\n  Callback start_callback_,idle_callback_",
    ).replace(
        "bool register_mic_consumer(void*){return true;}", "bool register_mic_consumer(void*);",
    ).replace(
        "void unregister_mic_consumer(void*){}", "void unregister_mic_consumer(void*);",
    )
    owner = (COMPONENT / "esp_audio_stack.cpp").read_text()
    code += method(owner, "bool ESPAudioStack::register_mic_consumer(") + "\n"
    code += method(owner, "void ESPAudioStack::unregister_mic_consumer(") + "\n"
    code += r"""
void run_owner(ESPAudioStack &p){p.service_audio_lifecycle_();p.finish_audio_lifecycle_();}
int main(){
 ESPAudioStack p;p.has_mic_consumers_=false;p.speaker_requested_=false;
 int old_token=1,new_token=2;
"""
    if kind == "microphone":
        code += f"p.speaker_requested_={str(background).lower()};\n" + r"""
 assert(p.register_mic_consumer(&old_token));run_owner(p);
 assert(p.is_running()&&p.processor.active);
 bool registered=false;
 p.mic_idle_callback_.fn=[&]{registered=p.register_mic_consumer(&new_token);};
 p.unregister_mic_consumer(&old_token);
 assert(registered&&p.mic_consumer_count_==1&&p.has_mic_consumers_);
 assert(p.is_running()&&p.start_requested_&&p.processor.active);
 run_owner(p);
 assert(p.is_running()&&p.processor.active&&p.opens==1&&p.closes==0);
 assert(p.register_mic_consumer(&new_token)&&p.mic_consumer_count_==1);
 assert(p.mic_idle_callback_.count==1&&p.mic_start_callback_.count==2);
 p.mic_idle_callback_.fn={};p.unregister_mic_consumer(&new_token);
 assert(!p.has_mic_consumers_&&!p.processor.active);run_owner(p);
"""
        code += f"assert(p.is_running()=={str(background).lower()});\n"
        if background:
            code += "p.stop_speaker();run_owner(p);assert(!p.is_running());\n"
    else:
        if background:
            code += "assert(p.register_mic_consumer(&old_token));\n"
        code += r"""
 p.start_speaker();run_owner(p);assert(p.is_running()&&p.speaker_running_);
 uint8_t next_pcm[64]{};size_t callback_written=99;
 p.speaker_idle_callback_.fn=[&]{
   p.start_speaker();callback_written=p.play(next_pcm,sizeof(next_pcm),0);
 };
 const auto old_bytes=p.ring.queued;p.stop_speaker();
 assert(p.speaker_idle_callback_.count==1);
 assert(p.is_running()&&p.start_requested_&&p.speaker_requested_&&p.speaker_running_);
 // The reset owner has not run yet. New PCM must remain owned by its caller.
 assert(p.request_speaker_reset_&&callback_written==0&&p.ring.queued==old_bytes);
 p.service_speaker_reset_();assert(!p.request_speaker_reset_&&p.ring.queued==0);
 assert(p.play(next_pcm,sizeof(next_pcm),0)==sizeof(next_pcm));
 assert(p.ring.queued==sizeof(next_pcm));run_owner(p);
 assert(p.is_running()&&p.speaker_running_&&p.opens==1&&p.closes==0);
 p.speaker_idle_callback_.fn={};p.stop_speaker();p.service_speaker_reset_();run_owner(p);
 assert(!p.speaker_requested_&&!p.speaker_running_&&p.ring.queued==0);
"""
        code += f"assert(p.is_running()=={str(background).lower()});\n"
        if background:
            code += "assert(p.processor.active);p.unregister_mic_consumer(&old_token);run_owner(p);assert(!p.is_running());\n"
    code += "}\n"
    run_cpp(tmp_path, code, "-O1", "-g", "-fsanitize=address,undefined")


def test_microphone_unmute_during_callback_preserves_native_capture_metadata(tmp_path):
    import esphome.components.microphone as upstream

    upstream_header = (Path(upstream.__file__).parent / "microphone.h").read_text()
    wrapper = method(upstream_header, "template<typename F> void add_data_callback(")
    capture_adapter = method(upstream_header, "template<typename F> auto as_capture_callback(")
    publisher = method(upstream_header, "void publish_audio_(")
    cpp = (COMPONENT / "microphone/esp_audio_stack_microphone.cpp").read_text()
    code = (
        r'''
#include <cassert>
#include <cstring>
#include <cstdint>
#include <functional>
#include <span>
#include <type_traits>
#include <utility>
#include <vector>
#define LOG_W_THROTTLED(...) ((void)0)
namespace audio {struct AudioStreamInfo {unsigned bits=16,channels=1,rate=16000;};}
namespace microphone {
enum {STATE_STOPPED,STATE_RUNNING};
struct AudioCapture {std::span<const uint8_t> data;audio::AudioStreamInfo stream_info;int64_t capture_time_us=0;};
template<typename F>void warn_vector_data_callback(){}
'''
        + capture_adapter
        + r'''
}
using microphone::as_capture_callback;
using microphone::AudioCapture;
struct Callbacks {
 std::vector<std::function<void(const AudioCapture&)>> callbacks;
 template<class F>void add(F f){callbacks.emplace_back(f);}
 void call(const AudioCapture& capture){for(auto &f:callbacks)f(capture);}
};
struct ESPAudioStackMicrophone {
 int state_=microphone::STATE_RUNNING;bool mute_state_=true;
 audio::AudioStreamInfo audio_stream_info_;
 std::vector<uint8_t> audio_buffer_;Callbacks data_callbacks_;
 void set_mute_state(bool v){mute_state_=v;}
 void on_audio_data_(const uint8_t*,size_t,int64_t);
'''
        + wrapper
        + publisher
        + "\n};\n"
        + method(cpp, "void ESPAudioStackMicrophone::on_audio_data_(")
        + r'''
int main(){
 ESPAudioStackMicrophone m;m.audio_buffer_.reserve(16);int calls=0;
 m.add_data_callback([&](const AudioCapture& capture){
  assert(capture.stream_info.bits==16&&capture.stream_info.channels==1&&capture.stream_info.rate==16000);
  assert(capture.capture_time_us==123456);
  if(calls++==0){for(auto v:capture.data)assert(v==0);m.set_mute_state(false);}
  else assert((std::vector<uint8_t>(capture.data.begin(),capture.data.end())==std::vector<uint8_t>{1,2,3,4}));
 });
 const uint8_t pcm[]={1,2,3,4};m.on_audio_data_(pcm,4,123456);
 assert(!m.mute_state_ && "dispatch must not overwrite the public unmute request");
 m.on_audio_data_(pcm,4,123456);assert(calls==2);
 m.state_=microphone::STATE_STOPPED;m.on_audio_data_(pcm,4,999999);assert(calls==2);
}
'''
    )
    run_cpp(tmp_path, code, "-std=c++20")


@pytest.mark.parametrize("ratio", [1, 3])
@pytest.mark.parametrize("policy", ["previous_frame", "ring_buffer"])
def test_previous_frame_follows_successful_tx_including_partial_and_clock_silence(
    tmp_path, ratio, policy
):
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    code = r"""
#include <atomic>
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <cassert>
#include <vector>
#define USE_AUDIO_PROCESSOR
#define USE_ESP_AUDIO_STACK_MONO_REF
#define USE_ESP_AUDIO_STACK_PREVIOUS_FRAME_REF
#define ESP_LOGE(...) ((void)0)
namespace esp_audio_libs::gain {
 void apply(void *in,void *out,int32_t gain,size_t n,size_t){
  auto *a=static_cast<int16_t*>(in),*b=static_cast<int16_t*>(out);
  for(size_t i=0;i<n;i++)b[i]=static_cast<int16_t>((int64_t(a[i])*gain)>>31);
 }
}
struct AudioTaskCtx {
 size_t bus_frame_size=4,speaker_frame_bytes=8,speaker_got=0,input_frame_bytes=8,tdm_tx_frame_bytes=8;
 int16_t *spk_buffer=nullptr,*spk_ref_buffer=nullptr,*tx_clock_buffer=nullptr;
 int32_t hot_output_volume_q31=INT32_MAX;
 bool speaker_running=true,speaker_paused=false,speaker_underrun=false,processor_enabled=true;
 bool mic_running=true,use_tdm_bus=false;uint8_t num_ch=1,i2s_bps=2;
};
struct Ring {
 std::vector<int16_t> pending;
 size_t read(void *out,size_t cap,unsigned){size_t bytes=pending.size()*2;assert(bytes<=cap);
 if(bytes)memcpy(out,pending.data(),bytes);pending.erase(pending.begin(),pending.begin()+bytes/2);return bytes;}
 size_t available()const{return pending.size()*2;}
 void write(void *p,size_t n){auto *v=static_cast<int16_t*>(p);pending.insert(pending.end(),v,v+n/2);}
};
struct Converter {
 unsigned calls=0,ratio=1;
 bool process(const int16_t *in,int16_t *out,size_t n){
 ++calls;for(size_t i=0;i<n/ratio;i++){int sum=0;for(unsigned k=0;k<ratio;k++)sum+=in[i*ratio+k];out[i]=sum/int(ratio);}return true;
 }
};
struct ESPAudioStack {
 void *tx_handle_=this;Ring ring,reference_ring;Ring *speaker_buffer_=&ring,*aec_ref_ring_buffer_=&reference_ring;
 int16_t saved[4]{};int16_t *direct_aec_ref_=saved;bool direct_aec_ref_valid_=false;
 std::atomic<uint32_t> tx_owner_pending_{0},tx_playback_generation_{0};
 std::atomic<bool> has_i2s_error_{false},audio_stack_running_{true};
 void set_i2s_error_(bool error){has_i2s_error_=error;}
 void notify_speaker_writers_(){}
 Converter play_ref_rate_converter_;std::vector<int16_t> wire;bool write_ok=true,format_ok=true;
 void fail_audio_session_(const char*){has_i2s_error_=true;audio_stack_running_=false;}
 void process_tx_path_(AudioTaskCtx&);void process_tx_clock_only_(AudioTaskCtx&);
 void fill_mono_aec_reference_(AudioTaskCtx&);
 bool format_tx_frame_(AudioTaskCtx &ctx,void **data,size_t *n){*data=ctx.spk_buffer;*n=ctx.speaker_frame_bytes;return format_ok;}
 bool write_tx_dma_blocks_(AudioTaskCtx&,void *data,size_t n,size_t){
  if(!write_ok)return false;auto *p=static_cast<int16_t*>(data);
  if(p)wire.assign(p,p+n/2);else wire.assign(n/2,0);return true;
 }
};
"""
    if policy == "ring_buffer":
        code = code.replace("#define USE_ESP_AUDIO_STACK_PREVIOUS_FRAME_REF", "#define USE_ESP_AUDIO_STACK_RING_REF")
    # New helper is optional in the pre-fix source so the RED is behavioral.
    signature = ("void ESPAudioStack::save_tx_reference_(" if "void ESPAudioStack::save_tx_reference_(" in pipeline
                 else "void ESPAudioStack::save_previous_tx_reference_(")
    if signature in pipeline:
        code = code.replace(
            " void process_tx_path_",
            " void "+signature.split("::")[1].split("(")[0]+"(AudioTaskCtx&,const int16_t*);\n void process_tx_path_",
        )
        code += method(pipeline, signature) + "\n"
    for signature in (
        "void ESPAudioStack::process_tx_path_(",
        "void ESPAudioStack::process_tx_clock_only_(",
        "void ESPAudioStack::fill_mono_aec_reference_(",
    ):
        code += method(pipeline, signature) + "\n"
    code += f"\nint main(){{ ESPAudioStack s;AudioTaskCtx c;s.play_ref_rate_converter_.ratio={ratio};c.bus_frame_size=4*{ratio};c.speaker_frame_bytes=8*{ratio};\n"
    code += r"""
 int16_t speaker[12]{},clock[12]{},reference[4]{};c.spk_buffer=speaker;c.tx_clock_buffer=clock;c.spk_ref_buffer=reference;
 s.ring.pending.assign(c.bus_frame_size,1200);s.process_tx_path_(c);s.fill_mono_aec_reference_(c);
 for(auto v:reference)assert(v==1200);
 s.ring.pending.assign(c.bus_frame_size/2,600);s.process_tx_path_(c);s.fill_mono_aec_reference_(c);
 assert(reference[0]==600&&reference[1]==600&&reference[2]==0&&reference[3]==0);
 // Underrun and clock-only periods must advance the converter, not replay old speech.
 for(int i=0;i<4;i++){s.process_tx_path_(c);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==0);}
 for(int i=0;i<3;i++){s.process_tx_clock_only_(c);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==0);}
 assert(s.play_ref_rate_converter_.calls==9);
 // Post-volume reference is saved once, only after successful TX admission.
 c.hot_output_volume_q31=1<<30;s.ring.pending.assign(c.bus_frame_size,1000);
 s.process_tx_path_(c);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==500);
 assert(s.tx_owner_pending_==0);
 s.write_ok=false;s.ring.pending.assign(c.bus_frame_size,2000);s.process_tx_path_(c);
 assert(s.tx_owner_pending_==0);
 assert(!s.direct_aec_ref_valid_);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==0);
 s.write_ok=true;s.format_ok=false;s.ring.pending.assign(c.bus_frame_size,2000);s.process_tx_path_(c);
 assert(s.tx_owner_pending_==0&&s.has_i2s_error_&&!s.audio_stack_running_);
 assert(!s.direct_aec_ref_valid_);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==0);
}
"""
    if policy == "ring_buffer":
        code = code.replace("assert(!s.direct_aec_ref_valid_);s.fill_mono_aec_reference_(c);for(auto v:reference)assert(v==0);",
                            "assert(s.reference_ring.available()==0&&\"failed TX must not publish new reference\");")
    run_cpp(tmp_path, code)


@pytest.mark.parametrize("reference_right", [False, True])
@pytest.mark.parametrize("stereo_slot_mode", [False, True])
def test_raw_stereo_reference_selects_same_microphone_as_processing(
    tmp_path, reference_right, stereo_slot_mode
):
    pipeline = (COMPONENT / "audio_pipeline.cpp").read_text()
    capture = (COMPONENT / "audio_capture.cpp").read_text()
    has_layout = "ctx.rx_layout" in capture
    code = (
        r"""
#include <cassert>
#include <cstdint>
#include <vector>
#include <atomic>
#define USE_ESP_AUDIO_STACK_STEREO_REF
#define ESP_LOGE(...) ((void)0)
enum class CapturePoint {RAW_MIC};
using namespace esphome::esp_audio_stack;
struct AudioTaskCtx {
 bool rx_slot_mode_stereo=false,use_stereo_aec_ref=true,ref_channel_right=false;
 int16_t *rx_buffer=nullptr,*mic_buffer=nullptr,*spk_ref_buffer=nullptr;
 size_t bus_frame_size=3,input_frame_size=3;uint8_t i2s_bps=2;
"""
        + (" AudioRxLayout rx_layout;\n" if has_layout else "")
        + r"""
};
struct Converter {
 bool process_multi(const int16_t *in,size_t n,uint8_t stride,const uint8_t *slots,int16_t*,int16_t *mic,int16_t *ref,uint8_t){
 for(size_t i=0;i<n;i++){mic[i]=in[i*stride+slots[0]];ref[i]=in[i*stride+slots[1]];}return true;
 }
 bool process_multi_32(const int32_t*,size_t,uint8_t,const uint8_t*,int16_t*,int16_t*,int16_t*,uint8_t){assert(false);return false;}
};
struct ESPAudioStack {
 bool mic_channel_right_=false;uint32_t sample_rate_=48000;Converter rx_rate_converter_;std::vector<int16_t> selected;
 void fail_audio_session_(const char*){assert(false);}
 bool process_rx_stereo_ref_(AudioTaskCtx&);void capture_raw_audio_(const AudioTaskCtx&);
 void capture_audio_(CapturePoint,const void *data,size_t n,uint32_t,uint8_t,uint8_t channels,uint8_t stride,uint8_t first,uint8_t){
  assert(channels==1);auto *pcm=static_cast<const int16_t*>(data);
  for(size_t i=0;i<n;i++)selected.push_back(pcm[i*stride+first]);
 }
};
"""
    )
    code = '#include "audio_slot_layout.h"\n' + code
    code += method(capture, "void ESPAudioStack::capture_raw_audio_(") + "\n"
    code += method(pipeline, "bool ESPAudioStack::process_rx_stereo_ref_(") + "\n"
    code += f"\nint main(){{ESPAudioStack s;AudioTaskCtx c;c.ref_channel_right={str(reference_right).lower()};c.rx_slot_mode_stereo={str(stereo_slot_mode).lower()};\n"
    if has_layout:
        code += "c.rx_layout=AudioRxLayout::standard(c.rx_slot_mode_stereo,false,c.use_stereo_aec_ref,c.ref_channel_right,0,-1);\n"
    code += r"""
 int16_t pcm[]={101,901,102,902,103,903},mic[3]{},ref[3]{};c.rx_buffer=pcm;c.mic_buffer=mic;c.spk_ref_buffer=ref;
 assert(s.process_rx_stereo_ref_(c));s.capture_raw_audio_(c);
 assert((s.selected==std::vector<int16_t>(mic,mic+3)) && "diagnostic raw mic must use processing channel map");
 assert((s.selected==std::vector<int16_t>(c.ref_channel_right?std::initializer_list<int16_t>{101,102,103}:std::initializer_list<int16_t>{901,902,903})));
}
"""
    run_cpp(tmp_path, code, "-I" + str(COMPONENT))


def test_failed_rx_read_cannot_redispatch_prior_frame(tmp_path):
    source = (COMPONENT / "audio_pipeline.cpp").read_text()
    code = (
        r"""
#include <cassert>
#include <cstdint>
struct AudioTaskCtx {int16_t storage[4]{},*output_buffer=storage,*processor_input=storage,*mic_buffer=storage;bool mic_running=true;uint32_t ratio=1;int64_t rx_capture_time_us=0,output_capture_time_us=123456;};
struct ESPAudioStack {
 void *rx_handle_=this;
 bool read_rx_frame_(AudioTaskCtx&,const char*){return false;}
 bool convert_rx_frame_(AudioTaskCtx&){assert(false);return true;}
 void apply_input_conditioning_(AudioTaskCtx&){assert(false);}
 void process_rx_path_(AudioTaskCtx&);bool can_dispatch_mic_frame_(const AudioTaskCtx&)const;
};
"""
        + method(source, "void ESPAudioStack::process_rx_path_(")
        + "\n"
        + method(source, "bool ESPAudioStack::can_dispatch_mic_frame_(")
        + r"""
int main(){ESPAudioStack s;AudioTaskCtx c;assert(s.can_dispatch_mic_frame_(c));s.process_rx_path_(c);
 assert(!s.can_dispatch_mic_frame_(c)&&c.processor_input==nullptr&&c.output_capture_time_us==0);}
"""
    )
    run_cpp(tmp_path, code)


def test_raw_layout_keeps_packed_tdm_and_std_microphone_identity(tmp_path):
    code = r"""
#include <cassert>
#include "audio_slot_layout.h"
using namespace esphome::esp_audio_stack;
int main(){
 auto mono=AudioRxLayout::standard(false,true,false,false,0,-1);
 assert(mono.stride==1&&mono.mic_slots[0]==0&&mono.mic_channels==1);
 auto std=AudioRxLayout::standard(true,false,false,false,1,0);
 assert(std.stride==2&&std.mic_slots[0]==1&&std.mic_slots[1]==0&&std.mic_channels==2);
 auto tdm=AudioRxLayout::tdm(AudioSlotLayout{0x8d},3,0,true,2);
 assert(tdm.stride==4&&tdm.mic_slots[0]==2&&tdm.mic_slots[1]==0&&tdm.reference_slot==1&&tdm.mic_channels==2);
 auto packed=AudioRxLayout::tdm(AudioSlotLayout{5},2,-1,true,0);
 assert(packed.stride==2&&packed.mic_slots[0]==1&&packed.reference_slot==0&&packed.mic_channels==1);
}
"""
    run_cpp(tmp_path, code, "-I" + str(COMPONENT))
