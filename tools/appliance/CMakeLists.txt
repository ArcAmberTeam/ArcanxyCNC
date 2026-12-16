cmake_minimum_required(VERSION 3.22)
if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
    project(BetterLinuxCNCAppliance LANGUAGES NONE)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../../cmake/ApplicationInstall.cmake")
endif()

configure_file(packaging/betterlinuxcnc-appliance.in betterlinuxcnc-appliance @ONLY)
install(PROGRAMS "${CMAKE_CURRENT_BINARY_DIR}/betterlinuxcnc-appliance"
    DESTINATION "${CMAKE_INSTALL_SBINDIR}")
install(FILES _package_identity.py main.py maintenance.py axis_profiles.py axis_configuration.py bc_xyz_jog.py _accounts.py _policy.py _machine.py _backup.py _homing.py _axis_upgrade.py
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance")
install(DIRECTORY templates/
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance/templates" OPTIONAL)
install(FILES packaging/90-betterlinuxcnc.conf
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance/packaging")
if(BETTERCNC_BUILD_SYSTEM_SERVICES)
    install(FILES packaging/90-betterlinuxcnc-sleep.conf
        DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance/packaging")
    install(PROGRAMS packaging/betterlinuxcnc-display-generator
        DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance/packaging")
    configure_file(packaging/betterlinuxcnc-axis-profile@.service.in
        betterlinuxcnc-axis-profile@.service @ONLY)
    install(FILES "${CMAKE_CURRENT_BINARY_DIR}/betterlinuxcnc-axis-profile@.service"
        packaging/betterlinuxcnc-axis-parameters.socket
        packaging/betterlinuxcnc-axis-parameters@.service
        packaging/betterlinuxcnc-startup-config.socket
        packaging/betterlinuxcnc-startup-config@.service
        packaging/00-betterlinuxcnc-axis-settings.rules
        DESTINATION "${CMAKE_INSTALL_LIBDIR}/betterlinuxcnc/appliance")
endif()

include(CTest)
if(BUILD_TESTING)
    find_package(Python3 3.11 REQUIRED COMPONENTS Interpreter)
    add_test(NAME appliance-provisioning COMMAND Python3::Interpreter -m unittest discover
        -s "${CMAKE_CURRENT_SOURCE_DIR}/tests" -v)
endif()
