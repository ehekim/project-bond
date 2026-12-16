// ============================================================================
// BOND Bridge Firmware — Big ESP32 (PC USB Serial <-> ESP-NOW Transceiver)
// ============================================================================

#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <string.h>
#include <stdlib.h>

#include "bond_protocol.h"

namespace {

constexpr int      LED_PIN              = 2;     // Standard ESP32 DevKit blue LED
constexpr uint32_t SERIAL_BAUD          = 115200;
constexpr uint32_t DISCOVERY_INTERVAL   = 1500;  // ms while searching for Bond
constexpr uint32_t LINK_ALIVE_TIMEOUT   = 5000;  // ms before link LED returns to blink
constexpr size_t   RX_QUEUE_CAPACITY    = 12;
constexpr size_t   LINE_BUF_CAPACITY    = 128;

const uint8_t BROADCAST_MAC[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

struct RxItem {
  BondPacket pkt;
  uint8_t    src_mac[6];
  int8_t     rssi;
  uint32_t   rx_time_ms;
};

portMUX_TYPE g_rx_mux = portMUX_INITIALIZER_UNLOCKED;
RxItem       g_rx_queue[RX_QUEUE_CAPACITY];
volatile uint8_t g_rx_head = 0;
volatile uint8_t g_rx_tail = 0;

bool     g_robot_paired       = false;
uint8_t  g_robot_mac[6]       = {0};
uint16_t g_tx_seq             = 0;
uint32_t g_tx_ok              = 0;
uint32_t g_tx_fail            = 0;
uint32_t g_rx_count           = 0;
uint32_t g_last_rx_ms         = 0;
uint32_t g_last_discover_ms   = 0;

volatile uint32_t g_cb_tx_ok   = 0;
volatile uint32_t g_cb_tx_fail = 0;

char   g_line_buf[LINE_BUF_CAPACITY];
size_t g_line_len = 0;

void formatMac(const uint8_t* mac, char* out, size_t out_len) {
  snprintf(out, out_len, "%02X:%02X:%02X:%02X:%02X:%02X",
           mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

bool addPeerIfNeeded(const uint8_t* mac) {
  if (esp_now_is_peer_exist(mac)) {
    return true;
  }
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, mac, 6);
  peer.channel = BOND_WIFI_CHANNEL;
  peer.ifidx   = WIFI_IF_STA;
  peer.encrypt = false;
  return esp_now_add_peer(&peer) == ESP_OK;
}

void onDataSent(const esp_now_send_info_t* /*tx_info*/, esp_now_send_status_t status) {
  if (status == ESP_NOW_SEND_SUCCESS) {
    g_cb_tx_ok = g_cb_tx_ok + 1;
  } else {
    g_cb_tx_fail = g_cb_tx_fail + 1;
  }
}

void onDataRecv(const esp_now_recv_info_t* info, const uint8_t* data, int len) {
  BondPacket pkt;
  if (!bond_validate_packet(data, len, pkt)) {
    return;
  }
  if (pkt.role != BOND_ROLE_ROBOT) {
    return;
  }

  int8_t rssi = -127;
  if (info && info->rx_ctrl) {
    rssi = static_cast<int8_t>(info->rx_ctrl->rssi);
  }

  portENTER_CRITICAL_ISR(&g_rx_mux);
  uint8_t next_head = static_cast<uint8_t>((g_rx_head + 1) % RX_QUEUE_CAPACITY);
  if (next_head != g_rx_tail) {
    g_rx_queue[g_rx_head].pkt        = pkt;
    if (info && info->src_addr) {
      memcpy(g_rx_queue[g_rx_head].src_mac, info->src_addr, 6);
    } else {
      memset(g_rx_queue[g_rx_head].src_mac, 0, 6);
    }
    g_rx_queue[g_rx_head].rssi       = rssi;
    g_rx_queue[g_rx_head].rx_time_ms = millis();
    g_rx_head = next_head;
  }
  portEXIT_CRITICAL_ISR(&g_rx_mux);
}

bool sendToRobot(BondPacket& pkt, BondMsgType type, bool force_broadcast = false) {
  bond_finalize_packet(pkt, BOND_ROLE_BRIDGE, type, ++g_tx_seq);
  const uint8_t* target = (!force_broadcast && g_robot_paired) ? g_robot_mac : BROADCAST_MAC;
  esp_err_t err = esp_now_send(target, reinterpret_cast<const uint8_t*>(&pkt), sizeof(BondPacket));
  if (err != ESP_OK) {
    Serial.printf("{\"event\":\"tx_err\",\"type\":%u,\"code\":%d}\n",
                  static_cast<unsigned>(type), static_cast<int>(err));
    return false;
  }
  return true;
}

void sendPing() {
  BondPacket pkt = {};
  pkt.timestamp_ms = millis();
  sendToRobot(pkt, MSG_PING, !g_robot_paired);
}

void printBridgeInfo() {
  uint8_t my_mac[6] = {0};
  esp_wifi_get_mac(WIFI_IF_STA, my_mac);
  char my_str[18];
  char rob_str[18];
  formatMac(my_mac, my_str, sizeof(my_str));
  formatMac(g_robot_mac, rob_str, sizeof(rob_str));

  g_tx_ok   = g_cb_tx_ok;
  g_tx_fail = g_cb_tx_fail;

  Serial.printf(
      "{\"event\":\"info\",\"mac\":\"%s\",\"channel\":%u,\"paired\":%s,"
      "\"robot_mac\":\"%s\",\"tx_ok\":%lu,\"tx_fail\":%lu,\"rx_count\":%lu}\n",
      my_str,
      static_cast<unsigned>(BOND_WIFI_CHANNEL),
      g_robot_paired ? "true" : "false",
      g_robot_paired ? rob_str : "",
      static_cast<unsigned long>(g_tx_ok),
      static_cast<unsigned long>(g_tx_fail),
      static_cast<unsigned long>(g_rx_count));
}

void emitTelemetryJson(const char* event_name, const RxItem& item) {
  const BondPacket& p = item.pkt;
  long rtt_ms = -1;
  if (p.type == MSG_PONG && p.timestamp_ms > 0) {
    uint32_t diff = item.rx_time_ms - p.timestamp_ms;
    if (diff < 60000) {
      rtt_ms = static_cast<long>(diff);
    }
  }

  char rob_str[18];
  formatMac(item.src_mac, rob_str, sizeof(rob_str));

  Serial.printf(
      "{\"event\":\"%s\",\"robot_mac\":\"%s\",\"seq\":%u,\"rtt_ms\":%ld,"
      "\"bridge_rssi\":%d,\"robot_rssi\":%d,"
      "\"left\":%d,\"right\":%d,\"angle\":%d,"
      "\"tour_state\":%u,\"photo_index\":%u,\"photo_total\":%u,"
      "\"ble\":%s,\"motors\":%s,\"stepper\":%s,\"tour_running\":%s,\"watchdog\":%s}\n",
      event_name,
      rob_str,
      static_cast<unsigned>(p.seq),
      rtt_ms,
      static_cast<int>(item.rssi),
      static_cast<int>(p.robot_rssi),
      static_cast<int>(p.left_speed),
      static_cast<int>(p.right_speed),
      static_cast<int>(p.arg_i16),
      static_cast<unsigned>(p.tour_state),
      static_cast<unsigned>(p.photo_index),
      static_cast<unsigned>(p.photo_total),
      (p.flags & FLAG_BLE_CONNECTED) ? "true" : "false",
      (p.flags & FLAG_MOTORS_ACTIVE) ? "true" : "false",
      (p.flags & FLAG_STEPPER_BUSY)  ? "true" : "false",
      (p.flags & FLAG_TOUR_RUNNING)  ? "true" : "false",
      (p.flags & FLAG_WATCHDOG_STOP) ? "true" : "false");
}

void handleSerialCommand(char* line) {
  // Trim trailing whitespace
  size_t len = strlen(line);
  while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n' || line[len - 1] == ' ')) {
    line[--len] = '\0';
  }
  if (len == 0) {
    return;
  }

  if (strcmp(line, "INFO") == 0) {
    printBridgeInfo();
    return;
  }

  if (strcmp(line, "PING") == 0) {
    sendPing();
    return;
  }

  if (strncmp(line, "DRIVE ", 6) == 0) {
    int left = 0;
    int right = 0;
    if (sscanf(line + 6, "%d %d", &left, &right) == 2) {
      if (left < -255) left = -255;
      if (left > 255) left = 255;
      if (right < -255) right = -255;
      if (right > 255) right = 255;
      BondPacket pkt = {};
      pkt.left_speed   = static_cast<int16_t>(left);
      pkt.right_speed  = static_cast<int16_t>(right);
      pkt.timestamp_ms = millis();
      sendToRobot(pkt, MSG_DRIVE);
    } else {
      Serial.println("{\"event\":\"error\",\"msg\":\"bad_drive_args\"}");
    }
    return;
  }

  if (strcmp(line, "STOP") == 0) {
    BondPacket pkt = {};
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_STOP);
    return;
  }

  if (strcmp(line, "TOUR") == 0) {
    BondPacket pkt = {};
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_START_TOUR);
    return;
  }

