#pragma once

#include <stdint.h>
#include "bond_protocol.h"

class BondTurret {
 public:
  void begin();

  // Manual relative move in degrees (Q = -30, E = +30)
  void nudgeDegrees(int16_t degrees);

  // Start automatic 12-photo x 30-degree 360° tour (T key)
  void startTour();

  // Immediately stop stepper & abort any active tour
  void abortTour();

  // Call frequently in loop(); returns true whenever a tour milestone occurs (phone snaps on TOUR_CAPTURING!)
  bool update();

  void deenergize();

  bool          isBusy() const { return current_steps_ != target_steps_; }
  bool          isTourRunning() const;
  BondTourState tourState() const { return tour_state_; }
  uint8_t       photoIndex() const { return photo_index_; }
  uint8_t       photoTotal() const { return photo_total_; }
  int16_t       currentAngleDeg() const;

 private:
  void applyPhase(uint8_t phase);
  void stepOnce(int8_t dir);
  int32_t tourStepTarget(uint8_t stop_number) const;

  int32_t       current_steps_     = 0;
  int32_t       target_steps_      = 0;
  int32_t       tour_origin_steps_ = 0;
  uint8_t       phase_idx_         = 0;
  uint32_t      last_step_us_      = 0;
  bool          energized_         = false;

  BondTourState tour_state_        = TOUR_IDLE;
  uint8_t       photo_index_       = 0;
  uint8_t       photo_total_       = 12;
  uint32_t      state_enter_ms_    = 0;
};
