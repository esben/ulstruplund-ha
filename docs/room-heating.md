# Room heating: floor heating and radiators together (design)

Status: implemented (radiator loop in 0.3.0, floor loop after 0.3.1); see the
README for the user documentation.

## Goal

The office is heated by two floor heating loops (`floor_heating`, predictive
control) and four radiators under the windows, each with a Shelly BLU TRV
(ZHA). The radiators have so far worked on their own, each with its own
built-in sensor, without knowing about the floor heating.

Requirements:

1. **The floor is always warm.** The floor never goes below a comfort
   minimum, which can be changed in the UI (e.g. lower in summer).
2. **The radiators never close completely** while it is cold or windy
   outside, because otherwise cold air drops down from the windows. The
   minimum valve position is set per radiator (maybe only 2 of the 4 need
   one), and depends on the outdoor temperature and wind speed.
3. **The floor is the preferred heat source.** It carries the steady load;
   the radiators handle quick changes (sun, cold mornings, an open door)
   and the draught.
4. **The room is kept at a target temperature**, measured by a room sensor
   and not by the TRVs' built-in sensors. The TRVs sit between a hot radiator
   and a cold window, so their readings say little about the room.

If the room is too warm while the floor is at its comfort minimum and the
radiators are at their draught minimum, nothing more is done: warm feet and
no draught win over the room target.

## Why the integration controls the valves directly

- ZHA cannot send an external temperature to the TRVs. The TRV's Zigbee
  clusters only provide the setpoint, a temperature offset, manual mode
  (cluster `0xFC24`, attribute `0x0000`) and the valve position (`0xFC24`,
  `0x0001`). Shelly's own link between an H&T sensor and the TRV runs over
  Bluetooth through a BLU Gateway Gen3.
- In their normal (auto) mode, the TRVs close completely when they reach
  their setpoint. No setpoint or offset makes them stay open at a minimum,
  which requirement 2 needs.
- Better Thermostat was considered. It solves requirement 4, but not 1–3,
  and would put a second layer between this integration and the TRVs.

So the TRVs are put in **manual mode** and this integration sets their
**valve position**.

## Overview

A new `room_heating` entry creates a climate entity for the room. Two control
loops run in it:

```
                 room target
                     │
   room sensor ──► Radiator loop (PI, every minute) ──► demand u (0–100 %)
                     │                                       │
                     │        draught minimum per radiator ──┤ (weather)
                     │                                       ▼
                     │                       TRV i position = max(u, min_i)
                     │
                     └─► Floor loop (every 2 h) ──► floor setpoint
                          from the radiator excess       │ (between comfort
                          and the room temperature       │  minimum and max)
                                                         ▼
                                        climate.office_floor_loop_1/2
                                        (predictive control, as today)
```

- **Radiator loop, fast:** keeps the room at the target with a PI controller
  on the room temperature. Each radiator opens at least to its draught
  minimum.
- **Floor loop, slow:** moves the floor setpoint so that the radiators go back
  to their minimum. If the radiators keep working above their minimum, the
  floor setpoint goes up. If they are at their minimum and the room is still
  too warm, it goes down, but never below the comfort minimum. Control
  engineers call this *mid-ranging*: the slow, preferred heat source takes
  over the steady part of what the fast one is doing.

The floor thermostats keep their own predictive control and safety logic
(reverse flow, cold inflow, unavailable sensors). The room controller only
changes their setpoint.

## Configuration

```yaml
ulstruplund:
  room_heating:
    - id: office
      name: Office heating
      room_temp:                       # first available one is used
        - sensor.office_rtd_room_temperature
        - sensor.shelly_blu_h_t_display_zb_temperature
      target: 22.5
      weather: weather.forecast_home
      heat_source_temp: sensor.boiler_temperature
      floor:
        thermostats:
          - climate.office_floor_loop_1
          - climate.office_floor_loop_2
        comfort_min: 32
        max: 33
      radiators:
        - trv: office_trv_1
          draught_min: 8
        - trv: office_trv_2
          draught_min: 8
        - trv: office_trv_3
          draught_min: 0
        - trv: office_trv_4
          draught_min: 0
```

`trv` is the TRV's object id: its entities are `climate.<trv>`,
`switch.<trv>_manual_mode` and `number.<trv>_valve_position`. TRV 1 and 2
are close to the desk, so they get a draught minimum; nothing is close to
TRV 3 and 4. The 8 % is a starting point.

