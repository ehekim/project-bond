#include "motors.h"

#include <Arduino.h>
#include "config.h"

namespace {

int16_t clampSpeed(int16_t v) {
  if (v > 255) return 255;
  if (v < -255) return -255;
  return v;
}

}  // namespace

void BondMotors::begin() {
  ledcAttach(BondConfig::MOTOR_LEFT_IN1,  BondConfig::MOTOR_PWM_FREQ, BondConfig::MOTOR_PWM_BITS);
  ledcAttach(BondConfig::MOTOR_LEFT_IN2,  BondConfig::MOTOR_PWM_FREQ, BondConfig::MOTOR_PWM_BITS);
  ledcAttach(BondConfig::MOTOR_RIGHT_IN1, BondConfig::MOTOR_PWM_FREQ, BondConfig::MOTOR_PWM_BITS);
  ledcAttach(BondConfig::MOTOR_RIGHT_IN2, BondConfig::MOTOR_PWM_FREQ, BondConfig::MOTOR_PWM_BITS);
  stop();
}

void BondMotors::applyChannel(int pin1, int pin2, int16_t speed, bool invert) {
  int16_t s = invert ? static_cast<int16_t>(-speed) : speed;
  if (s > 0) {
    ledcWrite(pin1, static_cast<uint32_t>(s));
    ledcWrite(pin2, 0);
  } else if (s < 0) {
    ledcWrite(pin1, 0);
    ledcWrite(pin2, static_cast<uint32_t>(-s));
  } else {
    ledcWrite(pin1, 0);
    ledcWrite(pin2, 0);
  }
}

void BondMotors::setSpeed(int16_t left, int16_t right) {
  left_speed_       = clampSpeed(left);
  right_speed_      = clampSpeed(right);
  last_cmd_ms_      = millis();
  watchdog_tripped_ = false;

  applyChannel(BondConfig::MOTOR_LEFT_IN1,  BondConfig::MOTOR_LEFT_IN2,  left_speed_,  BondConfig::MOTOR_LEFT_INVERT);
  applyChannel(BondConfig::MOTOR_RIGHT_IN1, BondConfig::MOTOR_RIGHT_IN2, right_speed_, BondConfig::MOTOR_RIGHT_INVERT);
}

void BondMotors::stop() {
  left_speed_  = 0;
  right_speed_ = 0;
  applyChannel(BondConfig::MOTOR_LEFT_IN1,  BondConfig::MOTOR_LEFT_IN2,  0, false);
  applyChannel(BondConfig::MOTOR_RIGHT_IN1, BondConfig::MOTOR_RIGHT_IN2, 0, false);
}

void BondMotors::feedWatchdog() {
  last_cmd_ms_ = millis();
}

bool BondMotors::update() {
  if (!isMoving()) {
    return false;
  }
  if ((millis() - last_cmd_ms_) >= BondConfig::DRIVE_WATCHDOG_MS) {
    stop();
    watchdog_tripped_ = true;
    return true;
  }
  return false;
}
