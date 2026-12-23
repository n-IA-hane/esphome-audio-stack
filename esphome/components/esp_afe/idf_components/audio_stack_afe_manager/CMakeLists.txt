# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

# The complete gmf_ai_audio 1.2.0 component pins ESP-SR 2.6.*. The two
# upstream AFE manager files use the common public 2.6 and 3.0 interface.
# Compile only that manager against the selected SR and official GMF Core.
set(manager_dir "${CMAKE_CURRENT_BINARY_DIR}/gmf_ai_audio-1.2.0")
if(EXISTS "${CMAKE_CURRENT_LIST_DIR}/src/esp_gmf_afe_manager.c")
  set(manager_dir "${CMAKE_CURRENT_LIST_DIR}")
elseif(NOT CMAKE_BUILD_EARLY_EXPANSION)
  set(archive "${CMAKE_CURRENT_BINARY_DIR}/gmf_ai_audio-1.2.0.zip")
  set(digest "0e4a0c8e86e0a2330331f6aba38e4eda3630424b83d862c57a2b3e982cb11d04")
  if(EXISTS "${archive}")
    file(SHA256 "${archive}" cached_digest)
  endif()
  if(NOT cached_digest STREQUAL digest)
    file(DOWNLOAD
      "https://components-file.espressif.com/components/espressif/gmf_ai_audio/1.2.0/espressif__gmf_ai_audio-v1.2.0.zip"
      "${archive}" EXPECTED_HASH "SHA256=${digest}" TLS_VERIFY ON TIMEOUT 90)
  endif()
  file(ARCHIVE_EXTRACT INPUT "${archive}" DESTINATION "${manager_dir}"
       PATTERNS "src/esp_gmf_afe_manager.c" "include/esp_gmf_afe_manager.h" "LICENSE")
endif()

idf_component_register(
  SRCS "${manager_dir}/src/esp_gmf_afe_manager.c"
  INCLUDE_DIRS "${manager_dir}/include"
  REQUIRES espressif__esp-sr espressif__gmf_core esp_timer)
