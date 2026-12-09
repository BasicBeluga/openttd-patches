#[=======================================================================[.rst:
FindMosquitto
-------------

Finds libmosquitto, the Eclipse Mosquitto MQTT client library.
libmosquitto is dual licensed EPL-2.0 / EDL-1.0; OpenTTD uses it under
EDL-1.0 (BSD-3-Clause), which is compatible with GPLv2.

Result Variables
^^^^^^^^^^^^^^^^

``Mosquitto_FOUND``
  True if the system has libmosquitto.
``Mosquitto_INCLUDE_DIRS``
  Include directories needed to use libmosquitto.
``Mosquitto_LIBRARIES``
  Libraries needed to link to libmosquitto.
#]=======================================================================]

find_package(PkgConfig QUIET)
pkg_check_modules(PC_Mosquitto QUIET libmosquitto)

find_path(Mosquitto_INCLUDE_DIR
    NAMES mosquitto.h
    PATHS ${PC_Mosquitto_INCLUDE_DIRS}
)

find_library(Mosquitto_LIBRARY
    NAMES mosquitto
    PATHS ${PC_Mosquitto_LIBRARY_DIRS}
)

set(Mosquitto_VERSION ${PC_Mosquitto_VERSION})

include(FindPackageHandleStandardArgs)
find_package_handle_standard_args(Mosquitto
    FOUND_VAR Mosquitto_FOUND
    REQUIRED_VARS
        Mosquitto_LIBRARY
        Mosquitto_INCLUDE_DIR
    VERSION_VAR Mosquitto_VERSION
)

if(Mosquitto_FOUND)
    set(Mosquitto_LIBRARIES ${Mosquitto_LIBRARY})
    set(Mosquitto_INCLUDE_DIRS ${Mosquitto_INCLUDE_DIR})
endif()

mark_as_advanced(
    Mosquitto_INCLUDE_DIR
    Mosquitto_LIBRARY
)
