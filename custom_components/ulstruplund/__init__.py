"""Ulstruplund home automation."""

import voluptuous as vol

from homeassistant.const import (
    CONF_ID,
    CONF_NAME,
    CONF_TYPE,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .boiler_display import BoilerDisplay
from .const import (
    CONF_ADAPTIVE,
    CONF_BOILER_DISPLAY,
    CONF_CAMERA,
    CONF_COMFORT_MIN,
    CONF_COLD_TOLERANCE,
    CONF_CONTROL,
    CONF_COOLING_COEFFICIENT,
    CONF_DEAD_TIME,
    CONF_DRAUGHT_CAP,
    CONF_DRAUGHT_MIN,
    CONF_DRAUGHT_OFF_TEMP,
    CONF_DRAUGHT_REF_TEMP,
    CONF_DRAUGHT_REF_WIND,
    CONF_FLOOR,
    CONF_FLOOR_HEATING,
    CONF_FLOOR_TEMP,
    CONF_GROUPS,
    CONF_HEATING_COEFFICIENT,
    CONF_HOT_TOLERANCE,
    CONF_IEEE,
    CONF_INFLOW_TEMP,
    CONF_INTEGRAL_TIME,
    CONF_INTERVAL,
    CONF_KP,
    CONF_LAG,
    CONF_LIGHT,
    CONF_LIGHTS,
    CONF_LOWER_MARGIN,
    CONF_MANUAL_TIMEOUT,
    CONF_MAX,
    CONF_MAX_POSITION,
    CONF_MAX_TEMP,
    CONF_MIN_SWITCH_INTERVAL,
    CONF_MIN_TEMP,
    CONF_MIN_WRITE_INTERVAL,
    CONF_MOTION_BRIGHTNESS,
    CONF_MOTION_SENSORS,
    CONF_MOTION_TIMEOUT,
    CONF_ON_BRIGHTNESS,
    CONF_ONLY_WHEN_DARK,
    CONF_OUTFLOW_TEMP,
    CONF_OVERRIDE_DURATION,
    CONF_POSITION_DEADBAND,
    CONF_RADIATORS,
    CONF_RAISE_ABOVE,
    CONF_REMOTES,
    CONF_REVERSE_FLOW_MARGIN,
    CONF_INFLOW_MARGIN,
    CONF_ROOM_HEATING,
    CONF_ROOM_TEMP,
    CONF_SCAN_INTERVAL,
    CONF_SENSOR,
    CONF_SETPOINT,
    CONF_STEP,
    CONF_SUNRISE_OFFSET,
    CONF_SUNSET_OFFSET,
    CONF_THERMOSTATS,
    CONF_TARGET,
    CONF_TRV,
    CONF_VALVE,
    CONF_WEATHER,
    CONF_HEAT_SOURCE_MIN,
    CONF_HEAT_SOURCE_TEMP,
    CONTROL_HYSTERESIS,
    CONTROL_PREDICTIVE,
    DEFAULT_BOILER_NAME,
    DEFAULT_BOILER_SCAN_INTERVAL,
    DEFAULT_COLD_TOLERANCE,
    DEFAULT_DRAUGHT_CAP,
    DEFAULT_DRAUGHT_OFF_TEMP,
    DEFAULT_DRAUGHT_REF_TEMP,
    DEFAULT_DRAUGHT_REF_WIND,
    DEFAULT_FLOOR_INTERVAL,
    DEFAULT_FLOOR_STEP,
    DEFAULT_HOT_TOLERANCE,
    DEFAULT_INTEGRAL_TIME,
    DEFAULT_KP,
    DEFAULT_LOWER_MARGIN,
    DEFAULT_MAX_POSITION,
    DEFAULT_HEAT_SOURCE_MIN,
    DEFAULT_MANUAL_TIMEOUT,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_SWITCH_INTERVAL,
    DEFAULT_MIN_TEMP,
    DEFAULT_MIN_WRITE_INTERVAL,
    DEFAULT_MOTION_BRIGHTNESS,
    DEFAULT_MOTION_TIMEOUT,
    DEFAULT_ON_BRIGHTNESS,
    DEFAULT_OVERRIDE_DURATION,
    DEFAULT_POSITION_DEADBAND,
    DEFAULT_RAISE_ABOVE,
    DEFAULT_REVERSE_FLOW_MARGIN,
    DEFAULT_INFLOW_MARGIN,
    DEFAULT_ROOM_MAX_TEMP,
    DEFAULT_ROOM_MIN_TEMP,
    DEFAULT_SETPOINT,
    DEFAULT_SUNRISE_OFFSET,
    DEFAULT_SUNSET_OFFSET,
    DEFAULT_TARGET,
    DOMAIN,
    REMOTE_TYPE_STYRBAR,
)
from .lights import LightControl, MotionSensor, StyrbarRemote
from .room_heating import RoomSettings

COEFFICIENT = vol.All(vol.Coerce(float), vol.Range(min=0, min_included=False))


def _validate_predictive(conf: ConfigType) -> ConfigType:
    """Predictive control needs the floor model and its inputs."""
    if conf[CONF_CONTROL] == CONTROL_PREDICTIVE:
        model_keys = (
            CONF_INFLOW_TEMP,
            CONF_ROOM_TEMP,
            CONF_DEAD_TIME,
            CONF_LAG,
            CONF_HEATING_COEFFICIENT,
            CONF_COOLING_COEFFICIENT,
        )
        if missing := [key for key in model_keys if key not in conf]:
            raise vol.Invalid(f"predictive control requires {', '.join(missing)}")
    return conf


FLOOR_HEATING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ID): cv.slug,
        vol.Optional(CONF_NAME): cv.string,
        vol.Required(CONF_FLOOR_TEMP): cv.entity_domain("sensor"),
        vol.Required(CONF_VALVE): cv.entity_domain("valve"),
        vol.Inclusive(CONF_INFLOW_TEMP, "flow"): cv.entity_domain("sensor"),
        vol.Inclusive(CONF_OUTFLOW_TEMP, "flow"): cv.entity_domain("sensor"),
        vol.Optional(CONF_ROOM_TEMP): cv.entity_domain("sensor"),
        vol.Optional(CONF_SETPOINT, default=DEFAULT_SETPOINT): vol.Coerce(float),
        vol.Optional(CONF_MIN_TEMP, default=DEFAULT_MIN_TEMP): vol.Coerce(float),
        vol.Optional(CONF_MAX_TEMP, default=DEFAULT_MAX_TEMP): vol.Coerce(float),
        vol.Optional(
            CONF_COLD_TOLERANCE, default=DEFAULT_COLD_TOLERANCE
        ): vol.Coerce(float),
        vol.Optional(
            CONF_HOT_TOLERANCE, default=DEFAULT_HOT_TOLERANCE
        ): vol.Coerce(float),
        vol.Optional(
            CONF_REVERSE_FLOW_MARGIN, default=DEFAULT_REVERSE_FLOW_MARGIN
        ): vol.Coerce(float),
        vol.Optional(CONF_INFLOW_MARGIN, default=DEFAULT_INFLOW_MARGIN): vol.All(
            vol.Coerce(float), vol.Range(min=0)
        ),
        vol.Optional(CONF_CONTROL, default=CONTROL_HYSTERESIS): vol.In(
            [CONTROL_HYSTERESIS, CONTROL_PREDICTIVE]
        ),
        vol.Optional(CONF_DEAD_TIME): cv.time_period,
        vol.Optional(CONF_LAG): cv.time_period,
        vol.Optional(CONF_HEATING_COEFFICIENT): COEFFICIENT,
        vol.Optional(CONF_COOLING_COEFFICIENT): COEFFICIENT,
        vol.Optional(
            CONF_MIN_SWITCH_INTERVAL, default=DEFAULT_MIN_SWITCH_INTERVAL
        ): cv.time_period,
        vol.Optional(CONF_ADAPTIVE, default=True): cv.boolean,
    }
)

