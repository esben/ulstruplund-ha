# Ulstruplund Home Assistant integration

Custom integration replacing the pyscript automations in
`ulstruplund-ha-pyscript`. Logic lives here; configuration lives in
Home Assistant's `configuration.yaml`.

## Floor heating

Each entry becomes a `climate` entity that opens/closes a valve to keep a
floor at the setpoint. The setpoint and on/off mode can be changed from the UI
and are restored across restarts.

```yaml
ulstruplund:
  floor_heating:
    - id: floor_thermostat_1
      name: Office floor loop 1
      floor_temp: sensor.office_rtd_floor_temperature_1
      valve: valve.office_floor_heating_valves_floor_loop_1
      inflow_temp: sensor.office_rtd_floor_inflow_temperature
      outflow_temp: sensor.office_rtd_floor_outflow_temperature
      setpoint: 32
    - id: floor_thermostat_2
      name: Office floor loop 2
      floor_temp: sensor.office_rtd_floor_temperature_2
      valve: valve.office_floor_heating_valves_floor_loop_2
      inflow_temp: sensor.office_rtd_floor_inflow_temperature
      outflow_temp: sensor.office_rtd_floor_outflow_temperature
      setpoint: 32
```

| Option | Default | |
|---|---|---|
| `id` | required | Stable identifier, used for the entity's unique_id |
| `name` | `id` | Display name |
| `floor_temp` | required | Floor temperature sensor |
| `valve` | required | On/off valve |
| `inflow_temp`, `outflow_temp` | none | Both or neither; enables reverse-flow and cold-inflow protection. Inflow is required for predictive control |
| `room_temp` | none | Room temperature sensor, required for predictive control |
| `setpoint` | 32.0 | Initial setpoint (restored value wins after first start) |
| `min_temp` / `max_temp` | 15.0 / 35.0 | Setpoint range in the UI |
| `cold_tolerance` | 0.5 | Open when floor is this much below setpoint |
| `hot_tolerance` | 0.0 | Close when floor is more than this above setpoint |
| `reverse_flow_margin` | 0.5 | Close when outflow exceeds inflow by more than this (5-minute averages) |
| `inflow_margin` | 2.0 | Close when inflow is less than this above the floor temperature (5-minute average), as when the boiler is out |
| `control` | `hysteresis` | `hysteresis` or `predictive` (see below) |
| `dead_time`, `lag` | | Floor model, required for predictive control |
| `heating_coefficient`, `cooling_coefficient` | | Floor model (per hour), required for predictive control |
| `min_switch_interval` | 00:30:00 | Predictive control: minimum time between valve changes |
| `adaptive` | true | Predictive control: keep estimating the heating/cooling coefficients |

The valve is closed when the thermostat is off or the floor sensor has been
unavailable for 5 minutes (sensors are often briefly unavailable after a
restart). It is also closed when the inflow (5-minute average) is not warmer
than the floor, e.g. when the heat source is off while the circulation pump
runs, as the water would then only take heat out of the floor. The `control_reason` attribute shows why the last decision was
made.

### Predictive control

A floor reacts slowly: after the valve closes, the heat already in the
floor keeps raising the temperature for a while, and after it opens, the
floor keeps cooling until the warm water has heated it up. With hysteresis
control, this makes the temperature overshoot and undershoot.

Predictive control forecasts the floor temperature with a simple model of the
floor, taking the valve's recent history and the inflow and room temperatures
into account:

- the open valve is closed when the temperature would rise to more than
  `hot_tolerance` above the setpoint even if the valve is closed now, and
- the closed valve is opened when the temperature would drop to
  `cold_tolerance` below the setpoint even if the valve is opened now.

