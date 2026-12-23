# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

idf_component_register(REQUIRES espressif__esp-dl espressif__dl_fft)

if(IDF_VERSION_MAJOR GREATER_EQUAL 6)
  # GCC 15 no longer provides integer types through <string>. Only the
  # legacy ESP-DL pin needs help. Version 3.3.17 includes stdint.h itself.
  idf_component_get_property(esp_dl_dir espressif__esp-dl COMPONENT_DIR)
  set(esp_dl_manifest "${esp_dl_dir}/idf_component.yml")
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${esp_dl_manifest}")
  file(STRINGS "${esp_dl_manifest}" esp_dl_version REGEX "^version:")
  if(esp_dl_version MATCHES "^version: +[\"']?3\\.3\\.13[\"']? *$")
    idf_component_get_property(esp_dl_lib espressif__esp-dl COMPONENT_LIB)
    target_compile_options(${esp_dl_lib} PRIVATE
                           "$<$<COMPILE_LANGUAGE:CXX>:-include>"
                           "$<$<COMPILE_LANGUAGE:CXX>:stdint.h>")
  endif()
endif()

# Apply only to the audited registry release. Keep upstream's target, flags,
# shared table ownership, architecture-specific kernels and managed files.
include("${CMAKE_CURRENT_LIST_DIR}/dl_fft_080.cmake")
audio_stack_fix_dl_fft_080()
