#pragma once

#include <stdint.h>
#include <stddef.h>

// ============================================================================
// BOND Robot — Shared ESP-NOW Binary Protocol (Bridge ESP32 <-> Robot ESP32-C3)
// ============================================================================

static constexpr uint8_t  BOND_MAGIC[4]     = {'B', 'O', 'N', 'D'};
static constexpr uint8_t  BOND_PROTO_VER    = 1;
static constexpr uint8_t  BOND_WIFI_CHANNEL = 6;

static constexpr uint8_t  BOND_ROLE_BRIDGE  = 1;
static constexpr uint8_t  BOND_ROLE_ROBOT   = 2;

enum BondMsgType : uint8_t {
  // Bridge -> Robot commands
  MSG_PING           = 0x01,  // Link health & latency test + auto-pair discovery
  MSG_DRIVE          = 0x02,  // Left/right motor speeds (-255..+255)
  MSG_STOP           = 0x03,  // Immediate stop (motors + abort tour if active)
  MSG_START_TOUR     = 0x04,  // Start 12-photo x 30-degree 360° panorama tour (E key)
  MSG_ABORT_TOUR     = 0x05,  // Cancel ongoing 360° tour safely
  MSG_SINGLE_PHOTO   = 0x06,  // Trigger a single Bluetooth camera shutter click
  MSG_STEPPER_NUDGE  = 0x07,  // Rotate stepper by signed degrees (for calibration/testing)
  MSG_GET_STATUS     = 0x08,  // Request immediate status telemetry

  // Robot -> Bridge telemetry / responses
  MSG_PONG           = 0x81,  // Echoes ping timestamp & reports robot state
  MSG_STATUS         = 0x82,  // Full live robot status snapshot
  MSG_TOUR_EVENT     = 0x83,  // Fired on tour start, each photo step, completion, or abort
};

enum BondTourState : uint8_t {
  TOUR_IDLE      = 0,
  TOUR_ROTATING  = 1,
  TOUR_SETTLING  = 2,
  TOUR_CAPTURING = 3,
  TOUR_DONE      = 4,
  TOUR_ABORTED   = 5,
};

enum BondRobotFlags : uint8_t {
  FLAG_BLE_CONNECTED = (1 << 0),  // Phone paired & connected via Bluetooth HID
  FLAG_MOTORS_ACTIVE = (1 << 1),  // Drive wheels currently moving
  FLAG_STEPPER_BUSY  = (1 << 2),  // Turret stepper currently rotating
  FLAG_TOUR_RUNNING  = (1 << 3),  // 12-photo 360° sequence active
  FLAG_WATCHDOG_STOP = (1 << 4),  // Motors were auto-stopped by safety watchdog
};

#pragma pack(push, 1)

struct BondPacket {
  uint8_t  magic[4];       // {'B','O','N','D'}
  uint8_t  version;        // BOND_PROTO_VER
  uint8_t  role;           // BOND_ROLE_BRIDGE or BOND_ROLE_ROBOT
  uint8_t  type;           // BondMsgType
  uint16_t seq;            // Monotonic sequence number

  // Command / Telemetry payload (keep compact for fast ESP-NOW transmission)
  int16_t  left_speed;     // -255..+255 (MSG_DRIVE / MSG_STATUS)
  int16_t  right_speed;    // -255..+255 (MSG_DRIVE / MSG_STATUS)
  int16_t  arg_i16;        // Degrees for STEPPER_NUDGE, or current turret angle (0..360)
  uint32_t timestamp_ms;   // Echoed in PING/PONG for round-trip latency measurement

  // Tour / Robot state fields
  uint8_t  tour_state;     // BondTourState
  uint8_t  photo_index;    // 0..12 completed photos in current tour
  uint8_t  photo_total;    // Default 12
  uint8_t  flags;          // Bitmask of BondRobotFlags
  int8_t   robot_rssi;     // Signal strength as seen by robot (dBm)

  uint8_t  crc8;           // CRC-8 over all preceding bytes
};

#pragma pack(pop)

static_assert(sizeof(BondPacket) <= 250, "BondPacket must fit in single ESP-NOW frame");

inline uint8_t bond_crc8(const uint8_t* data, size_t len) {
  uint8_t crc = 0x00;
  for (size_t i = 0; i < len; ++i) {
    crc ^= data[i];
    for (uint8_t b = 0; b < 8; ++b) {
      crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0x07) : (uint8_t)(crc << 1);
    }
  }
  return crc;
}

inline void bond_finalize_packet(BondPacket& pkt, uint8_t role, BondMsgType type, uint16_t seq) {
  pkt.magic[0] = BOND_MAGIC[0];
  pkt.magic[1] = BOND_MAGIC[1];
  pkt.magic[2] = BOND_MAGIC[2];
  pkt.magic[3] = BOND_MAGIC[3];
  pkt.version  = BOND_PROTO_VER;
  pkt.role     = role;
  pkt.type     = static_cast<uint8_t>(type);
  pkt.seq      = seq;
  pkt.crc8     = bond_crc8(reinterpret_cast<const uint8_t*>(&pkt), sizeof(BondPacket) - 1);
}

inline bool bond_validate_packet(const uint8_t* raw, int len, BondPacket& out) {
  if (!raw || len != static_cast<int>(sizeof(BondPacket))) {
    return false;
  }
  const BondPacket* p = reinterpret_cast<const BondPacket*>(raw);
  if (p->magic[0] != BOND_MAGIC[0] || p->magic[1] != BOND_MAGIC[1] ||
      p->magic[2] != BOND_MAGIC[2] || p->magic[3] != BOND_MAGIC[3]) {
    return false;
  }
  if (p->version != BOND_PROTO_VER) {
    return false;
  }
  const uint8_t expected = bond_crc8(raw, sizeof(BondPacket) - 1);
  if (p->crc8 != expected) {
    return false;
  }
  out = *p;
  return true;
}
