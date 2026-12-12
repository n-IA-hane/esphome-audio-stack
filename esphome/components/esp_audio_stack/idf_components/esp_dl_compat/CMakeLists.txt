idf_component_register(REQUIRES espressif__esp-dl)

if(IDF_VERSION_MAJOR GREATER_EQUAL 6)
  # ESP-DL 3.3.13 omits the integer header used by dl_define.hpp. GCC 15 no
  # longer supplies it through <string>. Limit the temporary prerequisite to
  # this dependency's C++ units; remove it when the official header is fixed.
  idf_component_get_property(esp_dl_lib espressif__esp-dl COMPONENT_LIB)
  target_compile_options(${esp_dl_lib} PRIVATE
                         "$<$<COMPILE_LANGUAGE:CXX>:-include>"
                         "$<$<COMPILE_LANGUAGE:CXX>:stdint.h>")
endif()
