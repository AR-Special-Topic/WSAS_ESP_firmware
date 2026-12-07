idf_component_register(SRCS "system_controller.cpp" "ppfr_flow.cpp" INCLUDE_DIRS "include"
  REQUIRES ppfr_face pipeline_core board_support trigger_service camera_service face_detection image_processing ble_transport application_protocol metrics esp_timer esp_event)