PERCENT = vol.All(vol.Coerce(float), vol.Range(min=0, max=100))

RADIATOR_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRV): cv.slug,
        vol.Optional(CONF_NAME): cv.string,
        vol.Optional(CONF_DRAUGHT_MIN, default=0): PERCENT,
    }
)


def _validate_floor(conf: ConfigType) -> ConfigType:
    if conf[CONF_COMFORT_MIN] > conf[CONF_MAX]:
        raise vol.Invalid(f"{CONF_COMFORT_MIN} must not be above {CONF_MAX}")
    return conf


FLOOR_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(CONF_THERMOSTATS): vol.All(
                cv.ensure_list, vol.Length(min=1), [cv.entity_domain("climate")]
            ),
            vol.Required(CONF_COMFORT_MIN): vol.Coerce(float),
            vol.Required(CONF_MAX): vol.Coerce(float),
            vol.Optional(CONF_STEP, default=DEFAULT_FLOOR_STEP): COEFFICIENT,
            vol.Optional(
                CONF_INTERVAL, default=DEFAULT_FLOOR_INTERVAL
            ): cv.positive_time_period,
            vol.Optional(CONF_RAISE_ABOVE, default=DEFAULT_RAISE_ABOVE): PERCENT,
            vol.Optional(
                CONF_LOWER_MARGIN, default=DEFAULT_LOWER_MARGIN
            ): vol.All(vol.Coerce(float), vol.Range(min=0)),
        }
    ),
    _validate_floor,
)


