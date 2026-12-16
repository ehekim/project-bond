#pragma once

#include <stdint.h>

// ============================================================================
// BOND Robot — ESP32-C3 Mini Hardware Pinout & BLE Bridge Config
// Architecture: PC (0-ping WebRTC) <-> Android Phone <-> 2cm BLE <-> ESP32-C3
// ============================================================================

namespace BondConfig {

// --- Onboard Indicator (ESP32-C3 SuperMini built-in blue LED) ---
constexpr int  LED_PIN             = 8;
constexpr bool LED_ACTIVE_LOW      = true;

// --- DRV8833 #1: 2x N20 Drive Motors ---
constexpr int  MOTOR_LEFT_IN1      = 0;
constexpr int  MOTOR_LEFT_IN2      = 1;
constexpr int  MOTOR_RIGHT_IN1     = 3;
constexpr int  MOTOR_RIGHT_IN2     = 4;

// Flip to true if a wheel spins backward when pressing W
constexpr bool MOTOR_LEFT_INVERT   = false;
constexpr bool MOTOR_RIGHT_INVERT  = false;

constexpr uint32_t MOTOR_PWM_FREQ    = 20000;  // 20 kHz silent PWM
constexpr uint8_t  MOTOR_PWM_BITS    = 8;      // 0..255 duty
constexpr uint32_t DRIVE_WATCHDOG_MS = 650;    // Auto-stop if drive stream stops

// --- DRV8833 #2: 28BYJ-48 Stepper Motor (Bipolar Mod / Dual H-Bridge) ---
constexpr int  STEPPER_A1          = 5;  // DRV8833 #2 AIN1 -> Coil A+ (Pembe)
constexpr int  STEPPER_A2          = 6;  // DRV8833 #2 AIN2 -> Coil A- (Turuncu)
constexpr int  STEPPER_B1          = 7;  // DRV8833 #2 BIN1 -> Coil B+ (Sari)
constexpr int  STEPPER_B2          = 10; // DRV8833 #2 BIN2 -> Coil B- (Mavi)

constexpr bool STEPPER_INVERT      = false;

// 28BYJ-48 full-step (2-phase on, max torque for carrying a phone) = 2048 steps / 360°
constexpr int32_t  STEPPER_STEPS_PER_REV = 2048;
constexpr uint32_t STEPPER_STEP_DELAY_US = 2000;  // ~0.34s per 30° turn (crisp & smooth)

// --- 360° Photo Tour Settings (T key) ---
constexpr uint8_t  TOUR_PHOTO_COUNT      = 12;    // 12 x 30° = 360°
constexpr uint32_t TOUR_SETTLE_MS        = 450;   // Brief settle before snapping
constexpr uint32_t TOUR_CAPTURE_WAIT_MS  = 650;   // Wait for instant WebRTC photo capture

// --- Firmware Version & BLE GATT Bridge (Android Phone <-> 2cm ESP32-C3 Mini) ---
constexpr const char* FIRMWARE_VERSION     = "2.0.0";
constexpr const char* BLE_DEVICE_NAME      = "BOND-ROBOT";
constexpr const char* BLE_SERVICE_UUID     = "b0070000-1962-4007-b007-000000000001";
constexpr const char* BLE_CHAR_RX_UUID     = "b0070001-1962-4007-b007-000000000001";
constexpr const char* BLE_CHAR_TX_UUID     = "b0070002-1962-4007-b007-000000000001";
constexpr const char* BLE_CHAR_OTA_UUID    = "b0070003-1962-4007-b007-000000000001";

constexpr uint32_t STATUS_PUSH_INTERVAL_MS = 1000;

}  // namespace BondConfig