The model: while the valve is open, the water heats the floor in proportion
to how much warmer the inflow is than the floor. That heat is delayed by
`dead_time` and smoothed by a first-order `lag`, and heats the floor by
`heating_coefficient` °C/h per °C. The floor loses heat to the room by
`cooling_coefficient` °C/h per °C it is warmer than the room:

    dT/dt = heating_coefficient * lag(valve * (T_inflow - T), delayed by dead_time)
            - cooling_coefficient * (T - T_room)

So with the inflow 6 °C warmer than the floor and the floor 11 °C warmer than
the room, coefficients 0.09 and 0.035 give 0.54 °C/h heating with the valve
open for long, and 0.385 °C/h cooling. The forecast assumes the inflow and room
temperatures stay at their 30-minute average. For the inflow, only the time
the valve was open counts (or, if it wasn't open then, the last time it was):
with the valves closed, hardly any water flows, and the inflow sensor may read
several degrees warmer than what reaches the floor. These parameters can be
estimated from the history of the floor, inflow and room temperatures and the
valve.

```yaml
      inflow_temp: sensor.office_rtd_floor_inflow_temperature
      room_temp: sensor.office_rtd_room_temperature
      cold_tolerance: 0.1
      hot_tolerance: 0.1
      control: predictive
      dead_time: "00:30:00"
      lag: "00:50:00"
      heating_coefficient: 0.11
      cooling_coefficient: 0.044
```

The `forecast_max_if_closed` and `forecast_min_if_open` attributes show the
current forecast. The valve, floor, inflow and room temperature history is
kept across restarts. Without a known inflow or room temperature (e.g. both
sensors unavailable for 30 minutes), it falls back to hysteresis control.
Safety closing (thermostat off, sensor unavailable, reverse flow, cold inflow)
ignores `min_switch_interval`.

With `adaptive` (the default), the heating and cooling coefficients are
continuously re-estimated, so they follow e.g. changes in the weather: every
30 minutes, the temperature change over the last 2 hours is compared with the
heat that reached the floor and the heat lost to the room according to the
model. The configured coefficients are the starting point, and the estimates
are kept within half to twice them. Changing the configured coefficients
restarts the estimation. The `estimated_heating_coefficient` and
`estimated_cooling_coefficient` attributes show the current estimates.
`dead_time` and `lag` are not estimated.

### Inflow temperature advice

With predictive control, each thermostat shows the inflow temperature it
needs to hold its setpoint in the `required_inflow_temperature` attribute: the
temperature at which, according to the (estimated) model and the current room
temperature, the valve must be open 80% of the time. The headroom covers
colder weather and recovering after setpoint changes.

For each inflow sensor, a `sensor.floor_inflow_advice` sensor advises on the
inflow temperature, e.g. when it is set by hand at the heat source. The
requirement is the highest one of the thermostats that are on:

- `raise`: the inflow was below the requirement, on average over the last
  hour.
- `lower`: the inflow was more than 3 °C above the requirement, on average
  over the last 12 hours and the last hour.
- `ok`: otherwise. The advice stays until the inflow has been changed: an
  hour at least 0.5 °C above the requirement after `raise`, or less than 2 °C
  above after `lower`.

Only the inflow while at least one of the valves is open counts. Without
6 minutes of that in the last hour, the advice stays as it is.

Its attributes show the inflow (average over the last hour, with a valve
open), the required
and suggested inflow (1 °C above the requirement), the `change` to make
(rounded to 0.5 °C), and the limiting thermostat. To be notified:

```yaml
automation:
  - alias: Floor heating inflow advice
    triggers:
      - trigger: state
        entity_id: sensor.floor_inflow_advice
        to: [raise, lower]
    actions:
      - action: notify.notify
        data:
          title: Floor heating
          message: >
            {{ trigger.to_state.state | capitalize }} the inflow temperature by
            {{ trigger.to_state.attributes.change | abs }} °C, to about
            {{ trigger.to_state.attributes.suggested_inflow_temperature }} °C.
```

## Room heating

Keeps a room at a target temperature with radiators that have Shelly BLU TRVs
(via ZHA), measured by a room sensor instead of the TRVs' built-in sensors.
The TRVs are put in manual mode, and their valve positions are set from a PI
controller on the room temperature. Each radiator can be kept open at a
minimum against cold air dropping down from the window, depending on the
outdoor temperature and wind. Optionally, it also moves the setpoint of the
room's floor heating, so the floor carries the steady load and the radiators
only handle quick changes. See [docs/room-heating.md](docs/room-heating.md)
for the design.

```yaml
ulstruplund:
  room_heating:
    - id: office
      name: Office heating
      room_temp:                    # the first available one is used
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
          name: TRV 1
          draught_min: 8
        - trv: office_trv_2
          name: TRV 2
          draught_min: 8
        - trv: office_trv_3
          name: TRV 3
        - trv: office_trv_4
          name: TRV 4
```

| Option | Default | |
|---|---|---|
| `id` | required | Stable identifier, used for the unique_ids |
| `name` | `id` | Name of the climate entity, and the start of the number entities' names |
| `room_temp` | required | One or more room temperature sensors; the first available one is used |
| `target` | 21.0 | Initial room target (the restored value wins after the first start) |
| `min_temp` / `max_temp` | 15.0 / 28.0 | Target range in the UI |
| `weather` | none | Weather entity for the outdoor temperature and wind speed; without it, the draught minimum is always `draught_min` |
| `heat_source_temp` | none | Boiler temperature sensor; while it is below `heat_source_min`, the radiators are closed |
| `heat_source_min` | 50.0 | Below this boiler temperature the water cannot heat the room, °C; warm again from 5 °C above |
| `floor` | none | Floor heating to control, see below; without it, the floor setpoint is left alone |
| `radiators` | required | The radiators, see below |
| `kp` | 20 | Gain: valve opening per °C below the target, % |
| `integral_time` | 01:00:00 | Integral time: below the target by 1 °C, the opening grows by `kp` per this time |
| `position_deadband` | 2 | Only write a new position when it differs this much, % |
| `max_position` | 100 | Highest valve opening the controller sets, also for the draught minimum, % (a position set by hand may be higher) |
| `min_write_interval` | 00:05:00 | Minimum time between position writes to one TRV |
| `override_duration` | 02:00:00 | How long a position set with the knob or in the UI is kept |
| `draught_off_temp` | 15.0 | No draught minimum at or above this outdoor temperature, °C |
| `draught_ref_temp` | 0.0 | `draught_min` applies at this outdoor temperature, °C ... |
| `draught_ref_wind` | 5.0 | ... and this wind speed, m/s |
| `draught_cap` | 30 | Highest draught minimum, % |

Radiators:

| Option | Default | |
|---|---|---|
| `trv` | required | The TRV's object id: its entities are `switch.<trv>_manual_mode`, `number.<trv>_valve_position` and `climate.<trv>` |
| `name` | `trv` | Name used for its draught minimum entity |
| `draught_min` | 0 | Initial draught minimum at the reference conditions, % |

Floor:

| Option | Default | |
|---|---|---|
| `thermostats` | required | Floor thermostats (`floor_heating` entries) whose setpoint is controlled |
| `comfort_min` | required | Initial comfort minimum: the floor setpoint never goes below it, °C |
| `max` | required | Highest floor setpoint, °C |
| `step` | 0.2 | Floor setpoint change per step, °C |
| `interval` | 02:00:00 | Time between floor decisions, each from the averages since the last one |
| `raise_above` | 15 | Raise the floor when the radiators are open this much above their minimum on average, %; must be below `max_position` |
| `lower_margin` | 0.3 | Lower the floor when the room is this much above the target on average, and the radiators are at their minimum, °C |

Every minute, the controller computes a heat demand from 0 to 100 % from how
far the room is below the target, and how long it has been. Each TRV is set to
this demand, but not below its draught minimum. To save the TRVs' batteries, a
new position is only written when it differs at least `position_deadband` from
the last one, and at most every `min_write_interval`, except when going to or
from the minimum.

The draught minimum grows as it gets colder than `draught_off_temp` and with
the wind speed (both averaged over the last hour): `draught_min` applies at
0 °C and 5 m/s, twice that at −15 °C, or at 0 °C and 15 m/s, and none at
15 °C. It is set per radiator with `number.<name>_<radiator>_draught_minimum`
(e.g. `number.office_heating_trv_1_draught_minimum`); the value set in the UI
is kept across restarts. Without weather data for 3 hours, `draught_min` is
used as it is.

A valve position set with the TRV's knob, or with its valve position entity in
the UI, is kept for `override_duration`; turning the knob again restarts it.
The `radiators` attribute shows each radiator's minimum, position and override.
The `demand`, `draught_factor` and `control_reason` attributes show what the
controller is doing; `max_position` shows the configured cap.

With `heat_source_temp`, the radiators are closed, draught minimum included,
while the boiler is below `heat_source_min`, as when it has run out of pellets:
cold water cannot heat the room, and opening further would only take the
boiler's heat when it starts again. The controller and the floor setpoint are
left as they are meanwhile (`control_reason` and `floor_reason` are
`heat_source_low`), and carry on where they left off once the boiler is 5 °C
above its minimum again. An unavailable boiler temperature changes nothing.
The floor thermostats close their valves by themselves when the inflow is less
than `inflow_margin` above the floor.

With `floor`, the floor setpoint is moved so the radiators can go back to
their minimum: every `interval`, if the radiators have been open more than
`raise_above` above their minimum on average, the floor setpoint is raised by
`step`; if they have been at their minimum and the room has been more than
`lower_margin` above the target, it is lowered by `step`. It stays between the
comfort minimum and `max`. The comfort minimum is set with
`number.<name>_floor_comfort_minimum` (e.g.
`number.office_heating_floor_comfort_minimum`), e.g. lower in summer; the floor
setpoint follows a raised comfort minimum at once. The floor thermostats keep
their own control and safety logic; only their setpoint is changed. While the
room heating is on, it owns their setpoint: one changed by hand is set back
within a minute. The `floor_setpoint`, `floor_reason`, `floor_excess` and
`floor_next_decision` attributes show what the floor loop is doing;
`floor_max` and `floor_raise_above` show the configured `max` and
`raise_above`.

Turning the room heating off hands the TRVs back to their own control: manual
mode off, with the room target as their setpoint, and leaves the floor setpoint
as it is. The same happens when no room sensor has been available for 15
minutes; control resumes when one is back. A
TRV that was unavailable, or that is found out of manual mode, is put back in
manual mode and its position written again. Positions it reports in the first
10 minutes after coming back are not taken as an override, as it recalibrates
after a battery change.

Turn the knob slowly: turning it quickly back and forth opens the TRV's own
menu, which can take it off the Zigbee network.

## Lights

Each configured light gets a controller that turns it on/off in response to
remote buttons, motion sensors and timeouts:

- Turned on manually (remote button, or externally from the UI, an
  automation, or a wall switch powering the bulb back on): stays on until
  turned off, or `manual_timeout` has passed. Motion doesn't affect it.
- Turned on by motion: dimmed to `motion_brightness`, and turned off when none
  of its motion sensors detect motion anymore, or after `motion_timeout`.

A `sensor.<light>_control` entity shows the mode (`off`, `manual`, `motion`),
with the pending timeout as an attribute. Mode and timeout survive restarts.

```yaml
ulstruplund:
  lights:
    - light: light.office_wall_lamp_light
    - light: light.office_fireplace_lamp_light
      motion_brightness: 80
      motion_timeout: "00:15:00"

  remotes:
    - type: styrbar
      ieee: "04:0d:84:ff:fe:98:77:81"
      groups:
        - [light.office_wall_lamp_light]
        - [light.office_fireplace_lamp_light]

  motion_sensors:
    - sensor: binary_sensor.motion_sensor_1_motion
      lights: [light.office_fireplace_lamp_light]
```

Lights:

| Option | Default | |
|---|---|---|
| `light` | required | Light entity to control |
| `name` | light's object id | Name of the control sensor |
| `on_brightness` | 255 | Brightness when turned on by button |
| `motion_brightness` | 50 | Brightness when turned on by motion |
| `manual_timeout` | 3 hours | Turn off a manually turned on light after this |
| `motion_timeout` | 30 minutes | Turn off a motion-triggered light after this |

Remotes (IKEA STYRBAR via ZHA): left/right selects the previous/next group of
lights and flashes it; on/off turns the selected group on/off. Long presses
and the dim buttons are not used.

| Option | Default | |
|---|---|---|
| `type` | required | `styrbar` |
| `ieee` | required | IEEE address of the remote (from the ZHA device page) |
| `groups` | required | List of light groups, each a list of configured lights |

Motion sensors:

| Option | Default | |
|---|---|---|
| `sensor` | required | Motion binary sensor |
| `lights` | required | Configured lights to turn on |
| `only_when_dark` | true | Only turn lights on between sunset and sunrise |
| `sunset_offset` | -00:20:00 | Dark starts at sunset plus this |
| `sunrise_offset` | 00:20:00 | Dark ends at sunrise plus this |

Motion ending is always reported, so lights turned on by motion are still
turned off after it gets light.

## Boiler display

A camera watching the display of a Twin Heat pellet boiler, which has no data
output, gives sensors for what its main screen shows:

```yaml
ulstruplund:
  boiler_display:
    camera: camera.boiler_display
    name: Boiler            # optional, the entities' name prefix
    scan_interval: "00:01:00"  # optional
```

| Entity | Display |
|---|---|
| `sensor.boiler_state` | operating state, e.g. "Træpiller Drift", "Træpiller Pause", "Renser Brænder", "Min temp, Stop" or "FEJL: Sikkerhed" |
| `sensor.boiler_output` | output, % |
| `sensor.boiler_temperature` | boiler temperature, °C |
| `sensor.boiler_flue_gas_oxygen` | O2 in the flue gas, % |
| `sensor.boiler_feed_pulse` | current pellet feed pulse, s |
| `binary_sensor.boiler_display_camera` | problem: the display is not readable |
| `binary_sensor.boiler_refill_needed` | problem: the pellet magazine has run empty |
| `binary_sensor.boiler_refill_soon` | the pellet magazine is expected to run empty within a day |
| `sensor.boiler_pellets_left` | estimated pellets left in the magazine, % |
| `sensor.boiler_pellets_empty_at` | when the magazine is expected to run empty |
| `button.boiler_refilled` | tells that the magazine was refilled |

Every minute, the integration takes a snapshot from the camera, finds the
display in it, and reads the text by matching the dots of each character
against the display's 5x7 font. It finds the display in every snapshot, so it
copes with the camera being moved, as long as the whole display is in the
picture. It also tries where the characters were in the last snapshot that
was read, which helps when sunlight washes out the display. A value is only
used when all its characters were recognised and it is plausible; a sensor
becomes unavailable when its value has not been read for 10 minutes.

When nothing has been read for 15 minutes, the problem sensor turns on, and a
notification in Home Assistant says why: no image from the camera, the
display not (fully) in the picture, unreadable text, or another screen than
the main screen. Its `text` attribute shows what was read. To also get a push
notification:

```yaml
automation:
  - alias: Boiler display camera
    triggers:
      - trigger: state
        entity_id: binary_sensor.boiler_display_camera
        from: "off"
        to: "on"
    actions:
      - action: notify.notify
        data:
          title: Boiler display camera
          message: >
            Cannot read the boiler display:
            {{ trigger.to_state.attributes.description }}.
```

The refill sensor turns on when the boiler is burning out: as the magazine
runs empty, the boiler feeds ever longer pulses at full output, but the flue
gas oxygen rises as less burns. It turns on when, over 15 minutes, the median
feed pulse is at least 1.5 s and the median oxygen at least 13 % (in normal
running, the median feed pulse stays below 1.0 s), or when the display shows
"Min temp, Stop". When the magazine ran empty on 2 January 2027, that was
about 1.5 hours before the boiler temperature started to fall.
A notification in Home Assistant says to refill, and its `reason` attribute is
`burning_out` or `stopped`. It turns off when the boiler has run normally
again for 15 minutes. For a push notification, use an automation like the one
above, on `binary_sensor.boiler_refill_needed`.

The pellets left are estimated from the feed pulse: the feeder runs for the
pulse every cycle, so the pellets fed are taken to be in proportion to the
pulse integrated over time (in pulse seconds times hours; over gaps of more
than 10 minutes without a reading, the average rate is taken). A refill is
seen when the display shows "FEJL: Sikkerhed", while the magazine's lid is
open; if it was missed, press `button.boiler_refilled`. The magazine is taken
to be filled to the same level every time, and what it holds is learned when
it runs empty, as what was fed since the refill (the median of the last three
times). So the estimates are unknown until the magazine has been refilled and
then run empty once. The expected time it runs empty is from the average rate
over the last day. A day before, `binary_sensor.boiler_refill_soon` turns on
and a notification says to refill; it stays on until the magazine is refilled.
Attributes on the pellet sensors show the refill time, the pellets used, what
the magazine holds, and the rate per day.

The camera should see the whole display, straight on if possible, with a
margin around it, and without reflections or direct sunlight; in strong
sunlight some values may not be read for a while. The display's backlight must be on;
infrared night vision does not work, as the LCD is not readable in infrared.

## Deployment

Install via Marketplace (formerly HACS):

1. Marketplace → ⋮ → Custom repositories → add
   `https://github.com/esben/ulstruplund-ha` with type "Integration".
2. Search for "Ulstruplund" in Marketplace and download it.
3. Add the `ulstruplund:` configuration to `configuration.yaml` and restart
   Home Assistant.

Marketplace installs the GitHub releases, so a new version appears as an
update when it is released, not when it is pushed. Restart Home Assistant
after installing one. To go back to an earlier version, use Redownload on the
integration in Marketplace and pick it.

When the configuration needs a new option, update the integration first, then
change `configuration.yaml`, then restart. Until the restart, the running Home
Assistant still has the old version loaded, so Check configuration rejects the
new option.

Remove the corresponding pyscript code (`heat.py`, `light.py`) at the same
time, so the two don't fight over the same valves and lights.

## Development

```sh
uv sync
uv run pytest
```

Commits on `main` are not installed by Marketplace until they are released.
To release, set the new `version` in `manifest.json`, commit, and tag and
release that commit:

```sh
git tag -a v0.3.2 -m 0.3.2
git push origin main v0.3.2
gh release create v0.3.2 --verify-tag --title 0.3.2 --notes "What changed"
```

To try a version in Home Assistant before releasing it, release it as a
pre-release (`gh release create ... --prerelease`) and allow pre-releases
(beta versions) for the integration in Marketplace; Marketplace only offers
pre-releases when they are allowed.

`floor_control.py`, `floor_model.py`, `room_control.py`, `light_control.py`,
`styrbar.py`, `display_reader.py` and `twin_heat.py` contain the logic with no
Home Assistant imports. `climate.py`, `room_heating.py`, `number.py`,
`lights.py`, `boiler_display.py`, `sensor.py` and `binary_sensor.py` wire it
to entity states, events and services. Tests in `tests/test_climate.py`,
`tests/test_room_heating.py` and `tests/test_lights.py` run against a real
Home Assistant core via `pytest-homeassistant-custom-component`.
