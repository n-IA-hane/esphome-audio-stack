# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

idf_component_register(SRCS "model.cpp" REQUIRES espressif__esp-sr)
if(CONFIG_SR_NSN_NSNET2)
  set(model nsnet2)
elseif(CONFIG_SR_NSN_NSNET3)
  set(model nsnet3)
else()
  message(FATAL_ERROR "Select NSNet2 or NSNet3 for call audio")
endif()

idf_component_get_property(sr espressif__esp-sr COMPONENT_DIR)
idf_build_get_property(python PYTHON)
set(input "${sr}/model/nsnet_model/${model}")
set(output "${CMAKE_CURRENT_BINARY_DIR}/call_${model}.bin")
set(pack "${CMAKE_CURRENT_LIST_DIR}/pack.py")
add_custom_command(OUTPUT "${output}"
  COMMAND "${python}" -B "${pack}" "${sr}/model" "${model}" "${output}"
  DEPENDS "${pack}" "${sr}/model/pack_model.py" "${input}/_MODEL_INFO_"
          "${input}/${model}_index" "${input}/${model}_data"
  VERBATIM)
target_add_binary_data(${COMPONENT_LIB} "${output}" BINARY RENAME_TO call_nsnet ALIGN 16)
