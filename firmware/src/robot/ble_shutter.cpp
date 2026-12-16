#include "ble_shutter.h"

#include <Arduino.h>
#include <NimBLEDevice.h>
#include <string.h>
#include "config.h"

namespace {

constexpr size_t CMD_QUEUE_SIZE = 16;
constexpr size_t CMD_MAX_LEN    = 48;
constexpr size_t OTA_RING_SIZE  = 4096;  // 4 KB lock-protected binary ring for rock-solid BLE OTA

portMUX_TYPE     g_cmd_mux = portMUX_INITIALIZER_UNLOCKED;
char             g_cmd_queue[CMD_QUEUE_SIZE][CMD_MAX_LEN];
volatile uint8_t g_cmd_head = 0;
volatile uint8_t g_cmd_tail = 0;

portMUX_TYPE      g_ota_mux = portMUX_INITIALIZER_UNLOCKED;
uint8_t           g_ota_ring[OTA_RING_SIZE];
volatile uint16_t g_ota_head = 0;
volatile uint16_t g_ota_tail = 0;

volatile bool g_connected          = false;
volatile bool g_just_disconnected  = false;

NimBLECharacteristic* g_tx_char = nullptr;

class BondServerCallbacks : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo) override {
    g_connected = true;
    // Ultra-responsive BLE connection interval: 7.5 ms .. 15 ms for crisp WASD & fast OTA!
    pServer->updateConnParams(connInfo.getConnHandle(), 6, 12, 0, 400);
  }

  void onDisconnect(NimBLEServer* /*pServer*/, NimBLEConnInfo& /*connInfo*/, int /*reason*/) override {
    g_connected         = false;
    g_just_disconnected = true;
    NimBLEDevice::startAdvertising();
  }
};

class BondRxCallbacks : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* pChar, NimBLEConnInfo& /*connInfo*/) override {
    std::string val = pChar->getValue();
    if (val.empty()) {
      return;
    }
    size_t n = val.size();
    if (n >= CMD_MAX_LEN) {
      n = CMD_MAX_LEN - 1;
    }
    portENTER_CRITICAL_ISR(&g_cmd_mux);
    uint8_t next_head = static_cast<uint8_t>((g_cmd_head + 1) % CMD_QUEUE_SIZE);
    if (next_head != g_cmd_tail) {
      memcpy(g_cmd_queue[g_cmd_head], val.data(), n);
      g_cmd_queue[g_cmd_head][n] = '\0';
      g_cmd_head = next_head;
    }
    portEXIT_CRITICAL_ISR(&g_cmd_mux);
  }
};

class BondOtaCallbacks : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* pChar, NimBLEConnInfo& /*connInfo*/) override {
    std::string val = pChar->getValue();
    if (val.empty()) {
      return;
    }
    const uint8_t* ptr = reinterpret_cast<const uint8_t*>(val.data());
    const size_t len = val.size();
    portENTER_CRITICAL_ISR(&g_ota_mux);
    for (size_t i = 0; i < len; ++i) {
      uint16_t next = static_cast<uint16_t>((g_ota_head + 1) % OTA_RING_SIZE);
      if (next == g_ota_tail) {
        break;  // Buffer full; flow control keeps us well below this
      }
      g_ota_ring[g_ota_head] = ptr[i];
      g_ota_head = next;
    }
    portEXIT_CRITICAL_ISR(&g_ota_mux);
  }
};

BondServerCallbacks g_server_cbs;
BondRxCallbacks     g_rx_cbs;
BondOtaCallbacks    g_ota_cbs;

}  // namespace

void BondBleBridge::begin() {
  NimBLEDevice::init(BondConfig::BLE_DEVICE_NAME);
  NimBLEDevice::setMTU(247);
  NimBLEDevice::setPower(ESP_PWR_LVL_P9);

  NimBLEServer* server = NimBLEDevice::createServer();
  server->setCallbacks(&g_server_cbs);

  NimBLEService* service = server->createService(BondConfig::BLE_SERVICE_UUID);

  NimBLECharacteristic* rx_char = service->createCharacteristic(
      BondConfig::BLE_CHAR_RX_UUID,
      NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
  rx_char->setCallbacks(&g_rx_cbs);

  g_tx_char = service->createCharacteristic(
      BondConfig::BLE_CHAR_TX_UUID,
      NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::NOTIFY);
  g_tx_char->setValue("{\"ok\":1}");

  NimBLECharacteristic* ota_char = service->createCharacteristic(
      BondConfig::BLE_CHAR_OTA_UUID,
      NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
  ota_char->setCallbacks(&g_ota_cbs);

  service->start();

  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(BondConfig::BLE_SERVICE_UUID);
  adv->setName(BondConfig::BLE_DEVICE_NAME);
  adv->enableScanResponse(true);
  adv->start();
}

bool BondBleBridge::isConnected() const {
  return g_connected;
}

bool BondBleBridge::popCommand(char* out_buf, size_t max_len) {
  if (!out_buf || max_len == 0) {
    return false;
  }
  bool ok = false;
  portENTER_CRITICAL(&g_cmd_mux);
  if (g_cmd_tail != g_cmd_head) {
    strncpy(out_buf, g_cmd_queue[g_cmd_tail], max_len - 1);
    out_buf[max_len - 1] = '\0';
    g_cmd_tail = static_cast<uint8_t>((g_cmd_tail + 1) % CMD_QUEUE_SIZE);
    ok = true;
  }
  portEXIT_CRITICAL(&g_cmd_mux);
  return ok;
}

size_t BondBleBridge::popOtaBytes(uint8_t* out_buf, size_t max_len) {
  if (!out_buf || max_len == 0) {
    return 0;
  }
  size_t count = 0;
  portENTER_CRITICAL(&g_ota_mux);
  while (count < max_len && g_ota_tail != g_ota_head) {
    out_buf[count++] = g_ota_ring[g_ota_tail];
    g_ota_tail = static_cast<uint16_t>((g_ota_tail + 1) % OTA_RING_SIZE);
  }
  portEXIT_CRITICAL(&g_ota_mux);
  return count;
}

void BondBleBridge::clearOtaBuffer() {
  portENTER_CRITICAL(&g_ota_mux);
  g_ota_head = 0;
  g_ota_tail = 0;
  portEXIT_CRITICAL(&g_ota_mux);
}

void BondBleBridge::notifyTelemetry(const char* json_str) {
  if (!g_connected || g_tx_char == nullptr || !json_str) {
    return;
  }
  g_tx_char->setValue(reinterpret_cast<const uint8_t*>(json_str), strlen(json_str));
  g_tx_char->notify();
}

bool BondBleBridge::consumeDisconnectFlag() {
  if (g_just_disconnected) {
    g_just_disconnected = false;
    return true;
  }
  return false;
}