def _validate_room_heating(conf: ConfigType) -> ConfigType:
    if (floor := conf.get(CONF_FLOOR)) is not None and floor[
        CONF_RAISE_ABOVE
    ] >= conf[CONF_MAX_POSITION]:
        raise vol.Invalid(
            f"{CONF_FLOOR} {CONF_RAISE_ABOVE} must be below {CONF_MAX_POSITION}"
        )
    if conf[CONF_DRAUGHT_REF_TEMP] >= conf[CONF_DRAUGHT_OFF_TEMP]:
        raise vol.Invalid(
            f"{CONF_DRAUGHT_REF_TEMP} must be below {CONF_DRAUGHT_OFF_TEMP}"
        )
    trvs = [radiator[CONF_TRV] for radiator in conf[CONF_RADIATORS]]
    if len(set(trvs)) != len(trvs):
        raise vol.Invalid(f"a TRV is listed more than once in {CONF_RADIATORS}")
    return conf


ROOM_HEATING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ID): cv.slug,
        vol.Optional(CONF_NAME): cv.string,
        vol.Required(CONF_ROOM_TEMP): vol.All(
            cv.ensure_list, vol.Length(min=1), [cv.entity_domain("sensor")]
        ),
        vol.Optional(CONF_TARGET, default=DEFAULT_TARGET): vol.Coerce(float),
        vol.Optional(CONF_MIN_TEMP, default=DEFAULT_ROOM_MIN_TEMP): vol.Coerce(float),
        vol.Optional(CONF_MAX_TEMP, default=DEFAULT_ROOM_MAX_TEMP): vol.Coerce(float),
        vol.Optional(CONF_WEATHER): cv.entity_domain("weather"),
        vol.Optional(CONF_HEAT_SOURCE_TEMP): cv.entity_domain("sensor"),
        vol.Optional(
            CONF_HEAT_SOURCE_MIN, default=DEFAULT_HEAT_SOURCE_MIN
        ): vol.Coerce(float),
        vol.Optional(CONF_FLOOR): FLOOR_SCHEMA,
        vol.Required(CONF_RADIATORS): vol.All(
            cv.ensure_list, vol.Length(min=1), [RADIATOR_SCHEMA]
        ),
        vol.Optional(CONF_KP, default=DEFAULT_KP): COEFFICIENT,
        vol.Optional(
            CONF_INTEGRAL_TIME, default=DEFAULT_INTEGRAL_TIME
        ): cv.positive_time_period,
        vol.Optional(
            CONF_POSITION_DEADBAND, default=DEFAULT_POSITION_DEADBAND
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
        vol.Optional(CONF_MAX_POSITION, default=DEFAULT_MAX_POSITION): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=100)
        ),
        vol.Optional(
            CONF_MIN_WRITE_INTERVAL, default=DEFAULT_MIN_WRITE_INTERVAL
        ): cv.time_period,
        vol.Optional(
            CONF_OVERRIDE_DURATION, default=DEFAULT_OVERRIDE_DURATION
        ): cv.positive_time_period,
        vol.Optional(
            CONF_DRAUGHT_OFF_TEMP, default=DEFAULT_DRAUGHT_OFF_TEMP
        ): vol.Coerce(float),
        vol.Optional(
            CONF_DRAUGHT_REF_TEMP, default=DEFAULT_DRAUGHT_REF_TEMP
        ): vol.Coerce(float),
        vol.Optional(
            CONF_DRAUGHT_REF_WIND, default=DEFAULT_DRAUGHT_REF_WIND
        ): COEFFICIENT,
        vol.Optional(CONF_DRAUGHT_CAP, default=DEFAULT_DRAUGHT_CAP): PERCENT,
    }
)

