// ============================================================================
// BOND Robot Firmware v2.0.0 — ESP32-C3 Mini (2cm BLE Bridge + Wireless BLE OTA)
//
// Single-Link Unlimited-Range Architecture:
//   PC (0-ping WebRTC) <-> Android Phone (Bond.apk) <-> 2cm BLE <-> ESP32-C3
//
// Commands over BLE RX Characteristic (ASCII, single packet):
//   D <left> <right>   Drive 2x N20 motors (-255..+255) & feed safety watchdog
//   S                  Emergency STOP (motors + abort 360° tour)
//   N <deg>            Nudge 28BYJ-48 stepper by signed degrees (Q=-30, E=+30)
//   T                  Start 12 x 30° = 360° photo tour
//   A                  Abort ongoing tour
//   P                  Request immediate telemetry notify
//   O START <bytes>    Begin wireless BLE OTA firmware update (dual-slot rollback-safe!)
//   O END              Finalize OTA update, verify & reboot into new firmware
//   O ABORT            Cancel ongoing OTA update safely
// ============================================================================

#include <Arduino.h>
#include <Update.h>
#include <esp_ota_ops.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "config.h"
#include "motors.h"
#include "stepper.h"
#include "ble_shutter.h"

#define BOND_LOG(...) do { if (Serial.availableForWrite() > 32) { Serial.printf(__VA_ARGS__); } } while (0)

namespace {

BondMotors    g_motors;
BondTurret    g_turret;
BondBleBridge g_ble;

uint32_t g_last_push_ms = 0;

// Wireless BLE OTA state
bool     g_ota_active   = false;
size_t   g_ota_expected = 0;
size_t   g_ota_written  = 0;
size_t   g_ota_last_ack = 0;

void setLed(bool on) {
  const int level = BondConfig::LED_ACTIVE_LOW ? (on ? LOW : HIGH) : (on ? HIGH : LOW);
  digitalWrite(BondConfig::LED_PIN, level);
}

void pushTelemetry() {
  if (!g_ble.isConnected() || g_ota_active) {
    return;
  }
  char buf[128];
  snprintf(buf, sizeof(buf),
           "{\"v\":\"%s\",\"a\":%d,\"t\":%u,\"i\":%u,\"n\":%u,\"l\":%d,\"r\":%d,\"m\":%u,\"b\":%u,\"w\":%u}",
           BondConfig::FIRMWARE_VERSION,
           static_cast<int>(g_turret.currentAngleDeg()),
           static_cast<unsigned>(g_turret.tourState()),
           static_cast<unsigned>(g_turret.photoIndex()),
           static_cast<unsigned>(g_turret.photoTotal()),
           static_cast<int>(g_motors.leftSpeed()),
           static_cast<int>(g_motors.rightSpeed()),
           g_motors.isMoving() ? 1U : 0U,
           g_turret.isBusy() ? 1U : 0U,
           g_motors.watchdogTripped() ? 1U : 0U);
  g_ble.notifyTelemetry(buf);
  g_last_push_ms = millis();
}

void abortOta(const char* reason) {
  if (g_ota_active) {
    Update.abort();
    g_ota_active   = false;
    g_ota_expected = 0;
    g_ota_written  = 0;
    g_ota_last_ack = 0;
    g_ble.clearOtaBuffer();
    if (reason && g_ble.isConnected()) {
      char buf[96];
      snprintf(buf, sizeof(buf), "{\"ota\":\"err\",\"msg\":\"%s\"}", reason);
      g_ble.notifyTelemetry(buf);
    }
    BOND_LOG("[OTA] Aborted: %s\n", reason ? reason : "cancelled");
  }
}

void drainOtaRing() {
  if (!g_ota_active) {
    return;
  }
  uint8_t chunk[512];
  size_t n = 0;
  while ((n = g_ble.popOtaBytes(chunk, sizeof(chunk))) > 0) {
    size_t w = Update.write(chunk, n);
    if (w != n) {
      abortOta("flash_write_failed");
      return;
    }
    g_ota_written += w;
    if ((g_ota_written - g_ota_last_ack) >= 1024 || g_ota_written >= g_ota_expected) {
      g_ota_last_ack = g_ota_written;
      char buf[96];
      snprintf(buf, sizeof(buf), "{\"ota\":\"ack\",\"off\":%u,\"tot\":%u}",
               static_cast<unsigned>(g_ota_written),
               static_cast<unsigned>(g_ota_expected));
      g_ble.notifyTelemetry(buf);
    }
  }
}

void handleOtaCommand(const char* arg) {
  while (*arg == ' ') {
    ++arg;
  }
  if (strncmp(arg, "START", 5) == 0) {
    unsigned long total_sz = strtoul(arg + 5, nullptr, 10);
    if (total_sz < 65536UL || total_sz > 1900000UL) {
      g_ble.notifyTelemetry("{\"ota\":\"err\",\"msg\":\"invalid_size\"}");
      return;
    }
    g_motors.stop();
    g_turret.abortTour();
    if (g_ota_active) {
      Update.abort();
    }
    g_ble.clearOtaBuffer();
    if (!Update.begin(static_cast<size_t>(total_sz), U_FLASH)) {
      g_ble.notifyTelemetry("{\"ota\":\"err\",\"msg\":\"update_begin_failed\"}");
      return;
    }
    g_ota_active   = true;
    g_ota_expected = static_cast<size_t>(total_sz);
    g_ota_written  = 0;
    g_ota_last_ack = 0;
    char buf[96];
    snprintf(buf, sizeof(buf), "{\"ota\":\"ready\",\"tot\":%lu,\"v\":\"%s\"}",
             total_sz, BondConfig::FIRMWARE_VERSION);
    g_ble.notifyTelemetry(buf);
    BOND_LOG("[OTA] Started: %lu bytes\n", total_sz);
    return;
  }

  if (strncmp(arg, "END", 3) == 0) {
    if (!g_ota_active) {
      g_ble.notifyTelemetry("{\"ota\":\"err\",\"msg\":\"not_active\"}");
      return;
    }
    drainOtaRing();
    if (!g_ota_active) {
      return;
    }
    if (g_ota_written != g_ota_expected) {
      abortOta("size_mismatch");
      return;
    }
    if (!Update.end(true)) {
      abortOta("update_end_failed");
      return;
    }
    g_ota_active = false;
    g_ble.notifyTelemetry("{\"ota\":\"ok\"}");
    BOND_LOG("[OTA] Success! Rebooting into new firmware...\n");
    delay(450);
    ESP.restart();
    return;
  }

  if (strncmp(arg, "ABORT", 5) == 0) {
    abortOta("user_abort");
    return;
  }
}

void handleBleCommand(const char* cmd) {
  if (!cmd || cmd[0] == '\0') {
    return;
  }
  const char op = cmd[0];

  if (op == 'O') {
    handleOtaCommand(cmd + 1);
    return;
  }

  // Ignore motion commands while firmware flashing is in progress
  if (g_ota_active) {
    return;
  }

  if (op == 'D') {
    int left = 0;
    int right = 0;
    if (sscanf(cmd + 1, "%d %d", &left, &right) == 2) {
      if (g_turret.isTourRunning()) {
        g_turret.abortTour();
        pushTelemetry();
      }
      g_motors.setSpeed(static_cast<int16_t>(left), static_cast<int16_t>(right));
      BOND_LOG("[BLE->DRIVE] L=%d R=%d\n", left, right);
    }
    return;
  }

  if (op == 'S') {
    g_motors.stop();
    g_turret.abortTour();
    BOND_LOG("[BLE->STOP]\n");
    pushTelemetry();
    return;
  }

  if (op == 'N') {
    int deg = atoi(cmd + 1);
    if (deg < -360) deg = -360;
    if (deg > 360) deg = 360;
    g_motors.stop();
    g_turret.nudgeDegrees(static_cast<int16_t>(deg));
    BOND_LOG("[BLE->NUDGE] %d deg\n", deg);
    pushTelemetry();
    return;
  }

  if (op == 'T') {
    g_motors.stop();
    g_turret.startTour();
    BOND_LOG("[BLE->TOUR] 12x30deg started\n");
    pushTelemetry();
    return;
  }

  if (op == 'A') {
    g_turret.abortTour();
    BOND_LOG("[BLE->ABORT]\n");
    pushTelemetry();
    return;
  }

  if (op == 'P') {
    if (g_motors.isMoving()) {
      g_motors.feedWatchdog();
    }
    pushTelemetry();
    return;
  }
}

void updateStatusLed() {
  const uint32_t now = millis();
  if (g_ota_active) {
    setLed(((now / 70) % 2) == 0);
  } else if (g_turret.isTourRunning()) {
    setLed(((now / 120) % 2) == 0);
  } else if (g_motors.isMoving()) {
    setLed(true);
  } else if (g_ble.isConnected()) {
    const uint32_t slot = now % 1400;
    setLed(slot < 90 || (slot >= 180 && slot < 270));
  } else {
    setLed(((now / 550) % 2) == 0);
  }
}

}  // namespace

