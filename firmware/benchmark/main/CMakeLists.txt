idf_component_register(SRCS "runner.cpp" "pf.cpp" "vision.cpp" "suite.cpp" "orientation.cpp" INCLUDE_DIRS "."
    REQUIRES board_support fatfs esp_driver_sdspi esp_driver_spi sdmmc esp_timer esp_psram esp_partition esp_app_format esp_hw_support bootloader_support spi_flash)
execute_process(COMMAND git rev-parse HEAD WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
                OUTPUT_VARIABLE commit OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
target_compile_definitions(${COMPONENT_LIB} PRIVATE PPFR_COMMIT="${commit}")
target_compile_options(${COMPONENT_LIB} PRIVATE -ffp-contract=off)
