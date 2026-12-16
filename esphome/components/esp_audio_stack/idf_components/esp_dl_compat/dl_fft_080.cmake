# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

# espressif/dl_fft 0.8.0, esp-dl/tools/dl_fft at 1ab1e264d4270bfad6a45760ea19273dca0cedfc.
# New releases use their own sources. Remove this adapter once the dependency
# floor includes the upstream correction.
function(audio_stack_fix_dl_fft_080)
  idf_component_get_property(target espressif__dl_fft COMPONENT_LIB)
  get_target_property(root ${target} SOURCE_DIR)
  set(manifest "${root}/idf_component.yml")
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest}")
  file(STRINGS "${manifest}" version REGEX "^version:")
  if(NOT version MATCHES "^version: +[\"']?0\\.8\\.0[\"']? *$")
    return()
  endif()

  set(hash_dl_rfft_f32 148fcecfe3d289577c9212d3764da42adf602d181fffd5e18340e8616f36b5c8)
  set(hash_dl_fft_f32 bedaeda9ac1b53d6a7be32e1d367f2d85af7e77b011950446df721045bb00cf9)
  set(hash_dl_fft2r_fc32_ansi 8ee9794462849e498ec6d7f707f3bada7723212ecf48531a8491f114a2c5a0ac)
  set(hash_dl_fft4r_fc32_ansi 2cf9d2acbd80e4acd69601545baaef72a67924df1aacd7476530d01926ee3d7b)
  get_target_property(sources ${target} SOURCES)
  foreach(unit dl_rfft_f32.c dl_fft_f32.c base/dl_fft2r_fc32_ansi.c base/dl_fft4r_fc32_ansi.c)
    set(src "${root}/${unit}")
    get_filename_component(name "${src}" NAME_WE)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${src}")
    file(SHA256 "${src}" digest)
    if(NOT digest STREQUAL hash_${name} OR NOT src IN_LIST sources)
      message(FATAL_ERROR "Unexpected dl_fft 0.8.0 source or target layout: ${unit}")
    endif()
    file(READ "${src}" code)
    if(name STREQUAL "dl_rfft_f32" OR name STREQUAL "dl_fft_f32")
      # Reject invalid lengths before the power-of-two check and byte arithmetic.
      string(REPLACE "if (!dl_is_power_of_two(fft_point))"
             "if (fft_point < 2 || (size_t)fft_point > SIZE_MAX / (2 * sizeof(float)) || !dl_is_power_of_two(fft_point))"
             code "${code}")
      if(name STREQUAL "dl_rfft_f32")
        # FFT4R twiddles use the real length. Both permutations index the
        # half-length complex vector. Allocate optional lookup storage last.
        string(REPLACE "        handle->bitrev_table = dl_fft_table_acquire(DL_FFT_TBL_F32_BITREV4R, fft_point, caps, &handle->bitrev_size);\n"
                       "" code "${code}")
        string(REPLACE "        handle->bitrev_table =\n            dl_fft_table_acquire(DL_FFT_TBL_F32_BITREV2R, fft_point >> 1, caps, &handle->bitrev_size);\n"
                       "" code "${code}")
        string(REPLACE "    return handle;" [=[    dl_fft_table_kind_t kind = (handle->log2n & 1) ? DL_FFT_TBL_F32_BITREV4R : DL_FFT_TBL_F32_BITREV2R;
    handle->bitrev_table = dl_fft_table_acquire(kind, fft_point >> 1, caps, &handle->bitrev_size);
    return handle;]=] code "${code}")
      endif()
      string(REPLACE "    return handle;" "    if (!handle->bitrev_table) handle->bitrev_size = 0;\n    return handle;" code "${code}")
    else()
      # The vendor check counts swaps. Each uint16_t actually stores a float
      # offset 2*i, so a 65536-point transform must use the direct fallback.
      string(REGEX REPLACE "(uint16_t \\*dl_gen_bitrev[24]r_table\\([^)]*\\)\n\\{)"
             "\\1\n    *bitrev_size = 0;\n    if (N < 2 || N > (UINT16_MAX / 2 + 1) || !dl_is_power_of_two(N)) return NULL;"
             code "${code}")
    endif()
    set(out "${CMAKE_CURRENT_BINARY_DIR}/dl_fft_080/${unit}")
    file(CONFIGURE OUTPUT "${out}" CONTENT "${code}" @ONLY)
    list(REMOVE_ITEM sources "${src}")
    list(APPEND sources "${out}")
  endforeach()
  set_property(TARGET ${target} PROPERTY SOURCES "${sources}")
endfunction()
