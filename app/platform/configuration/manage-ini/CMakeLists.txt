cmake_minimum_required(VERSION 3.22)
file(GLOB_RECURSE error_record_client_sources CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/../../error-records/client/src/*.rs")
if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
    project(BetterLinuxCNCManageIni LANGUAGES NONE)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../../../../cmake/ApplicationInstall.cmake")
endif()

find_program(CARGO_EXECUTABLE cargo REQUIRED)
set(pa_target "${CMAKE_CURRENT_BINARY_DIR}/cargo")
set(pa_binary "${pa_target}/release/pa")
set(pa_helper "${pa_target}/release/pa-config")
set(startup_config "${pa_target}/release/betterlinuxcnc-startup-config")
file(GLOB_RECURSE pa_sources CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/*.rs")
add_custom_command(OUTPUT "${pa_binary}" "${pa_helper}" "${startup_config}"
    COMMAND "${CMAKE_COMMAND}" -E env "CARGO_TARGET_DIR=${pa_target}"
        "${CARGO_EXECUTABLE}" build --release --locked --bins
    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/../../../../tools/appliance/templates/axis-3.ini"
        "${CMAKE_CURRENT_SOURCE_DIR}/../../../../tools/appliance/templates/axis-4.ini"
        "${CMAKE_CURRENT_SOURCE_DIR}/../../../../tools/appliance/templates/axis-5.ini"
        ${error_record_client_sources} ${pa_sources} src/terminal/json_editor/pa.nanorc
        Cargo.toml Cargo.lock rust-toolchain.toml
    VERBATIM)
add_custom_target(betterlinuxcnc-management-terminal ALL DEPENDS "${pa_binary}" "${pa_helper}" "${startup_config}")
install(PROGRAMS "${pa_binary}" DESTINATION ${CMAKE_INSTALL_BINDIR})

install(PROGRAMS "${pa_helper}" "${startup_config}" DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/manage-ini")
install(DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/../../../../startup-configuration/"
    DESTINATION "${CMAKE_INSTALL_DATADIR}/betterlinuxcnc/startup-configuration"
    FILES_MATCHING PATTERN "*.json")
