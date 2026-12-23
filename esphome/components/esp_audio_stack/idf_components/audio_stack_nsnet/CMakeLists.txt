# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

idf_component_register(SRCS "model.cpp" REQUIRES espressif__esp-sr)

# ESP-SR has a single global registry. Pack all selected speech models
# together, using the vendor's target-specific file selection and naming.
idf_component_get_property(sr espressif__esp-sr COMPONENT_DIR)
idf_build_get_property(python PYTHON)
set(packer "${sr}/model/movemodel.py")
set(output "${CMAKE_CURRENT_BINARY_DIR}/srmodels/srmodels.bin")
file(STRINGS "${SDKCONFIG}" enabled REGEX "^CONFIG_SR_(WN_WN|NSN_NSNET|AECN_AECNET|VADN_VADNET)[A-Za-z0-9_]+=y$")
set(model_inputs)
foreach(option IN LISTS enabled)
  string(REGEX REPLACE "^CONFIG_SR_(WN|NSN|AECN|VADN)_(.+)=y$" "\\2" name "${option}")
  string(TOLOWER "${name}" name)
  file(GLOB files "${sr}/model/*_model/${name}/*")
  list(APPEND model_inputs ${files})
endforeach()
add_custom_command(OUTPUT "${output}"
  COMMAND "${python}" -B "${packer}" -d1 "${SDKCONFIG}" -d2 "${sr}" -d3 "${CMAKE_CURRENT_BINARY_DIR}"
  DEPENDS "${SDKCONFIG}" "${packer}" "${sr}/model/pack_model.py" ${model_inputs}
  VERBATIM)
target_add_binary_data(${COMPONENT_LIB} "${output}" BINARY RENAME_TO audio_stack_models ALIGN 16)