BRIGHTNESS = vol.All(vol.Coerce(int), vol.Range(min=1, max=255))

LIGHT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LIGHT): cv.entity_domain("light"),
        vol.Optional(CONF_NAME): cv.string,
        vol.Optional(CONF_ON_BRIGHTNESS, default=DEFAULT_ON_BRIGHTNESS): BRIGHTNESS,
        vol.Optional(
            CONF_MOTION_BRIGHTNESS, default=DEFAULT_MOTION_BRIGHTNESS
        ): BRIGHTNESS,
        vol.Optional(
            CONF_MANUAL_TIMEOUT, default=DEFAULT_MANUAL_TIMEOUT
        ): cv.positive_time_period,
        vol.Optional(
            CONF_MOTION_TIMEOUT, default=DEFAULT_MOTION_TIMEOUT
        ): cv.positive_time_period,
    }
)

LIGHT_LIST = vol.All(cv.ensure_list, vol.Length(min=1), [cv.entity_domain("light")])

REMOTE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TYPE): vol.In([REMOTE_TYPE_STYRBAR]),
        vol.Required(CONF_IEEE): cv.string,
        vol.Required(CONF_GROUPS): vol.All(
            cv.ensure_list, vol.Length(min=1), [LIGHT_LIST]
        ),
    }
)

MOTION_SENSOR_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SENSOR): cv.entity_domain("binary_sensor"),
        vol.Required(CONF_LIGHTS): LIGHT_LIST,
        vol.Optional(CONF_ONLY_WHEN_DARK, default=True): cv.boolean,
        vol.Optional(
            CONF_SUNRISE_OFFSET, default=DEFAULT_SUNRISE_OFFSET
        ): cv.time_period,
        vol.Optional(CONF_SUNSET_OFFSET, default=DEFAULT_SUNSET_OFFSET): cv.time_period,
    }
)


BOILER_DISPLAY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CAMERA): cv.entity_domain("camera"),
        vol.Optional(CONF_NAME, default=DEFAULT_BOILER_NAME): cv.string,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_BOILER_SCAN_INTERVAL
        ): cv.positive_time_period,
    }
)


def _validate_light_references(conf: ConfigType) -> ConfigType:
    """Check that remotes and motion sensors only refer to configured lights."""
    lights = {light[CONF_LIGHT] for light in conf[CONF_LIGHTS]}
    referenced = [
        light
        for remote in conf[CONF_REMOTES]
        for group in remote[CONF_GROUPS]
        for light in group
    ] + [
        light for motion in conf[CONF_MOTION_SENSORS] for light in motion[CONF_LIGHTS]
    ]
    if unknown := sorted(set(referenced) - lights):
        raise vol.Invalid(f"lights not configured under '{CONF_LIGHTS}': {unknown}")
    return conf


CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(
            vol.Schema(
                {
                    vol.Optional(CONF_FLOOR_HEATING, default=[]): vol.All(
                        cv.ensure_list,
                        [vol.All(FLOOR_HEATING_SCHEMA, _validate_predictive)],
                    ),
                    vol.Optional(CONF_ROOM_HEATING, default=[]): vol.All(
                        cv.ensure_list,
                        [vol.All(ROOM_HEATING_SCHEMA, _validate_room_heating)],
                    ),
                    vol.Optional(CONF_LIGHTS, default=[]): vol.All(
                        cv.ensure_list, [LIGHT_SCHEMA]
                    ),
                    vol.Optional(CONF_REMOTES, default=[]): vol.All(
                        cv.ensure_list, [REMOTE_SCHEMA]
                    ),
                    vol.Optional(CONF_MOTION_SENSORS, default=[]): vol.All(
                        cv.ensure_list, [MOTION_SENSOR_SCHEMA]
                    ),
                    vol.Optional(CONF_BOILER_DISPLAY): BOILER_DISPLAY_SCHEMA,
                }
            ),
            _validate_light_references,
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _stop(unsubscribe: CALLBACK_TYPE):
    @callback
    def _async_stop(event: Event) -> None:
        unsubscribe()

    return _async_stop


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration from YAML."""
    conf = config[DOMAIN]
    rooms = [RoomSettings(room) for room in conf[CONF_ROOM_HEATING]]
    if conf[CONF_FLOOR_HEATING] or rooms:
        hass.async_create_task(
            async_load_platform(
                hass,
                Platform.CLIMATE,
                DOMAIN,
                {"floor_heating": conf[CONF_FLOOR_HEATING], "rooms": rooms},
                config,
            )
        )
    if rooms:
        hass.async_create_task(
            async_load_platform(hass, Platform.NUMBER, DOMAIN, {"rooms": rooms}, config)
        )

    lights = {
        light[CONF_LIGHT]: LightControl(hass, light) for light in conf[CONF_LIGHTS]
    }
    remotes = [
        StyrbarRemote(
            hass,
            remote,
            [[lights[light] for light in group] for group in remote[CONF_GROUPS]],
        )
        for remote in conf[CONF_REMOTES]
    ]
    motion_sensors = [
        MotionSensor(hass, motion, [lights[light] for light in motion[CONF_LIGHTS]])
        for motion in conf[CONF_MOTION_SENSORS]
    ]
    # One inflow advice sensor per inflow sensor shared by predictive loops
    inflows: dict[str, list[str]] = {}
    for floor in conf[CONF_FLOOR_HEATING]:
        if floor[CONF_CONTROL] == CONTROL_PREDICTIVE:
            inflows.setdefault(floor[CONF_INFLOW_TEMP], []).append(floor[CONF_ID])
    boiler = (
        BoilerDisplay(hass, conf[CONF_BOILER_DISPLAY])
        if CONF_BOILER_DISPLAY in conf
        else None
    )
    if lights or inflows or boiler:
        hass.async_create_task(
            async_load_platform(
                hass,
                Platform.SENSOR,
                DOMAIN,
                {"lights": list(lights.values()), "inflows": inflows, "boiler": boiler},
                config,
            )
        )
    if boiler:
        for platform in (Platform.BINARY_SENSOR, Platform.BUTTON):
            hass.async_create_task(
                async_load_platform(hass, platform, DOMAIN, {"boiler": boiler}, config)
            )

    @callback
    def _async_start(hass: HomeAssistant) -> None:
        # Start after all entities exist and have restored their state
        for light in lights.values():
            light.async_start()
        for remote in remotes:
            remote.async_start()
        for motion in motion_sensors:
            motion.async_start()
        if boiler:
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop(boiler.async_start()))

    async_at_started(hass, _async_start)
    return True