  if (strcmp(line, "ABORT") == 0) {
    BondPacket pkt = {};
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_ABORT_TOUR);
    return;
  }

  if (strcmp(line, "PHOTO") == 0) {
    BondPacket pkt = {};
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_SINGLE_PHOTO);
    return;
  }

  if (strncmp(line, "NUDGE ", 6) == 0) {
    int deg = atoi(line + 6);
    if (deg < -360) deg = -360;
    if (deg > 360) deg = 360;
    BondPacket pkt = {};
    pkt.arg_i16      = static_cast<int16_t>(deg);
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_STEPPER_NUDGE);
    return;
  }

  if (strcmp(line, "STATUS") == 0) {
    BondPacket pkt = {};
    pkt.timestamp_ms = millis();
    sendToRobot(pkt, MSG_GET_STATUS);
    return;
  }

  if (strcmp(line, "UNPAIR") == 0) {
    if (g_robot_paired && esp_now_is_peer_exist(g_robot_mac)) {
      esp_now_del_peer(g_robot_mac);
    }
    g_robot_paired = false;
    memset(g_robot_mac, 0, sizeof(g_robot_mac));
    Serial.println("{\"event\":\"unpaired\"}");
    return;
  }

  Serial.printf("{\"event\":\"error\",\"msg\":\"unknown_cmd\",\"cmd\":\"%s\"}\n", line);
}

