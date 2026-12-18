"""Exercise the microphone callback boundary and the real AFE producer."""

from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from test_volume_reference_runtime import method
from test_wake_filter import DSP, write_dsp_headers

AFE = DSP.parent / "esp_afe"


@pytest.mark.parametrize("kind", ["dual", "mono", "self", "duplicate"])
def test_afe_wake_microphone_requires_two_independent_inputs(tmp_path, kind):
    root = DSP.parents[2]
    source = (root / "examples/06-dual-mic-afe-bss.yaml").read_text()
    doc = yaml.safe_load(
        source.replace("!secret wifi_ssid", "fixture-network").replace(
            "!secret wifi_password", "fixture-password"
        )
    )
    doc["external_components"][0]["source"] = str(DSP.parent)
    doc["esphome"]["build_path"] = str(tmp_path / "build")
    doc["voice_assistant"] = {"microphone": "processed_mic"}
    wake = {
        "id": "listener",
        "platform": "esp_audio_stack",
        "wake_channels": {"source": "listener" if kind == "self" else "processed_mic"},
    }
    doc["microphone"].append(wake)
    if kind == "duplicate":
        doc["microphone"].append({**wake, "id": "duplicate"})
    if kind == "mono":
        doc["esp_afe"].update(mic_num=1, se_enabled=False, output_prebuffer_frames=0)
        doc["esp_audio_stack"]["mic_mix"] = "average"
    config = tmp_path / "test.yaml"
    config.write_text(yaml.safe_dump(doc, sort_keys=False))
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "config", str(config)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if kind != "dual":
        error = {
            "mono": "dual esp_afe",
            "self": "ordinary microphone",
            "duplicate": "Only one wake_channels",
        }[kind]
        assert result.returncode and error in result.stdout + result.stderr
        return
    assert result.returncode == 0, result.stdout + result.stderr
    ordinary, listener = yaml.safe_load(result.stdout)["microphone"]
    assert ordinary["min_channels"] == ordinary["max_channels"] == 1
    assert listener["min_channels"] == listener["max_channels"] == 3


