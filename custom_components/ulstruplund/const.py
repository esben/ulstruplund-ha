"""Constants for the Ulstruplund integration."""

from datetime import timedelta

DOMAIN = "ulstruplund"

CONF_FLOOR_HEATING = "floor_heating"
CONF_FLOOR_TEMP = "floor_temp"
CONF_VALVE = "valve"
CONF_INFLOW_TEMP = "inflow_temp"
CONF_OUTFLOW_TEMP = "outflow_temp"
CONF_ROOM_TEMP = "room_temp"
CONF_SETPOINT = "setpoint"
CONF_MIN_TEMP = "min_temp"
CONF_MAX_TEMP = "max_temp"
CONF_COLD_TOLERANCE = "cold_tolerance"
CONF_HOT_TOLERANCE = "hot_tolerance"
CONF_REVERSE_FLOW_MARGIN = "reverse_flow_margin"
CONF_INFLOW_MARGIN = "inflow_margin"
CONF_CONTROL = "control"
CONF_DEAD_TIME = "dead_time"
CONF_LAG = "lag"
CONF_HEATING_COEFFICIENT = "heating_coefficient"
CONF_COOLING_COEFFICIENT = "cooling_coefficient"
CONF_MIN_SWITCH_INTERVAL = "min_switch_interval"
CONF_ADAPTIVE = "adaptive"
CONTROL_HYSTERESIS = "hysteresis"
CONTROL_PREDICTIVE = "predictive"

DEFAULT_SETPOINT = 32.0
DEFAULT_MIN_TEMP = 15.0
DEFAULT_MAX_TEMP = 35.0
DEFAULT_COLD_TOLERANCE = 0.5
DEFAULT_HOT_TOLERANCE = 0.0
DEFAULT_REVERSE_FLOW_MARGIN = 0.5
DEFAULT_INFLOW_MARGIN = 2.0
DEFAULT_MIN_SWITCH_INTERVAL = timedelta(minutes=30)
# The required inflow temperature is the one at which the valve must be open
# this fraction of the time to hold the setpoint
INFLOW_ADVICE_DUTY = 0.8

CONF_LIGHTS = "lights"
CONF_LIGHT = "light"
CONF_ON_BRIGHTNESS = "on_brightness"
CONF_MOTION_BRIGHTNESS = "motion_brightness"
CONF_MANUAL_TIMEOUT = "manual_timeout"
CONF_MOTION_TIMEOUT = "motion_timeout"

CONF_REMOTES = "remotes"
CONF_IEEE = "ieee"
CONF_GROUPS = "groups"
REMOTE_TYPE_STYRBAR = "styrbar"

CONF_MOTION_SENSORS = "motion_sensors"
CONF_SENSOR = "sensor"
CONF_ONLY_WHEN_DARK = "only_when_dark"
CONF_SUNRISE_OFFSET = "sunrise_offset"
CONF_SUNSET_OFFSET = "sunset_offset"

DEFAULT_ON_BRIGHTNESS = 255
DEFAULT_MOTION_BRIGHTNESS = 50
DEFAULT_MANUAL_TIMEOUT = timedelta(hours=3)
DEFAULT_MOTION_TIMEOUT = timedelta(minutes=30)
DEFAULT_SUNRISE_OFFSET = timedelta(minutes=20)
DEFAULT_SUNSET_OFFSET = timedelta(minutes=-20)

CONF_BOILER_DISPLAY = "boiler_display"
CONF_CAMERA = "camera"
CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_BOILER_NAME = "Boiler"
DEFAULT_BOILER_SCAN_INTERVAL = timedelta(minutes=1)

CONF_ROOM_HEATING = "room_heating"
CONF_TARGET = "target"
CONF_WEATHER = "weather"
CONF_HEAT_SOURCE_TEMP = "heat_source_temp"
CONF_HEAT_SOURCE_MIN = "heat_source_min"
CONF_RADIATORS = "radiators"
CONF_TRV = "trv"
CONF_DRAUGHT_MIN = "draught_min"
CONF_KP = "kp"
CONF_INTEGRAL_TIME = "integral_time"
CONF_POSITION_DEADBAND = "position_deadband"
CONF_MAX_POSITION = "max_position"
CONF_MIN_WRITE_INTERVAL = "min_write_interval"
CONF_OVERRIDE_DURATION = "override_duration"
CONF_DRAUGHT_OFF_TEMP = "draught_off_temp"
CONF_DRAUGHT_REF_TEMP = "draught_ref_temp"
CONF_DRAUGHT_REF_WIND = "draught_ref_wind"
CONF_DRAUGHT_CAP = "draught_cap"

DEFAULT_TARGET = 21.0
DEFAULT_ROOM_MIN_TEMP = 15.0
DEFAULT_ROOM_MAX_TEMP = 28.0
DEFAULT_KP = 20.0
DEFAULT_INTEGRAL_TIME = timedelta(hours=1)
DEFAULT_POSITION_DEADBAND = 2
DEFAULT_MAX_POSITION = 100
DEFAULT_HEAT_SOURCE_MIN = 50.0
DEFAULT_MIN_WRITE_INTERVAL = timedelta(minutes=5)
DEFAULT_OVERRIDE_DURATION = timedelta(hours=2)
DEFAULT_DRAUGHT_OFF_TEMP = 15.0
DEFAULT_DRAUGHT_REF_TEMP = 0.0
DEFAULT_DRAUGHT_REF_WIND = 5.0
DEFAULT_DRAUGHT_CAP = 30.0

CONF_FLOOR = "floor"
CONF_THERMOSTATS = "thermostats"
CONF_COMFORT_MIN = "comfort_min"
CONF_MAX = "max"
CONF_STEP = "step"
CONF_INTERVAL = "interval"
CONF_RAISE_ABOVE = "raise_above"
CONF_LOWER_MARGIN = "lower_margin"

DEFAULT_FLOOR_STEP = 0.2
DEFAULT_FLOOR_INTERVAL = timedelta(hours=2)
DEFAULT_RAISE_ABOVE = 15.0
DEFAULT_LOWER_MARGIN = 0.3
