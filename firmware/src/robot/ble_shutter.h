#pragma once

#include <stdint.h>
#include <stddef.h>

class BondBleBridge {
 public:
  void begin();
  bool isConnected() const;

  // Pop next incoming ASCII command from Android phone (returns true if one was queued)
  bool popCommand(char* out_buf, size_t max_len);

  // Pop incoming binary OTA firmware bytes queued by CHAR_OTA_UUID
  size_t popOtaBytes(uint8_t* out_buf, size_t max_len);
  void clearOtaBuffer();

  // Send compact JSON telemetry / OTA status back to Android phone via BLE Notify
  void notifyTelemetry(const char* json_str);

  // Returns true once immediately after a BLE disconnect (for emergency motor stop)
  bool consumeDisconnectFlag();

 private:
  // Internal static callbacks access queues safely
};
