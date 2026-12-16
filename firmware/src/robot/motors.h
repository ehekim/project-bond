#pragma once

#include <stdint.h>

class BondMotors {
 public:
  void begin();
  void setSpeed(int16_t left, int16_t right);
  void stop();
  void feedWatchdog();

  // Returns true if watchdog just triggered an automatic stop
  bool update();

  int16_t leftSpeed() const { return left_speed_; }
  int16_t rightSpeed() const { return right_speed_; }
  bool    isMoving() const { return left_speed_ != 0 || right_speed_ != 0; }
  bool    watchdogTripped() const { return watchdog_tripped_; }

 private:
  void applyChannel(int pin1, int pin2, int16_t speed, bool invert);

  int16_t  left_speed_       = 0;
  int16_t  right_speed_      = 0;
  uint32_t last_cmd_ms_      = 0;
  bool     watchdog_tripped_ = false;
};
