"""Constants used by the Thermal Protocol Logger component."""

# Domain used to register the component and its services
DOMAIN = "thermal_protocol"

# Configuration keys
CONF_ROOMS = "rooms"
CONF_OUTSIDE_TEMP = "outside_temp"
CONF_SOLAR_SENSOR = "solar_sensor"

# Default logging interval in minutes
DEFAULT_INTERVAL_MINUTES = 10

# Directory within the Home Assistant config path where CSV files are stored
STORAGE_DIR_NAME = "thermal_protocol"

# Service names
SERVICE_START = "start"
SERVICE_STOP = "stop"
SERVICE_STATUS = "status"

# Supported modes for thermal protocols
SUPPORTED_MODES = ["auskuehlen", "aufwaermen"]