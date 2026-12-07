idf_component_register(SRCS "vision.cpp" "orientation.cpp" "jpeg_decode.cpp" "c6.cpp"
    INCLUDE_DIRS "include" REQUIRES esp_timer)
target_compile_options(${COMPONENT_LIB} PRIVATE -ffp-contract=off)
