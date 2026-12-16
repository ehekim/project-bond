#include "stepper.h"

#include <Arduino.h>
#include <math.h>
#include "config.h"

namespace {

constexpr uint8_t STEP_SEQ[4][4] = {
    {1, 0, 1, 0},
    {0, 1, 1, 0},
    {0, 1, 0, 1},
    {1, 0, 0, 1},
};

}  // namespace

void BondTurret::begin() {
  pinMode(BondConfig::STEPPER_A1, OUTPUT);
  pinMode(BondConfig::STEPPER_A2, OUTPUT);
  pinMode(BondConfig::STEPPER_B1, OUTPUT);
  pinMode(BondConfig::STEPPER_B2, OUTPUT);
  deenergize();
  photo_total_ = BondConfig::TOUR_PHOTO_COUNT;
}

void BondTurret::applyPhase(uint8_t phase) {
  const uint8_t p = phase & 0x03;
  digitalWrite(BondConfig::STEPPER_A1, STEP_SEQ[p][0]);
  digitalWrite(BondConfig::STEPPER_A2, STEP_SEQ[p][1]);
  digitalWrite(BondConfig::STEPPER_B1, STEP_SEQ[p][2]);
  digitalWrite(BondConfig::STEPPER_B2, STEP_SEQ[p][3]);
  energized_ = true;
}

void BondTurret::deenergize() {
  digitalWrite(BondConfig::STEPPER_A1, LOW);
  digitalWrite(BondConfig::STEPPER_A2, LOW);
  digitalWrite(BondConfig::STEPPER_B1, LOW);
  digitalWrite(BondConfig::STEPPER_B2, LOW);
  energized_ = false;
}

void BondTurret::stepOnce(int8_t dir) {
  const int8_t actual_dir = BondConfig::STEPPER_INVERT ? static_cast<int8_t>(-dir) : dir;
  if (actual_dir > 0) {
    phase_idx_ = static_cast<uint8_t>((phase_idx_ + 1) & 0x03);
  } else {
    phase_idx_ = static_cast<uint8_t>((phase_idx_ + 3) & 0x03);
  }
  applyPhase(phase_idx_);
  current_steps_ += dir;
}

int32_t BondTurret::tourStepTarget(uint8_t stop_number) const {
  const double exact = (static_cast<double>(stop_number) * BondConfig::STEPPER_STEPS_PER_REV) /
                       static_cast<double>(photo_total_);
  return tour_origin_steps_ + static_cast<int32_t>(lround(exact));
}

void BondTurret::nudgeDegrees(int16_t degrees) {
  if (isTourRunning()) {
    return;
  }
  const double exact = (static_cast<double>(degrees) * BondConfig::STEPPER_STEPS_PER_REV) / 360.0;
  // Accumulate onto target_steps_ so repeated Q/E presses land on exact 30° increments!
  target_steps_ += static_cast<int32_t>(lround(exact));
  last_step_us_ = micros();
}

void BondTurret::startTour() {
  tour_origin_steps_ = current_steps_;
  photo_index_       = 0;
  photo_total_       = BondConfig::TOUR_PHOTO_COUNT;
  tour_state_        = TOUR_ROTATING;
  state_enter_ms_    = millis();
  target_steps_      = tourStepTarget(1);
  last_step_us_      = micros();
}

void BondTurret::abortTour() {
  const bool was_running = isTourRunning();
  target_steps_ = current_steps_;
  deenergize();
  if (was_running) {
    tour_state_ = TOUR_ABORTED;
  }
}

bool BondTurret::isTourRunning() const {
  return tour_state_ == TOUR_ROTATING ||
         tour_state_ == TOUR_SETTLING ||
         tour_state_ == TOUR_CAPTURING;
}

int16_t BondTurret::currentAngleDeg() const {
  int32_t rel = (current_steps_ - tour_origin_steps_) % BondConfig::STEPPER_STEPS_PER_REV;
  if (rel < 0) {
    rel += BondConfig::STEPPER_STEPS_PER_REV;
  }
  const double deg = (static_cast<double>(rel) * 360.0) / static_cast<double>(BondConfig::STEPPER_STEPS_PER_REV);
  int16_t rounded = static_cast<int16_t>(lround(deg));
  if (rounded >= 360) rounded = 0;
  return rounded;
}

bool BondTurret::update() {
  if (current_steps_ != target_steps_) {
    const uint32_t now_us = micros();
    if ((now_us - last_step_us_) >= BondConfig::STEPPER_STEP_DELAY_US) {
      last_step_us_ = now_us;
      stepOnce((target_steps_ > current_steps_) ? 1 : -1);
    }
    return false;
  }

  if (!isTourRunning()) {
    if (energized_) {
      deenergize();
      return true;  // Notify final angle once nudge completes
    }
    return false;
  }

  const uint32_t now_ms = millis();
  switch (tour_state_) {
    case TOUR_ROTATING:
      tour_state_     = TOUR_SETTLING;
      state_enter_ms_ = now_ms;
      return false;

    case TOUR_SETTLING:
      if ((now_ms - state_enter_ms_) >= BondConfig::TOUR_SETTLE_MS) {
        photo_index_++;
        tour_state_     = TOUR_CAPTURING;
        state_enter_ms_ = now_ms;
        return true;  // Android phone snaps high-res photo right now!
      }
      return false;

    case TOUR_CAPTURING:
      if ((now_ms - state_enter_ms_) >= BondConfig::TOUR_CAPTURE_WAIT_MS) {
        if (photo_index_ >= photo_total_) {
          tour_state_ = TOUR_DONE;
          deenergize();
          return true;
        }
        tour_state_     = TOUR_ROTATING;
        state_enter_ms_ = now_ms;
        target_steps_   = tourStepTarget(photo_index_ + 1);
        last_step_us_   = micros();
      }
      return false;

    default:
      return false;
  }
}
