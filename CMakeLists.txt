cmake_minimum_required(VERSION 3.16)
project(motorpilot_ai LANGUAGES C VERSION 0.1.0)

option(MP_WERROR "Treat compiler warnings as errors" ON)
option(MP_COVERAGE "Instrument the unit-test binary for coverage" OFF)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin)
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/lib)
set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/lib)

set(MP_WARNING_FLAGS
  -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wshadow
  -Wdouble-promotion -Wfloat-conversion -Wstrict-prototypes
  -Wmissing-prototypes -Wcast-qual -Wundef -Wformat=2)
if(MP_WERROR)
  list(APPEND MP_WARNING_FLAGS -Werror)
endif()

find_library(MP_MATH_LIB m)

set(MP_FIRMWARE_SRC ${CMAKE_CURRENT_SOURCE_DIR}/firmware/src/motor_controller.c)
set(MP_FIRMWARE_INC ${CMAKE_CURRENT_SOURCE_DIR}/firmware/include)

# Shared library consumed by the Python SIL bridge through ctypes.
add_library(motor_controller SHARED ${MP_FIRMWARE_SRC})
target_include_directories(motor_controller PUBLIC ${MP_FIRMWARE_INC})
target_compile_options(motor_controller PRIVATE ${MP_WARNING_FLAGS})
if(MP_MATH_LIB)
  target_link_libraries(motor_controller PRIVATE ${MP_MATH_LIB})
endif()

# Native unit tests compile the controller source directly.
add_executable(test_controller tests/c/test_controller.c ${MP_FIRMWARE_SRC})
target_include_directories(test_controller PRIVATE ${MP_FIRMWARE_INC})
target_compile_options(test_controller PRIVATE ${MP_WARNING_FLAGS})
if(MP_MATH_LIB)
  target_link_libraries(test_controller PRIVATE ${MP_MATH_LIB})
endif()

if(MP_COVERAGE)
  if(CMAKE_C_COMPILER_ID MATCHES "Clang")
    set(MP_COV_FLAGS -fprofile-instr-generate -fcoverage-mapping -O0 -g)
    set(MP_COV_LINK -fprofile-instr-generate)
    set(MP_COV_KIND "llvm")
  elseif(CMAKE_C_COMPILER_ID STREQUAL "GNU")
    set(MP_COV_FLAGS --coverage -O0 -g)
    set(MP_COV_LINK --coverage)
    set(MP_COV_KIND "gcov")
  else()
    message(FATAL_ERROR "MP_COVERAGE is not supported for ${CMAKE_C_COMPILER_ID}")
  endif()
  target_compile_options(test_controller PRIVATE ${MP_COV_FLAGS})
  target_link_options(test_controller PRIVATE ${MP_COV_LINK})
else()
  set(MP_COV_KIND "none")
endif()

enable_testing()
add_test(NAME c_unit_tests COMMAND test_controller)

# Machine-readable manifest so Python finds the artifacts produced by this
# build (.dylib on macOS, .so on Linux) without hard-coded paths.
string(REPLACE ";" " " MP_WARNING_FLAGS_STR "${MP_WARNING_FLAGS}")
file(GENERATE OUTPUT ${CMAKE_BINARY_DIR}/motorpilot_build.json CONTENT
"{
  \"project_version\": \"${PROJECT_VERSION}\",
  \"build_type\": \"${CMAKE_BUILD_TYPE}\",
  \"c_compiler_id\": \"${CMAKE_C_COMPILER_ID}\",
  \"c_compiler_version\": \"${CMAKE_C_COMPILER_VERSION}\",
  \"c_standard\": \"${CMAKE_C_STANDARD}\",
  \"warning_flags\": \"${MP_WARNING_FLAGS_STR}\",
  \"coverage\": \"${MP_COV_KIND}\",
  \"shared_library\": \"$<TARGET_FILE:motor_controller>\",
  \"unit_test_binary\": \"$<TARGET_FILE:test_controller>\"
}
")