| Option | Default | |
|---|---|---|
| `id` | required | Stable identifier, used for the unique_ids |
| `name` | `id` | Name of the climate entity and the prefix of the number entities |
| `room_temp` | required | One or more room temperature sensors; the first available one is used |
| `target` | 21.0 | Initial room target (the restored value wins after the first start) |
| `weather` | none | Weather entity for the outdoor temperature and wind speed; without it, the draught minimum is always `draught_min` |
| `heat_source_temp` | none | Boiler temperature; below `heat_source_min` the radiators are closed |
| `heat_source_min` | 50 | Boiler temperature below which the water cannot heat the room, °C |
| `floor.thermostats` | required | Floor thermostats (`floor_heating` entries) whose setpoint is controlled |
| `floor.comfort_min` | required | Initial comfort minimum for the floor, °C |
| `floor.max` | required | Highest floor setpoint, °C |
| `floor.step` | 0.2 | Floor setpoint change per step, °C |
| `floor.interval` | 02:00:00 | Minimum time between floor setpoint changes |
| `floor.raise_above` | 15 | Raise the floor when the radiators' average excess over their minimum is above this, % |
| `floor.lower_margin` | 0.3 | Lower the floor when the room is this much above target and the radiators are at their minimum, °C |
| `radiators[].trv` | required | TRV object id |
| `radiators[].draught_min` | 0 | Initial draught minimum at the reference conditions, % |
| `kp` | 20 | Radiator loop gain, % per °C |
| `integral_time` | 01:00:00 | Radiator loop integral time |
| `position_deadband` | 5 | Only write a new position when it differs this much, % |
| `min_write_interval` | 00:05:00 | Minimum time between position writes to one TRV |
| `override_duration` | 02:00:00 | How long a position set with the knob or in the UI is kept |
| `draught_off_temp` | 15 | No draught minimum at or above this outdoor temperature, °C |
| `draught_ref_temp` | 0 | Reference outdoor temperature for `draught_min`, °C |
| `draught_ref_wind` | 5 | Reference wind speed for `draught_min`, m/s |
| `draught_cap` | 30 | Highest draught minimum, % |

The defaults for the radiator loop and the floor loop are first guesses, to
be tuned from the recorded history once it runs.

## Entities

| Entity | |
|---|---|
| `climate.office_heating` | Room target, on/off. Current temperature is the room temperature. |
| `number.office_heating_floor_comfort_minimum` | Comfort minimum for the floor, °C (restored) |
| `number.office_heating_trv_N_draught_minimum` | Draught minimum per radiator at the reference conditions, % (restored) |

The climate entity's attributes show what the controller is doing: the room
sensor used, the radiator demand `u` and its integral, the draught factor and
each radiator's current minimum and position, the floor setpoint, the
radiators' average excess, the time of the last floor change, and a
`control_reason` for each loop (like the floor thermostats do).

As for the floor thermostats, the YAML values are initial values: once
changed in the UI, the restored values win.

## Radiator loop

Every minute (and when the room temperature changes):

```
e = target − room
I = I + e · dt / integral_time · kp         (anti-windup: see below)
u = clamp(kp · e + I, 0, 100)
position_i = max(u, min_i)
```

- **Anti-windup:** the integral is not increased while `u` is at 100 %, and
  not decreased while `u` is at 0 %, so the loop does not keep "owing" heat
  or cold for hours after it has been saturated.
- **One demand for all radiators.** They heat the same room. If one window
  turns out to need more, a per-radiator factor can be added later.
- **Writes are limited** to save the TRVs' batteries: the position (rounded
  to whole percent) is only written when it differs at least
  `position_deadband` from the last written one, and at most every
  `min_write_interval`, except when going to or from the minimum, and for
  the fallbacks below.
- **The TRV's climate entity is not used for control.** In manual mode, ZHA
  shows `climate.<trv>` as `off`; the controller reads
  `switch.<trv>_manual_mode` and `number.<trv>_valve_position` instead.
- **Manual mode is kept on.** When the controller starts, and whenever a
  TRV's `manual_mode` switch is found off (e.g. after a battery change or
  changed on the TRV itself), it is turned on again and the position is
  written.

The valve position is the motor's travel, not the flow. Radiator valves
usually give most of their flow in the first part of the travel, so the gain
is kept low. In auto mode, the TRVs' own control kept the valves between 0 and
17 % on 29 December, which suggests the useful range is mostly the lower part.
A correction curve can be added if the history shows the need.

### Local override with the knob

In manual mode, turning the knob on the TRV changes its valve position, and
the new position is reported to Home Assistant within a minute or two (in
steps of 1 %). The same goes for changing `number.<trv>_valve_position` in the
UI. Either is taken as a wish for that radiator:

- A reported position that differs by more than 2 % from the last one written
  by the controller, and does not follow one of its own writes, starts an
  **override** of that radiator for `override_duration` (default 2 hours).
- During the override, the controller does not write that TRV's position, even
  if it is below the draught minimum: an explicit choice wins. Turning the knob
  again restarts the override time.
- When the override ends, the controller writes its own position again.

