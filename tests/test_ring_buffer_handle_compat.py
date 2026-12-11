"""Compile the installed ESPHome RingBuffer and our allocator together.

Only FreeRTOS, heap placement and platform logging use host adapters.
"""
from importlib.metadata import distribution
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_ring_buffer_handle_ownership(tmp_path: Path) -> None:
    compiler = shutil.which("g++")
    assert compiler is not None, "C++ runtime tests require g++"
    include = tmp_path / "include"
    source_root = Path(distribution("esphome").locate_file(""))
    native = source_root / "esphome/components/ring_buffer/ring_buffer.cpp"
    assert native.is_file() and native.with_suffix(".h").is_file()
    files = {
        "esp_heap_caps.h": r"""
#pragma once
#include <cassert>
#include <cstdlib>
#include <cstddef>
#include <cstdint>
inline constexpr unsigned MALLOC_CAP_8BIT=1, MALLOC_CAP_INTERNAL=2, MALLOC_CAP_SPIRAM=4;
inline int allocated=0, freed=0, deleted=0;
inline int fail_allocate=0, fail_create=0;
inline unsigned last_caps=0;
inline void *heap_caps_malloc(size_t n, unsigned caps) {
  last_caps=caps;
  if (fail_allocate) { --fail_allocate; return nullptr; }
  ++allocated; return std::malloc(n);
}
inline void heap_caps_free(void *p) { if (p) {++freed; std::free(p);} }
""",
        "esp_memory_utils.h": "#pragma once\ninline bool esp_ptr_internal(const void *) { return true; }\n",
        "freertos/FreeRTOS.h": r"""
#pragma once
#include <cstddef>
#include <cstdint>
using TickType_t=uint32_t; using UBaseType_t=unsigned; using BaseType_t=int;
inline constexpr int pdPASS=1;
""",
        "freertos/ringbuf.h": r"""
#pragma once
#include "FreeRTOS.h"
#include "esp_heap_caps.h"
#include <algorithm>
#include <cstring>
enum RingbufferType_t {RINGBUF_TYPE_BYTEBUF,RINGBUF_TYPE_NOSPLIT};
struct StaticRingbuffer_t {bool live=false; uint8_t *storage=nullptr; size_t capacity=0, used=0;};
using RingbufHandle_t=StaticRingbuffer_t *;
inline RingbufHandle_t xRingbufferCreateStatic(size_t n, RingbufferType_t, uint8_t *storage, StaticRingbuffer_t *s) {
  if (fail_create) {--fail_create;return nullptr;}
  assert(!s->live);
  *s={true,storage,n,0};return s;
}
inline void vRingbufferDelete(RingbufHandle_t h) {
  assert(h && static_cast<StaticRingbuffer_t *>(h)->live);
  static_cast<StaticRingbuffer_t *>(h)->live=false;++deleted;
}
inline void *xRingbufferReceiveUpTo(RingbufHandle_t h,size_t *n,TickType_t,size_t max) {
  assert(h->live);
  *n=std::min(h->used,max);
  h->used-=*n;
  return *n?h->storage:nullptr;
}
inline void *xRingbufferReceive(RingbufHandle_t h,size_t *n,TickType_t ticks) {
  return xRingbufferReceiveUpTo(h,n,ticks,h->capacity);
}
inline void vRingbufferReturnItem(RingbufHandle_t h,void *item) {assert(h->live && item==h->storage);}
inline size_t xRingbufferGetCurFreeSize(RingbufHandle_t h) {assert(h->live);return h->capacity-h->used;}
inline bool xRingbufferSend(RingbufHandle_t h,const void *data,size_t n,TickType_t) {
  if(n>xRingbufferGetCurFreeSize(h))return false;
  std::memcpy(h->storage+h->used,data,n);
  h->used+=n;
  return true;
}
inline void vRingbufferGetInfo(RingbufHandle_t h,void *,void *,void *,void *,unsigned *n) {
  assert(h->live);*n=h->used;
}
""",
        "esphome/core/helpers.h": r"""
#pragma once
#include "esp_heap_caps.h"
#include <memory>
namespace esphome {
using std::make_unique;
template<typename T> struct RAMAllocator {
  enum { NONE, PREFER_INTERNAL };
  RAMAllocator(unsigned=NONE){}
  T *allocate(size_t n){return static_cast<T *>(heap_caps_malloc(n*sizeof(T),0));}
  void deallocate(T *p,size_t){heap_caps_free(p);}
};
}
""",
        "esphome/core/log.h": r"""
#pragma once
#define ESPHOME_LOG_TAG(tag, value) static const char *tag=value
#define ESP_LOGD(...) ((void)0)
""",
    }
    for name, contents in files.items():
        path = include / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    program = tmp_path / "main.cpp"
    program.write_text(r"""
#include "audio_core_ring_buffer_caps.h"
namespace esphome::esp_audio_stack {
void log_config(const char *,const char *,...) {}
void log_info(const char *,const char *,...) {}
void log_warn(const char *,const char *,...) {}
void log_error(const char *,const char *,...) {}
}
using namespace esphome::esp_audio_stack;
int main() {
  {CapsRingBuffer empty;}
  assert(allocated==0 && freed==0 && deleted==0);
  {
    CapsRingBuffer rb;
    assert(rb.install(32,MALLOC_CAP_8BIT));
    assert(rb.probe_storage()!=nullptr);
  }
  assert(allocated==1 && freed==1 && deleted==1);
  {
    CapsRingBuffer rb;fail_allocate=true;
    assert(!rb.install(32,MALLOC_CAP_8BIT));
    assert(rb.probe_storage()==nullptr);
  }
  assert(allocated==1 && freed==1 && deleted==1);
  {
    CapsRingBuffer rb;fail_create=true;
    assert(!rb.install(32,MALLOC_CAP_8BIT));
    assert(rb.probe_storage()==nullptr);
  }
  assert(allocated==2 && freed==2 && deleted==1);
  for (int i=0;i<100;++i) {
    auto rb=std::make_unique<CapsRingBuffer>();
    assert(rb->install(32,MALLOC_CAP_8BIT));
  }
  assert(allocated==102 && freed==102 && deleted==101);
  for(bool nosplit:{false,true}) {
    for(bool allocation:{false,true}) {
      int &fail=allocation?fail_allocate:fail_create;
      fail=1;
      const int before=deleted;
      {
        auto rb=create_ring_buffer_with_type(32,RingBufferPolicy::PREFER_PSRAM,"fallback",
            nosplit?RINGBUF_TYPE_NOSPLIT:RINGBUF_TYPE_BYTEBUF);
        assert(rb && last_caps==(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
        const uint8_t bytes[]={1,2,3,4};
        assert(rb->write(bytes,sizeof(bytes))==sizeof(bytes));
        assert(rb->reset()==pdPASS && rb->available()==0 && rb->free()==32);
        assert(rb->write(bytes,sizeof(bytes))==sizeof(bytes));
        uint8_t out[4]{};
        assert(rb->read(out,sizeof(out))==sizeof(bytes) && std::memcmp(bytes,out,sizeof(bytes))==0);
      }
      assert(deleted==before+1 && allocated==freed);
      fail=2;
      assert(!create_prefer_psram(32,"fail both"));
      assert(!fail && deleted==before+1 && allocated==freed);
    }
  }
  {
    auto rb=create_prefer_psram(32,"psram");
    assert(rb && last_caps==(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT));
  }
  assert(allocated==freed && deleted==106);
}
""")
    executable = tmp_path / "contract"
    subprocess.run(
        [compiler, "-std=c++20", "-O1", "-fsanitize=address,undefined", "-DUSE_ESP32",
         "-I", str(include), "-I", str(source_root),
         "-I", str(ROOT / "esphome/components/esp_audio_stack"),
         str(program), str(native), "-o", str(executable)],
        check=True,
    )
    subprocess.run([str(executable)], check=True, timeout=10)
