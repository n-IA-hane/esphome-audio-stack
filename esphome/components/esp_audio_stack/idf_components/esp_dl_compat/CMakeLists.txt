# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

idf_component_register(REQUIRES espressif__esp-dl espressif__dl_fft)

if(IDF_VERSION_MAJOR GREATER_EQUAL 6)
  # ESP-DL 3.3.13 omits the integer header used by dl_define.hpp. GCC 15 no
  # longer supplies it through <string>. Limit the temporary prerequisite to
  # this dependency's C++ units; remove it when the official header is fixed.
  idf_component_get_property(esp_dl_lib espressif__esp-dl COMPONENT_LIB)
  target_compile_options(${esp_dl_lib} PRIVATE
                         "$<$<COMPILE_LANGUAGE:CXX>:-include>"
                         "$<$<COMPILE_LANGUAGE:CXX>:stdint.h>")
endif()

# Apply only to the audited registry release. Keep upstream's target, flags,
# shared table ownership, architecture-specific kernels and managed files.
include("${CMAKE_CURRENT_LIST_DIR}/dl_fft_080.cmake")
audio_stack_fix_dl_fft_080()
