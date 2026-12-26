cmake_minimum_required(VERSION 3.25)
project(usb_turbo_wpd LANGUAGES CXX)

if(NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "USB Turbo Transfer native backend requires 64-bit Windows")
endif()

find_package(Python 3.11 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_wpd_backend src/cpp/wpd_backend.cpp)
target_compile_features(_wpd_backend PRIVATE cxx_std_20)
target_compile_definitions(_wpd_backend PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
target_link_libraries(_wpd_backend PRIVATE portabledeviceguids ole32 propsys)
set_target_properties(_wpd_backend PROPERTIES
  RUNTIME_OUTPUT_DIRECTORY "${CMAKE_SOURCE_DIR}/src/python/usb_turbo"
  LIBRARY_OUTPUT_DIRECTORY "${CMAKE_SOURCE_DIR}/src/python/usb_turbo")
