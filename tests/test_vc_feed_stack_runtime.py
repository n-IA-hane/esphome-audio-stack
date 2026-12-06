"""Keep the VOIP AEC stack floor tied to the effective processing graph."""
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_vc_feed_stack_floor(tmp_path):
    source = (ROOT / 'esphome/components/esp_afe/afe_manager.cpp').read_text()
    header = (ROOT / 'esphome/components/esp_afe/esp_afe.h').read_text()
    diagnostics = (ROOT / 'esphome/components/esp_afe/afe_diagnostics.cpp').read_text()
    declaration = next(line.strip() for line in header.splitlines()
        if line.strip().startswith('static int effective_feed_task_stack_size('))
    assert header.index(' private:') < header.index(declaration) < header.index(' protected:')
    dump_declaration = next(line.strip() for line in header.splitlines()
        if line.strip() == 'void dump_config() override;')
    fields = '\n'.join(next(line.strip() for line in header.splitlines()
        if re.match(r'(?:int|afe_config_t \*)\s*' + name + r'\{', line.strip()))
        for name in ('feed_task_core_', 'feed_task_priority_', 'feed_task_stack_size_',
                     'fetch_task_core_', 'fetch_task_priority_', 'fetch_task_stack_size_', 'afe_config_'))
    log = re.search(r'ESP_LOGCONFIG\(TAG,\s*"  GMF Manager:.*?\);', diagnostics, re.S)
    assert log is not None
    assert 'effective_feed_task_stack_size(this->feed_task_stack_size_, this->afe_config_)' in log[0]
    start = source.index('int EspAfe::effective_feed_task_stack_size(')
    end = source.index('\naec_mode_t EspAfe::derive_aec_mode_', start)
    function = source[start:end]
    # Compile the actual declaration, definition and diagnostic call in
    # separate translation units. Only platform types and the log sink are
    # stubbed; neither the stack policy nor its call expression is copied.
    scope = '''#pragma once
#include <algorithm>
#include <cassert>
enum { AEC_MODE_VOIP_LOW_COST=3, AEC_MODE_VOIP_HIGH_PERF=4 };
struct afe_config_t { bool aec_init; int aec_mode; };
namespace esphome { struct Component { virtual void dump_config() {} }; }
namespace esphome::esp_afe {
inline int logged_stack=0;
inline void capture_stack(const char *,const char *,int,int,int stack,int,int,int) { logged_stack=stack; }
#define ESP_LOGCONFIG(tag,format,...) capture_stack(tag,format,__VA_ARGS__)
class EspAfe final : public Component {
 public:
''' + dump_declaration + '''
 void configure_for_test(int requested,afe_config_t *config) { feed_task_stack_size_=requested;afe_config_=config; }
 private:
''' + declaration + '\n' + fields + '''
};
}
'''
    (tmp_path/'scope.h').write_text(scope)
    manager = tmp_path/'manager.cpp'
    manager.write_text('#include "scope.h"\nnamespace esphome::esp_afe {\n' + function + '\n}\n')
    consumer = tmp_path/'diagnostics.cpp'
    consumer.write_text('#include "scope.h"\nnamespace esphome::esp_afe {\n'
        'static const char *const TAG="esp_afe";\nvoid EspAfe::dump_config() {\n' + log[0] + '\n}\n}\n')
    code = '''#include "scope.h"
using namespace esphome::esp_afe;
int main() {
 EspAfe processor;
 auto effective_feed_task_stack_size=[&](int requested,afe_config_t *config) {
  processor.configure_for_test(requested,config);
  processor.dump_config();
  return logged_stack;
 };
 for (int mode : {0,1,3,4,5,6}) {
  for (bool enabled : {false,true}) {
   afe_config_t config{enabled,mode};
   for (int requested : {1024,3072,4096,8192,12288}) {
    int expected = enabled && (mode==3 || mode==4) ? std::max(requested,8192) : requested;
    assert(effective_feed_task_stack_size(requested,&config)==expected);
   }
  }
 }
 assert(effective_feed_task_stack_size(3072,nullptr)==3072);
}
'''
    cpp = tmp_path/'stack.cpp'
    cpp.write_text(code)
    binary = tmp_path/'stack'
    subprocess.run(['g++','-std=c++17','-Wall','-Wextra','-Werror',str(manager),str(consumer),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
