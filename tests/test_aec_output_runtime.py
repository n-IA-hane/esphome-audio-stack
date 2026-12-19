"""Run the standalone processor and the publication boundary with a controlled DSP."""

from pathlib import Path
import subprocess

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / "esphome/components"


def test_reused_aec_output_is_complete_after_each_dsp_result_and_mode_change(tmp_path):
    headers = {
        "esphome/core/automation.h": """
#pragma once
#include <string>
namespace esphome {
template<typename... Ts> struct Action { virtual void play(const Ts &...x)=0; };
template<typename T> struct Parented { T *parent_; };
struct Mode { template<typename... Ts> std::string value(const Ts &...) { return {}; } };
}
#define TEMPLATABLE_VALUE(type, name) Mode name##_;
""",
        "esphome/core/component.h": """
#pragma once
namespace esphome {
namespace setup_priority { constexpr float PROCESSOR=200; }
struct Component {
 virtual void setup()=0; virtual void dump_config()=0;
 virtual float get_setup_priority() const=0;
 void mark_failed() { failed=true; }
 bool failed=false;
};
}
""",
        "esphome/core/log.h": """
#define ESP_LOGCONFIG(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGD(...) ((void)0)
""",
        "freertos/FreeRTOS.h": """
#pragma once
using TickType_t=unsigned;
constexpr TickType_t portMAX_DELAY=~0u;
constexpr int pdTRUE=1;
""",
        "freertos/semphr.h": """
#pragma once
using SemaphoreHandle_t=int *;
inline bool busy=false;
inline int mutex=0;
inline int *xSemaphoreCreateMutex(){return &mutex;}
inline void vSemaphoreDelete(int*){}
inline bool xSemaphoreTake(int*, unsigned){return !busy;}
inline void xSemaphoreGive(int*){}
""",
        "esp_heap_caps.h": """
#include <cstdlib>
constexpr unsigned MALLOC_CAP_INTERNAL=1, MALLOC_CAP_DMA=2, MALLOC_CAP_8BIT=4;
inline size_t heap_caps_get_largest_free_block(unsigned){return 512*1024;}
inline void *heap_caps_aligned_alloc(size_t align, size_t n, unsigned){return std::aligned_alloc(align,n);}
inline void heap_caps_free(void *p){std::free(p);}
""",
    }
    for path, contents in headers.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)
    pipeline = (COMPONENTS / "esp_audio_stack/audio_pipeline.cpp").read_text()
    program = tmp_path / "aec.cpp"
    program.write_text(r"""
#include <cassert>
#include <array>
#include "esp_aec/esp_aec.cpp"
size_t returned_bytes;
int frames=512;
int calls=0;
int creates=0;
int expected_length=4;
afe_aec_handle_t *afe_aec_create(const char *layout,int filter_length,afe_type_t,afe_mode_t) {
  ++creates;
  assert(std::strcmp(layout,"MR")==0 && filter_length==expected_length);
  return new int(frames);
}
int afe_aec_get_chunksize(afe_aec_handle_t *h) {return *static_cast<int *>(h);}
void afe_aec_destroy(afe_aec_handle_t *h){delete static_cast<int *>(h);}
size_t afe_aec_process(afe_aec_handle_t *h, const int16_t *input,int16_t *out) {
  ++calls;
  const auto size=afe_aec_get_chunksize(h);
  for(int i=0;i<size;++i) assert(input[2*i]==1234 && input[2*i+1]==-987);
  // Only the reported bytes are written. A bad count must not expose the prior frame.
  std::memset(out,0x33,std::min(returned_bytes,size*sizeof(int16_t)));
  return returned_bytes;
}
struct AudioTaskCtx {
 const int16_t *processor_input;
 int16_t *spk_ref_buffer,*aec_output,*output_buffer=nullptr,*mic_buffer=nullptr,*processor_mic_buffer=nullptr;
 bool processor_planar_input=false;
 uint8_t processor_mic_channels=1;
 size_t output_frame_size=0,output_frame_bytes=0,current_output_frame_size=0,current_output_frame_bytes=0;
};
struct ESPAudioStack {
 esphome::esp_audio_stack::AudioProcessor *processor_;
 void run_processor_(AudioTaskCtx&);
};
""" + method(pipeline, "void ESPAudioStack::run_processor_(") + r"""
void check_filter_lengths() {
  for (int length : {6,1,3,5,7,2,4,8}) {
    expected_length=length;
    const bool valid=length==2 || length==4 || length==8;
    for (int mode : {0,1,5,6}) {
      esphome::esp_aec::EspAec processor;
      processor.set_mode(mode);
      processor.set_filter_length(length);
      const int before=creates;
      processor.setup();
      assert(processor.is_initialized()==valid && processor.failed==!valid);
      assert(creates==before+int(valid));
    }

    // Both VoIP modes use a different backend. A rejected switch to SR
    // or FD must leave the live VoIP handle, frame size and revision intact.
    frames=256;
    esphome::esp_aec::EspAec processor;
    processor.set_mode(3);
    processor.set_filter_length(length);
    processor.setup();
    assert(processor.is_initialized() && processor.reconfigure(1,1));
    const int before=creates;
    frames=512;
    for (int type : {0,2}) {
      for (int cost : {0,1}) {
        assert(processor.reconfigure(type,cost)==valid);
        if (!valid) {
          assert(creates==before && processor.is_initialized() && processor.get_mode()==4);
          assert(processor.frame_spec().input_samples==256 && processor.frame_spec_revision()==0);
        }
      }
    }
  }
  expected_length=4;
}

int main() {
 check_filter_lengths();
 esphome::esp_aec::EspAec processor;
 processor.setup();
 assert(!processor.failed && processor.is_initialized());
 ESPAudioStack stack{&processor};
 alignas(16) std::array<int16_t,512> mic,reference,output;
 mic.fill(1234); reference.fill(-987);
 AudioTaskCtx ctx{mic.data(),reference.data(),output.data()};
 for(int length : {512,256}) {
   if(length==256) {frames=256;assert(processor.reconfigure(1,0));}
   assert(processor.frame_spec().output_samples==size_t(length));
   ctx.output_frame_size=length;
   ctx.output_frame_bytes=length*sizeof(int16_t);
   for(size_t result : {size_t(0),size_t(1),size_t(length),ctx.output_frame_bytes+2}) {
     output.fill(0x4242);
     returned_bytes=ctx.output_frame_bytes;
     stack.run_processor_(ctx);
     assert(ctx.output_buffer==output.data() && ctx.current_output_frame_bytes==ctx.output_frame_bytes);
     for(int i=0;i<length;++i) assert(output[i]==0x3333);
     returned_bytes=result;
     stack.run_processor_(ctx);
     assert(ctx.current_output_frame_size==size_t(length));
     for(int i=0;i<length;++i) assert(ctx.output_buffer[i]==0 && "incomplete DSP frame leaked");
     for(int i=length;i<512;++i) assert(output[i]==0x4242);
     assert(!processor.process(mic.data(),reference.data(),output.data(),1));
     for(int i=0;i<length;++i) assert(output[i]==0);
   }
   returned_bytes=ctx.output_frame_bytes;
   assert(processor.process(mic.data(),reference.data(),output.data(),1));
   busy=true;
   const int previous=calls;
   stack.run_processor_(ctx);
   assert(calls==previous);
   for(int i=0;i<length;++i) assert(ctx.output_buffer[i]==0);
   busy=false;
 }
}
""")
    executable = tmp_path / "aec"
    subprocess.run(["g++", "-std=c++20", "-O1", "-DUSE_ESP32", "-DCLANG_TIDY",
                    "-fsanitize=address,undefined", "-I", str(tmp_path), "-I", str(COMPONENTS),
                    str(program), "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True, timeout=10)