void setup() {
  pinMode(BondConfig::LED_PIN, OUTPUT);
  setLed(false);

  Serial.begin(115200);
  delay(200);

  g_motors.begin();
  g_turret.begin();
  g_ble.begin();

  // Confirm OTA image is healthy so bootloader won't roll back!
  esp_ota_mark_app_valid_cancel_rollback();

  BOND_LOG("\n=== BOND Robot v%s (ESP32-C3 BLE + Wireless OTA) Ready: '%s' ===\n",
           BondConfig::FIRMWARE_VERSION, BondConfig::BLE_DEVICE_NAME);
}

void loop() {
  // Safety: immediately stop motors & abort any incomplete OTA if Android BLE link drops
  if (g_ble.consumeDisconnectFlag()) {
    g_motors.stop();
    g_turret.abortTour();
    abortOta("ble_disconnected");
    BOND_LOG("[BLE] Disconnected — safety stop!\n");
  }

  // Drain incoming BLE OTA chunks first for crisp high-speed flashing
  if (g_ota_active) {
    drainOtaRing();
  }

  // Drain incoming BLE commands from Android phone
  char cmd[48];
  while (g_ble.popCommand(cmd, sizeof(cmd))) {
    handleBleCommand(cmd);
  }

  if (!g_ota_active) {
    // Dead-man drive watchdog (650 ms)
    if (g_motors.update()) {
      BOND_LOG("[SAFETY] Watchdog stop\n");
      pushTelemetry();
    }

    // Non-blocking 28BYJ-48 stepper & 12-photo 360° tour state machine
    if (g_turret.update()) {
      pushTelemetry();
    }

    // Push smooth live telemetry every 120 ms while turret is moving, or every 1000 ms idle
    const uint32_t now = millis();
    const uint32_t interval = g_turret.isBusy() ? 120U : BondConfig::STATUS_PUSH_INTERVAL_MS;
    if (g_ble.isConnected() && (now - g_last_push_ms) >= interval) {
      pushTelemetry();
    }
  }

  updateStatusLed();
  // Yield cleanly without adding 1ms jitter to microsecond stepper timing
  delayMicroseconds(150);
}
