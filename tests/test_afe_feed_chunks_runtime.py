"""Exercise the real staging loop across unequal public and DSP frame sizes."""

from afe_admission_support import input_frame_header
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_feed_chunks_preserve_samples_and_allocation_bounds(tmp_path):
    source = (ROOT / "esphome/components/esp_afe/afe_stream.cpp").read_text()
    helper = input_frame_header()
    start = source.index(
        "  const int tc = this->total_channels_;", source.index("bool EspAfe::process(")
    )
    stop = source.index("\n  // Step 2:", start)
    body = source[start:stop]
    harness = r"""
#include <algorithm>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstring>
#include <utility>
#include <vector>
using V=std::vector<int16_t>;
struct afe_pcm_config_t {int total_ch_num;int mic_num;uint8_t *mic_ids;int ref_num;uint8_t *ref_ids;};
struct afe_config_t {afe_pcm_config_t pcm_config;};
uint8_t mic_ids[]={0},ref_ids[]={1};
size_t feed_values;
void diag_add(std::atomic<uint32_t>& x){++x;}
uint32_t diag_increment_and_get(std::atomic<uint32_t>& x){return ++x;}
void update_peak_atomic(std::atomic<uint32_t>& x,uint32_t v){x=std::max(x.load(),v);}
"""
    cls = r"""
struct EspAfe {
 afe_config_t config{{2,1,mic_ids,1,ref_ids}};
 afe_config_t *afe_config_=&config;
 V observed,slot;int feed_chunksize_,total_channels_,staged_input_samples_=0,warmup_remaining_=0;
 int16_t* staged_feed_slot_=nullptr;bool full=false;bool reject_commit=false;
 std::atomic<uint32_t> input_ring_drop_{0},feed_ok_{0},feed_rejected_{0},feed_queue_frames_{0},feed_queue_peak_{0};
 void* acquire_gmf_feed_slot_(size_t bytes,int){assert(bytes==feed_values*2);if(full)return nullptr;slot.assign(feed_values+8,0x5a5a);return slot.data();}
 bool commit_gmf_feed_slot_(void*p){
  assert(p==slot.data());
  for(size_t i=feed_values;i<slot.size();i++)assert(slot[i]==0x5a5a);
  if(reject_commit)return false;
  observed.insert(observed.end(),slot.begin(),slot.begin()+feed_values);return true;
 }
 void process(int qs,const int16_t* in_mic,const int16_t* in_ref,int transport_mic_channels,int afe_mic_channels){
 const int fs=feed_chunksize_;int offset=staged_input_samples_;
 const int primary_stride=transport_mic_channels;const int16_t*in_secondary=nullptr;
"""
    checks = r"""
 }
};
int main(){
 for(auto shape:{std::pair{512,160},std::pair{160,512},std::pair{512,512},std::pair{1024,512},
                 std::pair{256,1024},std::pair{256,512},std::pair{256,160}}){
  int qs=shape.first,fs=shape.second;feed_values=fs*2;
  EspAfe afe;
  afe.feed_chunksize_=fs;afe.total_channels_=2;
  const int total=qs*16;V mic(total*2),ref(total);
  for(int i=0;i<total;i++){mic[2*i]=i;mic[2*i+1]=12345;ref[i]=-i;}
  for(int pos=0;pos<total;pos+=qs)afe.process(qs,mic.data()+2*pos,ref.data()+pos,2,1);
  const int committed=total/fs*fs;
  assert(afe.observed.size()==size_t(committed*2));
  for(int i=0;i<committed;i++){assert(afe.observed[2*i]==i);assert(afe.observed[2*i+1]==-i);}
  assert(afe.staged_input_samples_==total%fs);
  for(int i=0;i<total%fs;i++){assert(afe.slot[2*i]==committed+i);assert(afe.slot[2*i+1]==-committed-i);}
  for(size_t i=feed_values;i<afe.slot.size();i++)assert(afe.slot[i]==0x5a5a);
  assert(afe.input_ring_drop_==0 && afe.feed_rejected_==0);
 }
 // A failed reservation drops that slice. A failed commit retains the
 // reservation for reuse, but the next complete frame replaces stale PCM.
 EspAfe afe;afe.feed_chunksize_=4;afe.total_channels_=2;feed_values=8;
 int16_t mic[]={7,8,9,10},ref[]={1,2,3,4};
 afe.full=true;afe.process(4,mic,ref,1,1);
 assert(!afe.staged_feed_slot_&&afe.input_ring_drop_==1&&afe.observed.empty());
 afe.full=false;afe.reject_commit=true;afe.process(4,mic,ref,1,1);
 assert(afe.staged_feed_slot_&&afe.input_ring_drop_==2&&afe.observed.empty());
 afe.reject_commit=false;afe.process(4,ref,mic,1,1);
 assert(!afe.staged_feed_slot_&&afe.observed==V({1,7,2,8,3,9,4,10}));
}
"""
    cpp = tmp_path / "chunks.cpp"
    cpp.write_text(harness + helper + cls + body + checks)
    exe = tmp_path / "chunks"
    subprocess.run(["g++", "-std=c++17", "-O2", str(cpp), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