The other radiators and the floor loop go on as before. The radiator under
override counts in the floor loop's excess with its actual position, so a
radiator turned up by hand for a long time can raise the floor setpoint a
little; with the 2-hour default, this is hardly noticeable.

## Draught minimum

From the weather entity's temperature and wind speed (converted to m/s),
averaged over the last hour:

```
draught(T, w)  = max(0, draught_off_temp − T) · (1 + w / draught_ref_wind)
factor         = draught(T_out, w) / draught(draught_ref_temp, draught_ref_wind)
min_i          = min(draught_min_i · factor, draught_cap)
```

With the defaults, `draught_min` applies at 0 °C and 5 m/s; it doubles at
−15 °C in the same wind or at 0 °C in a gale of 15 m/s; it goes to zero
towards 15 °C outside. Example: at 5.3 °C and 4.7 m/s (as on 29 December),
the factor is 0.63, so `draught_min: 8` gives 5 %.

met.no's current values come from its forecast model for the location, not
from a weather station; that is precise enough here. Wind direction is not
used at first: the per-radiator minimum already covers the static
differences between the windows.

If the weather entity is unavailable, the last factor is kept for 3 hours,
then factor 1 is used (`draught_min` as configured).

## Floor loop

Every `floor.interval` at most (2 hours by default: the floor responds with a
dead time of ~30 minutes and a lag of ~50 minutes), based on the averages over
the last `floor.interval`:

```
excess = average over radiators and time of max(0, position_i − min_i)

if excess > raise_above:                       floor setpoint += step
elif excess ≈ 0 and room > target + lower_margin: floor setpoint −= step
floor setpoint is kept within [comfort_min, max]
```

The excess uses the positions the TRVs report, so a radiator turned up by
hand counts too. The new setpoint is sent to all floor thermostats with
`climate.set_temperature`. Changing the comfort minimum in the UI moves the
floor setpoint up to it immediately; lowering it lets the floor loop go down
step by step.

While the room heating is on, it owns the floor setpoint: a setpoint changed
by hand on a floor thermostat is overwritten at the next step. To set the
floor yourself, turn the room heating off. The room controller never turns a
floor thermostat on or off.

## Turning off, fallbacks and restarts

- **Room heating off:** the TRVs are put back in auto mode with the room
  target as their setpoint, so they work on their own again, as before. The
  floor thermostats keep their last setpoint.
- **Room sensor unavailable:** the next sensor in `room_temp` is used. If none
  is available for 15 minutes, the TRVs are put back in auto mode (as when
  off), and the floor setpoint is no longer changed. When a sensor comes back,
  control resumes.
- **Boiler cold** (e.g. out of pellets, 2 January 2027): below
  `heat_source_min`, the radiators are closed, draught minimum included, as
  the water cannot heat the room. Opening them further would only take the
  boiler's heat when it starts again. The integral and the floor setpoint are
  frozen, and control carries on where it left off from 5 °C above the
  minimum. The floor thermostats close their valves themselves when the
  inflow is less than 2 °C above the floor. An unavailable boiler
  temperature (the camera in sunlight) changes nothing.
- **TRV unavailable:** it is skipped; when it comes back (e.g. after a
  battery change, which also makes it recalibrate), manual mode and its
  position are written again. Positions it reports in the first 10 minutes
  after coming back are not taken as an override.
- **Restart:** the target, the comfort minimum, the draught minimums, the
  integral `I`, and the floor loop's history and last change are restored.
- **Home Assistant down:** the TRVs keep their last position in manual mode,
  and the floor thermostats are not controlled either. The radiators may then
  heat too much or too little until Home Assistant is back. Accepted, as for
  the floor heating today.

## Implementation

Following the existing structure:

- `room_control.py`: the logic, without Home Assistant imports: PI with
  anti-windup, draught factor, write policy, floor loop. Unit tested
  directly.
- `climate.py` (or a new `room_heating.py`): the `RoomHeating` climate entity
  wiring the logic to the sensors, the weather entity, the TRVs and the floor
  thermostats.
- `number.py`: the comfort minimum and draught minimum entities.
- Tests against a real Home Assistant core, with the TRVs and floor
  thermostats as test entities.
- README: user documentation, replacing this design note.

In two steps:

1. Radiator loop with the draught minimum. The floor setpoint stays as it is.
   This fixes the radiators closing completely, and its behaviour can be
   checked before the slow loop is added.
2. Floor loop.

## To find out before or during step 1

- **Manual mode over ZHA:** confirmed on TRV 1 that manual mode can be turned
  on from Home Assistant, that the position can be set, and that the knob
  changes the position and the change is reported. Still to check: how warm
  the radiator gets at the top at e.g. 5 %, 10 % and 20 %. That gives a first
  value for `draught_min`.
- **Battery use** with position writes, from the TRVs' battery sensors over
  the first weeks.
- **Which radiators need a draught minimum**, by feel on a cold, windy day.
