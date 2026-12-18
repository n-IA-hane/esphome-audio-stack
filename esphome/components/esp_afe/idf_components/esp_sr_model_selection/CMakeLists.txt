# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

# ESP-SR's prebuilt model dispatcher retains NSNet3's writable model weights
# even when Kconfig selects WebRTC. Do not link neural models in that profile.
# Explicit neural model selections retain the vendor dispatcher unchanged.
set(model_gate_sources "")
set(model_gate_symbols "")
if(CONFIG_SR_NSN_WEBRTC)
  configure_file("${CMAKE_CURRENT_LIST_DIR}/neural_model_gate.c.in"
                 "${CMAKE_CURRENT_BINARY_DIR}/neural_model_gate.c" COPYONLY)
  list(APPEND model_gate_sources "${CMAKE_CURRENT_BINARY_DIR}/neural_model_gate.c")
  list(APPEND model_gate_symbols esp_nsnet_handle_from_name)
endif()

# Both AFE microphone layouts reference the WakeNet dispatcher even with
# wakenet_init disabled. IDF lists disabled model options with empty values.
# Keep the vendor dispatcher for any selected model or external model source.
get_cmake_property(wakenet_options VARIABLES)
list(FILTER wakenet_options INCLUDE REGEX "^CONFIG_SR_WN_WN[0-9]")
set(wakenet_selected FALSE)
foreach(option IN LISTS wakenet_options)
  if(${option})
    set(wakenet_selected TRUE)
    break()
  endif()
endforeach()
if(wakenet_options AND NOT wakenet_selected AND NOT CONFIG_MODEL_IN_SDCARD
   AND NOT CONFIG_ESP_SR_EXTERNAL_MODEL_PATH)
  configure_file("${CMAKE_CURRENT_LIST_DIR}/wakenet_model_gate.c.in"
                 "${CMAKE_CURRENT_BINARY_DIR}/wakenet_model_gate.c" COPYONLY)
  list(APPEND model_gate_sources "${CMAKE_CURRENT_BINARY_DIR}/wakenet_model_gate.c")
  list(APPEND model_gate_symbols esp_wn_handle_from_name)
endif()

idf_component_register(SRCS ${model_gate_sources} REQUIRES espressif__esp-sr)
# ESP-SR's prebuilt archives are linked after component archives. Retain
# each hook before those archives introduce the wrapped reference.
foreach(symbol IN LISTS model_gate_symbols)
  target_link_options(${COMPONENT_LIB} INTERFACE
                      "-Wl,--wrap=${symbol}"
                      "-Wl,--undefined=__wrap_${symbol}")
endforeach()
