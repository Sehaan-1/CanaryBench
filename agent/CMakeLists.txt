cmake_minimum_required(VERSION 3.24)
project(canarybench_agent VERSION 0.1.0 LANGUAGES CXX)

include(CTest)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_COMPILE_WARNING_AS_ERROR ON)
if(MSVC)
    add_compile_options(/W4 /permissive- /utf-8 /bigobj /EHsc)
else()
    add_compile_options(-Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
endif()
if(WIN32)
    add_compile_definitions(WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE _WIN32_WINNT=0x0a00)
endif()

option(CB_CONTRACT_TESTS "Exercise agent delivery against the v1 contract and receiver" OFF)
find_package(CLI11 CONFIG REQUIRED)
find_package(jsoncons CONFIG REQUIRED)
find_package(pugixml CONFIG REQUIRED)
find_package(CURL 7.85 REQUIRED)
find_package(unofficial-sqlite3 CONFIG QUIET)
if(TARGET unofficial::sqlite3::sqlite3)
    set(sqlite_target unofficial::sqlite3::sqlite3)
else()
    find_package(SQLite3 3.37 REQUIRED)
    set(sqlite_target SQLite::SQLite3)
endif()

set(contract "${CMAKE_CURRENT_SOURCE_DIR}/../schemas/v1/telemetry.schema.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${contract}")
file(READ "${contract}" V1_SCHEMA)
configure_file(src/schema.hpp.in generated/schema.hpp @ONLY)

add_library(cb_core STATIC
    src/telemetry.cpp src/reports.cpp src/outbox.cpp src/delivery.cpp src/http.cpp src/app.cpp)
target_include_directories(cb_core PUBLIC src PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
target_link_libraries(cb_core PRIVATE
    jsoncons::jsoncons pugixml::pugixml CURL::libcurl ${sqlite_target} CLI11::CLI11)
if(WIN32)
    target_link_libraries(cb_core PRIVATE shell32)
    add_executable(canarybench-agent
        src/windows/main.cpp
        src/windows/inventory.cpp
        src/windows/counters.cpp
        src/windows/events.cpp
        src/windows/power.cpp)
    target_link_libraries(canarybench-agent PRIVATE
        cb_core advapi32 bcrypt ole32 pdh powrprof shell32 user32 uuid wevtapi)
endif()

if(BUILD_TESTING)
    find_package(doctest CONFIG REQUIRED)
    add_executable(agent-tests tests/test_telemetry.cpp tests/test_delivery.cpp)
    target_link_libraries(agent-tests PRIVATE cb_core doctest::doctest ${sqlite_target})
    add_test(NAME agent-tests COMMAND agent-tests)
    set_tests_properties(agent-tests PROPERTIES TIMEOUT 30)
    if(CB_CONTRACT_TESTS)
        find_package(Python3 3.12 REQUIRED COMPONENTS Interpreter)
        add_executable(agent-test-client tests/client.cpp)
        target_link_libraries(agent-test-client PRIVATE cb_core)
        add_test(NAME contract-http COMMAND Python3::Interpreter
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/contract.py" $<TARGET_FILE:agent-test-client>)
        add_test(NAME contract-ingest COMMAND Python3::Interpreter
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/ingest_contract.py" $<TARGET_FILE:agent-test-client>)
        set_tests_properties(contract-http contract-ingest PROPERTIES TIMEOUT 60)
        if(WIN32 AND NOT CMAKE_CROSSCOMPILING)
            add_test(NAME windows-live COMMAND Python3::Interpreter
                "${CMAKE_CURRENT_SOURCE_DIR}/tests/contract.py" $<TARGET_FILE:canarybench-agent> --live)
            set_tests_properties(windows-live PROPERTIES TIMEOUT 100 LABELS live)
        endif()
    endif()
endif()