void processRxQueue() {
  while (true) {
    RxItem item;
    bool has_item = false;

    portENTER_CRITICAL(&g_rx_mux);
    if (g_rx_tail != g_rx_head) {
      item = g_rx_queue[g_rx_tail];
      g_rx_tail = static_cast<uint8_t>((g_rx_tail + 1) % RX_QUEUE_CAPACITY);
      has_item = true;
    }
    portEXIT_CRITICAL(&g_rx_mux);

    if (!has_item) {
      break;
    }

    g_rx_count++;
    g_last_rx_ms = item.rx_time_ms;

    // Auto-pair with Bond robot on first valid packet
    if (!g_robot_paired || memcmp(g_robot_mac, item.src_mac, 6) != 0) {
      if (g_robot_paired && esp_now_is_peer_exist(g_robot_mac)) {
        esp_now_del_peer(g_robot_mac);
      }
      memcpy(g_robot_mac, item.src_mac, 6);
      if (addPeerIfNeeded(g_robot_mac)) {
        g_robot_paired = true;
        char mac_str[18];
        formatMac(g_robot_mac, mac_str, sizeof(mac_str));
        Serial.printf("{\"event\":\"paired\",\"robot_mac\":\"%s\"}\n", mac_str);
      }
    }

    const char* ev = "status";
    if (item.pkt.type == MSG_PONG) {
      ev = "pong";
    } else if (item.pkt.type == MSG_TOUR_EVENT) {
      ev = "tour_event";
    }
    emitTelemetryJson(ev, item);
  }
}

void updateStatusLed() {
  const uint32_t now = millis();
  if (g_robot_paired && (now - g_last_rx_ms) < LINK_ALIVE_TIMEOUT) {
    digitalWrite(LED_PIN, HIGH);
  } else {
    // Slow blink while searching / idle
    digitalWrite(LED_PIN, ((now / 450) % 2 == 0) ? HIGH : LOW);
  }
}

}  // namespace

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);

  Serial.begin(SERIAL_BAUD);
  delay(300);

  WiFi.mode(WIFI_STA);
  WiFi.disconnect(false, true);
  esp_wifi_set_ps(WIFI_PS_NONE);  // 100% awake receiver for maximum indoor range
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_LR);  // True Espressif Long Range PHY (+10-15 dB)
  esp_wifi_set_channel(BOND_WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  WiFi.setTxPower(WIFI_POWER_19_5dBm);  // Big ESP32 DevKit full TX power

  if (esp_now_init() != ESP_OK) {
    Serial.println("{\"event\":\"error\",\"msg\":\"esp_now_init_failed\"}");
    while (true) {
      digitalWrite(LED_PIN, !digitalRead(LED_PIN));
      delay(120);
    }
  }

  esp_now_register_send_cb(onDataSent);
  esp_now_register_recv_cb(onDataRecv);
  addPeerIfNeeded(BROADCAST_MAC);

  uint8_t my_mac[6] = {0};
  esp_wifi_get_mac(WIFI_IF_STA, my_mac);
  char mac_str[18];
  formatMac(my_mac, mac_str, sizeof(mac_str));

  Serial.printf("{\"event\":\"bridge_ready\",\"mac\":\"%s\",\"channel\":%u}\n",
                mac_str, static_cast<unsigned>(BOND_WIFI_CHANNEL));
}

void loop() {
  // 1. Read incoming USB serial commands from PC
  while (Serial.available() > 0) {
    char c = static_cast<char>(Serial.read());
    if (c == '\n') {
      g_line_buf[g_line_len] = '\0';
      handleSerialCommand(g_line_buf);
      g_line_len = 0;
    } else if (c != '\r') {
      if (g_line_len < LINE_BUF_CAPACITY - 1) {
        g_line_buf[g_line_len++] = c;
      }
    }
  }

  // 2. Drain packets received from Bond robot over ESP-NOW
  processRxQueue();

  // 3. Auto-discover Bond periodically when unpaired
  const uint32_t now = millis();
  if (!g_robot_paired && (now - g_last_discover_ms) >= DISCOVERY_INTERVAL) {
    g_last_discover_ms = now;
    sendPing();
  }

  // 4. Update LED indicator
  updateStatusLed();
  delay(2);
}