def run_mux(tmp_path: Path, program: str):
    source = tmp_path / "mux.cpp"
    source.write_text(program)
    (tmp_path / "esp_heap_caps.h").write_text("""
#include <cstdlib>
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;
bool fail_allocation = false;
inline void *heap_caps_malloc(size_t n,int){return fail_allocation ? nullptr : std::malloc(n);}
inline void heap_caps_free(void *p){std::free(p);}
""")
    exe = tmp_path / "mux"
    subprocess.run(
        [
            "g++", "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-I", str(tmp_path), "-I", str(DSP), str(source), "-o", str(exe),
        ],
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def test_paired_512_sample_output_and_mute(tmp_path):
    write_dsp_headers(tmp_path, "ESP32S3")
    cpp = (DSP / "microphone/esp_audio_stack_microphone.cpp").read_text()
    pipeline = (DSP / "audio_pipeline.cpp").read_text()
    methods = (
        method(pipeline, "void ESPAudioStack::dispatch_mic_callbacks_(")
        + method(cpp, "void ESPAudioStackMicrophone::publish_wake_pair(")
        + method(cpp, "void ESPAudioStackMicrophone::on_audio_data_(")
    )
    run_mux(tmp_path, r"""
#define USE_ESP_AUDIO_STACK_WAKE_PAIR
#define USE_ESP_AUDIO_STACK_WAKE_CHANNELS
#define LOG_W_THROTTLED(...)
#include <cassert>
#include <climits>
#include <span>
#include <vector>
#include "wake_filter.h"
#include "wake_channels.h"
#include "audio_buffer_requirements.h"
using namespace esphome;
using namespace esphome::esp_audio_stack;
namespace esphome::microphone {constexpr int STATE_RUNNING=1;}
struct ESPAudioStackMicrophone : microphone::Microphone {
 int state_=1, audio_stream_info_=2, callbacks=0;
 bool multichannel_=true, mute_after_first=false;
 std::vector<uint8_t> audio_buffer_=std::vector<uint8_t>(1024);
 WakeChannels *wake_channels_=nullptr;
 microphone::Microphone *wake_source_=nullptr;
 int16_t observed[1536]{};
 int64_t timestamps[2]{};
 void publish_wake_pair(const int16_t*,const int16_t*,int64_t);
 void on_audio_data_(const uint8_t*,size_t,int64_t);
 void publish_audio_(std::span<uint8_t> data,int channels,int64_t stamp){
   assert(callbacks<2 && data.size()==size_t(channels)*512);
   timestamps[callbacks]=stamp;
   std::memcpy(observed+callbacks*channels*256,data.data(),data.size());
   ++callbacks;
   if(mute_after_first) wake_source_->muted=true;
 }
};
struct AudioTaskCtx {
 int16_t *mic_buffer, *processor_mic_buffer, *spk_ref_buffer, *output_buffer, *aec_output;
 size_t input_frame_size=512,current_output_frame_size=512,current_output_frame_bytes=1024;
 bool mic_running=true, use_tdm_ref=true, processor_ready=true;
 int32_t input_gain_q31=INT32_MAX,mic_gain_q31=INT32_MAX,mic_gain_boost_q16=65536;
 int64_t output_capture_time_us=123456;
};
struct ESPAudioStack {
 WakeFilter *wake_filter_=nullptr;
 void *wake_channels_mic_=nullptr;
 size_t mic_callback_count_=2;
 struct Slot {void (*fn)(void*,const uint8_t*,size_t,int64_t); void *ctx;} mic_callbacks_[2]{};
 float gain=12.f;
 float get_hardware_gain(bool ref)const{return ref?37.5f:gain;}
 void dispatch_mic_callbacks_(const AudioTaskCtx&);
};
""" + methods + r"""
struct Ordinary {
 int calls=0;
 AudioTaskCtx *ctx;
 static void receive(void *token,const uint8_t *data,size_t bytes,int64_t stamp){
   auto *self=static_cast<Ordinary*>(token);
   assert(bytes==self->ctx->current_output_frame_bytes);
   assert(data==reinterpret_cast<const uint8_t*>(self->ctx->output_buffer));
   assert(stamp==self->ctx->output_capture_time_us);
   ++self->calls;
 }
};
int main(){
 ESPAudioStackMicrophone listener;
 microphone::Microphone original;
 listener.wake_source_=&original;
 int16_t a[512],b[512],ref[512],ordinary[512];
 for(int i=0;i<512;++i){a[i]=int16_t(i*193%9001);b[i]=int16_t(i*157%783);ref[i]=2000;ordinary[i]=i-480;}
 AudioTaskCtx ctx{a,b,ref,ordinary,ordinary};
 Ordinary other{0,&ctx};
 ESPAudioStack stack;
 WakeFilter filter,reference;
 float weights[208]{};weights[48]=0.5f;
 filter.configure(&listener,&original,weights,12.f,37.5f);
 reference.configure(&listener,&original,weights,12.f,37.5f);
 stack.wake_filter_=&filter;
 stack.mic_callbacks_[0]={[](void *m,const uint8_t *d,size_t n,int64_t t){
   static_cast<ESPAudioStackMicrophone*>(m)->on_audio_data_(d,n,t);},&listener};
 stack.mic_callbacks_[1]={Ordinary::receive,&other};
 auto dispatch=[&](int expected){
   listener.callbacks=0;
   const int before=other.calls;
   stack.dispatch_mic_callbacks_(ctx);
   assert(other.calls==before+1 && listener.callbacks==expected);
   for(int i=0;i<512;++i)assert(ordinary[i]==i-480);
 };
 assert(!reference.process(a,b,ref,256,ordinary));
 const auto *filtered=reference.process(a+256,b+256,ref+256,256,ordinary+256);
 assert(filtered && std::memcmp(filtered,ordinary+256,512));
 dispatch(2);
 assert(listener.timestamps[0]==123456 && listener.timestamps[1]==139456);
 for(int i=0;i<512;++i){
   assert(listener.observed[2*i]==(i<256?ordinary[i]:filtered[i-256]));
   assert(listener.observed[2*i+1]==ordinary[i]);
 }
 original.muted=true;dispatch(0);original.muted=false;
 listener.muted=true;dispatch(0);listener.muted=false;
 ctx.input_gain_q31=0;dispatch(0);ctx.input_gain_q31=INT32_MAX;
 ctx.output_buffer=a;dispatch(0);ctx.output_buffer=ordinary;
 ctx.output_capture_time_us=0;
 stack.gain=9;dispatch(2);stack.gain=12;
 assert(listener.timestamps[0]==0 && listener.timestamps[1]==0);
 for(int i=0;i<1024;++i)assert(listener.observed[i]==ordinary[i/2]);
 listener.mute_after_first=true;dispatch(1);listener.mute_after_first=false;original.muted=false;
 dispatch(2);
 for(int i=0;i<512;++i)assert(listener.observed[i]==ordinary[i/2]);
 std::fill_n(ref,512,0);
 for(int i=0;i<11;++i)dispatch(2);
 dispatch(2);
 for(int i=0;i<1024;++i)assert(listener.observed[i]==ordinary[i/2]);
 ctx.current_output_frame_size=511;dispatch(0);
 ctx.current_output_frame_size=ctx.input_frame_size=256;ctx.current_output_frame_bytes=512;
 dispatch(1);
 WakeChannels channels;
 listener.multichannel_=false;listener.wake_channels_=&channels;listener.audio_stream_info_=3;
 stack.wake_filter_=nullptr;stack.wake_channels_mic_=&listener;
 dispatch(1);
 for(int i=0;i<768;++i)assert(listener.observed[i]==ordinary[i/3]);
 original.muted=true;dispatch(0);original.muted=false;
 listener.muted=true;dispatch(0);listener.muted=false;
 ctx.processor_ready=false;dispatch(0);ctx.processor_ready=true;
 ctx.mic_gain_q31=0;dispatch(0);ctx.mic_gain_q31=INT32_MAX;
 ctx.output_buffer=a;dispatch(0);
}
""")


def test_afe_fetch_wrap_partial_delivery_and_mono_fallback(tmp_path):
    (tmp_path / "esphome/core").mkdir(parents=True)
    (tmp_path / "esphome/core/defines.h").write_text("#define USE_ESP_AUDIO_STACK_WAKE_CHANNELS\n")
    cpp = (AFE / "afe_stream.cpp").read_text()
    methods = method(cpp, "void EspAfe::manager_result_cb_(") + method(
        cpp, "esp_gmf_err_io_t EspAfe::gmf_output_release_("
    )
    run_mux(tmp_path, r"""
#include <algorithm>
#include <atomic>
#include <cassert>
#include "wake_channels.h"
using namespace esphome::esp_audio_stack;
int warnings=0,active=0;
#define ESP_LOGI(...) ++active
#define ESP_LOGW(...) ++warnings
using esp_gmf_err_io_t=int;
constexpr int ESP_FAIL=-1,ESP_GMF_IO_OK=0,ESP_GMF_IO_FAIL=-1,VAD_SPEECH=1;
constexpr bool ESP_AFE_DIAGNOSTIC_COUNTERS=true;
struct esp_gmf_payload_t {uint8_t *buf;uint32_t buf_length,valid_size;};
struct afe_fetch_result_t {
 int16_t *data;int data_size;int16_t *raw_data;int raw_data_channels,trigger_channel_id;
 int ret_value=0,vad_state=1;
};
void diag_add(unsigned &counter,unsigned n=1){counter+=n;}
void update_peak_atomic(unsigned &peak,unsigned n){peak=std::max(peak,n);}
struct Ring {
 uint8_t bytes[1280]{};
 size_t used=0;
 size_t free()const{return sizeof(bytes)-used;}
 size_t available()const{return used;}
 size_t write_without_replacement(const void *src,size_t n,int,bool){
   if(n>free())return 0;
   std::memcpy(bytes+used,src,n);used+=n;return n;
 }
 size_t read(void *dst,size_t n,int){
   assert(n<=used);
   std::memcpy(dst,bytes,n);used-=n;std::memmove(bytes,bytes+n,used);return n;
 }
};
struct EspAfe {
 std::atomic<bool> drain_request_{false},vad_enabled_{true},voice_present_{false};
 std::atomic<unsigned> fetch_queue_frames_{0};
 unsigned fetch_ok_=0,fetch_queue_peak_=0,fetch_timeout_=0,output_ring_drop_=0;
 bool wake_layout_logged_=false,wake_layout_warned_=false;
 struct Config {bool se_init=true,output_playback_channel=false;} cfg,*afe_config_=&cfg;
 bool accepting_processing_()const{return true;}
 int fetch_chunksize_=256;
 Ring ring,*fetch_output_ring_=&ring;
 WakeChannels channels,*wake_channels_=&channels;
 void update_fetch_ring_free_pct_(){}
 static void manager_result_cb_(afe_fetch_result_t*,void*);
 int gmf_output_release_(esp_gmf_payload_t*,int,const afe_fetch_result_t*);
};
""" + methods + r"""
int main(){
 EspAfe afe;
 auto &mux=afe.channels;
 mux.prepare(sizeof(afe.ring.bytes));
 auto submit=[&](int base,int n,int trigger,int num=3){
   int16_t normal[512],raw[1536];
   for(int i=0;i<n;++i){
     for(int j=0;j<3;++j)raw[3*i+j]=10000*j+base+i;
     normal[i]=raw[3*i+(trigger==2 ? 2 : 1)];
   }
   afe_fetch_result_t result{normal,n*2,raw,num,trigger};
   EspAfe::manager_result_cb_(&result,&afe);
   std::fill_n(raw,3*n,-1);
 };
 auto receive=[&](int base,int trigger,int valid_from=0){
   int16_t out[256];
   mux.begin_frame();
   assert(mux.read(afe.ring,out,sizeof(out))==sizeof(out));
   for(int i=0;i<256;++i){assert(out[i]==base+i+trigger*10000);out[i]=-out[i];}
   auto &frame=mux.finish(reinterpret_cast<const uint8_t*>(out),256);
   assert(frame.size()==1536);
   for(int i=0;i<256;++i){
     int16_t samples[3];
     std::memcpy(samples,frame.data()+6*i,6);
     assert(samples[0]==out[i]);
     assert(samples[1]==(i<valid_from?out[i]:base+i));
     assert(samples[2]==(i<valid_from?out[i]:base+i+(trigger==2?10000:20000)));
   }
 };
 submit(0,512,2);submit(512,256,1);
 assert(afe.output_ring_drop_==1 && afe.ring.available()==1024);
 receive(0,2);submit(512,256,1);receive(256,2);receive(512,1);
 assert(warnings==0 && active==1);
 submit(768,128,2,2);submit(896,128,2);receive(768,2,128);
 afe.cfg.output_playback_channel=true;submit(1024,256,2);receive(1024,2,256);
 afe.cfg.output_playback_channel=false;
 assert(warnings==1);
 submit(0,128,2);afe.ring.used=0;mux.reset();
 submit(1200,256,1);receive(1200,1);
 afe.drain_request_=true;submit(0,256,2);assert(!afe.ring.available());afe.drain_request_=false;
 int16_t silence[256]{};
 mux.begin_frame();
 auto &empty=mux.finish(reinterpret_cast<const uint8_t*>(silence),256);
 for(auto x:empty)assert(x==0);
 fail_allocation=true;
 mux.prepare(sizeof(afe.ring.bytes)*2);
 assert(!mux.available());
 submit(0,256,1);receive(0,1,256);
 assert(warnings==1);
}
""")
