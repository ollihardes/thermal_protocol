"""Thermal Protocol Logger custom component for Home Assistant.

This component allows starting and stopping thermal protocol logging for rooms defined in the
configuration. Logged values are written to CSV files on a fixed interval and include
temperature, humidity and window state readings along with outside temperature and solar
irradiance. A status sensor exposes the current logging state via the entity
``sensor.thermal_protocol_status``.

To configure this component add a section like the following to your ``configuration.yaml``::

    thermal_protocol:
      rooms:
        wohnzimmer:
          temp_sensor: sensor.temp_wohnzimmer
          humidity_sensor: sensor.humidity_wohnzimmer
          window_sensor: binary_sensor.fenster_wohnzimmer
        schlafzimmer:
          temp_sensor: sensor.temp_schlafzimmer
      outside_temp: sensor.temp_aussen
      solar_sensor: sensor.solar_radiation

With the configuration in place you can start a protocol via the ``thermal_protocol.start``
service and stop it via ``thermal_protocol.stop``. The ``thermal_protocol.status`` service
returns details about the current protocol.
"""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any, Dict, Optional

import homeassistant.helpers.config_validation as cv
import voluptuous as vol

from homeassistant.const import CONF_ENTITIES, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity import Entity, EntityCategory
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.components.sensor import SensorEntity
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    CONF_ROOMS,
    CONF_OUTSIDE_TEMP,
    CONF_SOLAR_SENSOR,
    DEFAULT_INTERVAL_MINUTES,
    STORAGE_DIR_NAME,
    SERVICE_START,
    SERVICE_STOP,
    SERVICE_STATUS,
    SUPPORTED_MODES,
)
from .logger import ThermalProtocolCsvLogger

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_ROOMS): {
                    cv.string: vol.Schema(
                        {
                            vol.Required("temp_sensor"): cv.entity_id,
                            vol.Optional("humidity_sensor"): cv.entity_id,
                            vol.Optional("window_sensor"): cv.entity_id,
                        }
                    )
                },
                vol.Optional(CONF_OUTSIDE_TEMP): cv.entity_id,
                vol.Optional(CONF_SOLAR_SENSOR): cv.entity_id,
                vol.Optional("default_interval", default=DEFAULT_INTERVAL_MINUTES): vol.All(
                    vol.Coerce(int), vol.Range(min=1)
                ),
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


class ThermalProtocolManager:
    """Manages the state and operations of a thermal protocol session."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:
        self.hass = hass
        self.config = config
        self.rooms: dict[str, dict[str, str]] = config[CONF_ROOMS]
        self.outside_temp_sensor: Optional[str] = config.get(CONF_OUTSIDE_TEMP)
        self.solar_sensor: Optional[str] = config.get(CONF_SOLAR_SENSOR)
        self.default_interval: int = config.get("default_interval", DEFAULT_INTERVAL_MINUTES)
        self._running: bool = False
        self.mode: Optional[str] = None
        self.interval: int = self.default_interval
        self.filename: Optional[str] = None
        self.start_time: Optional[datetime] = None
        self._unsub_timer: Optional[callable] = None
        self._csv_logger: Optional[ThermalProtocolCsvLogger] = None
        self.status_sensor: Optional[ThermalProtocolStatusSensor] = None

    async def async_start(self, mode: str, interval: Optional[int], filename_tag: Optional[str]) -> None:
        """Start a new thermal protocol logging session."""
        if mode not in SUPPORTED_MODES:
            raise vol.Invalid(f"Unsupported mode {mode}. Supported modes: {SUPPORTED_MODES}")
        # Stop any ongoing protocol first
        if self._running:
            await self.async_stop()
        self.mode = mode
        self.interval = interval or self.default_interval
        self.start_time = dt_util.now()
        # Build filename
        timestamp = self.start_time.strftime("%Y-%m-%d-%H-%M-%S")
        filename_extra = f"_{filename_tag}" if filename_tag else ""
        self.filename = f"thermal_protokoll_{mode}_{timestamp}{filename_extra}.csv"
        storage_dir = self.hass.config.path(STORAGE_DIR_NAME)
        file_path = f"{storage_dir}/{self.filename}"
        # Initialise CSV logger
        self._csv_logger = ThermalProtocolCsvLogger(file_path)
        await self.hass.async_add_executor_job(self._csv_logger.initialize)
        # Start periodic logging
        interval_td = timedelta(minutes=self.interval)

        @callback
        async def _interval_callback(now: datetime) -> None:
            await self._log_once()

        self._unsub_timer = async_track_time_interval(self.hass, _interval_callback, interval_td)
        # Write first line immediately
        await self._log_once()
        self._running = True
        _LOGGER.info(
            "Started thermal protocol logging: mode=%s, interval=%s minutes, file=%s",
            self.mode,
            self.interval,
            self.filename,
        )
        # Update status sensor
        if self.status_sensor is not None:
            self.status_sensor.async_write_ha_state()

    async def async_stop(self) -> None:
        """Stop the current thermal protocol logging session."""
        if not self._running:
            _LOGGER.debug("Stop requested but no protocol is running")
            return
        # Cancel periodic callback
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        # Close CSV file
        if self._csv_logger:
            await self.hass.async_add_executor_job(self._csv_logger.close)
        _LOGGER.info("Stopped thermal protocol logging, file %s closed", self.filename)
        self._running = False
        # Reset state
        self.mode = None
        self.interval = self.default_interval
        self.filename = None
        self.start_time = None
        self._csv_logger = None
        if self.status_sensor is not None:
            self.status_sensor.async_write_ha_state()

    async def async_status(self) -> Dict[str, Any]:
        """Return status information about the current protocol."""
        return {
            "state": "running" if self._running else "stopped",
            "mode": self.mode,
            "interval": self.interval,
            "filename": self.filename,
            "start_time": self.start_time.isoformat() if self.start_time else None,
        }

    async def _log_once(self) -> None:
        """Collect data for all rooms and write to the CSV."""
        if not self._running or not self._csv_logger:
            return
        timestamp = dt_util.now().isoformat()
        tasks = []
        for room_name, sensors in self.rooms.items():
            tasks.append(self._collect_room_data(room_name, sensors, timestamp))
        rows = await asyncio.gather(*tasks)
        # Flatten and filter out None entries
        rows_to_write = [row for row in rows if row]
        if rows_to_write:
            await self.hass.async_add_executor_job(self._csv_logger.write_rows, rows_to_write)

    async def _collect_room_data(self, room_name: str, sensors: dict[str, str], timestamp: str) -> Optional[list[Any]]:
        """Collect data for a single room and return a list to write."""
        hass = self.hass
        # Temperature inside
        temp_in_entity = sensors.get("temp_sensor")
        temp_in_state = hass.states.get(temp_in_entity)
        temp_in = self._convert_to_float(temp_in_state.state) if temp_in_state else float('nan')
        # Outside temperature
        temp_out = float('nan')
        if self.outside_temp_sensor:
            out_state = hass.states.get(self.outside_temp_sensor)
            temp_out = self._convert_to_float(out_state.state) if out_state else float('nan')
        # Delta
        delta = temp_in - temp_out if not self._is_nan(temp_in) and not self._is_nan(temp_out) else float('nan')
        # Humidity
        humidity = float('nan')
        humidity_entity = sensors.get("humidity_sensor")
        if humidity_entity:
            hum_state = hass.states.get(humidity_entity)
            humidity = self._convert_to_float(hum_state.state) if hum_state else float('nan')
        # Heating - no sensor configured; leave as NaN
        heating = float('nan')
        # Window open
        window_value = float('nan')
        window_entity = sensors.get("window_sensor")
        if window_entity:
            win_state = hass.states.get(window_entity)
            if win_state:
                window_value = 1.0 if win_state.state.lower() in ("on", "open", "true") else 0.0
        # Solar radiation
        solar = float('nan')
        if self.solar_sensor:
            solar_state = hass.states.get(self.solar_sensor)
            solar = self._convert_to_float(solar_state.state) if solar_state else float('nan')
        return [
            timestamp,
            self.mode or "",
            room_name,
            temp_in,
            temp_out,
            delta,
            humidity,
            heating,
            window_value,
            solar,
        ]

    @staticmethod
    def _convert_to_float(value: Any) -> float:
        """Try to convert a state value to float, returning NaN on failure."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return float('nan')

    @staticmethod
    def _is_nan(value: float) -> bool:
        return value != value  # NaN is not equal to itself


class ThermalProtocolStatusSensor(SensorEntity):
    """Sensor representing the current status of the thermal protocol."""

    _attr_icon = "mdi:thermometer"  # Use Material Design thermometer icon

    def __init__(self, manager: ThermalProtocolManager) -> None:
        self._manager = manager
        self._attr_name = "Thermal Protocol Status"
        self._attr_unique_id = f"{DOMAIN}_status"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def state(self) -> str:
        return "running" if self._manager._running else "stopped"

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        return {
            "mode": self._manager.mode,
            "interval": self._manager.interval,
            "filename": self._manager.filename,
            "start_time": self._manager.start_time.isoformat() if self._manager.start_time else None,
        }


async def async_setup(hass: HomeAssistant, config: Dict[str, Any]) -> bool:
    """Set up the thermal protocol component from configuration.yaml."""
    # Validate configuration
    if DOMAIN not in config:
        return True
    component_config = config[DOMAIN]
    manager = ThermalProtocolManager(hass, component_config)
    # Create storage directory if not exists
    storage_dir = hass.config.path(STORAGE_DIR_NAME)
    try:
        await hass.async_add_executor_job(lambda: _ensure_dir(storage_dir))
    except Exception as err:
        _LOGGER.error("Could not create storage directory %s: %s", storage_dir, err)
        return False
    # Register sensor entity
    status_sensor = ThermalProtocolStatusSensor(manager)
    manager.status_sensor = status_sensor
    async def async_add_entities(entities):
        # Use entity component from sensor domain
        sensor_component: EntityComponent[SensorEntity] = hass.data.get("sensor")
        # Fallback: create component if missing (rare during early startup)
        if sensor_component is None:
            sensor_component = EntityComponent(_LOGGER, "sensor", hass)
            hass.data["sensor"] = sensor_component
        await sensor_component.async_add_entities(entities, True)
    await async_add_entities([status_sensor])

    # Register services
    async def handle_start(call: ServiceCall) -> None:
        mode = call.data.get("mode")
        interval = call.data.get("interval")
        filename = call.data.get("filename")
        await manager.async_start(mode, interval, filename)
    async def handle_stop(call: ServiceCall) -> None:
        await manager.async_stop()
    async def handle_status(call: ServiceCall) -> Dict[str, Any]:
        return await manager.async_status()

    # Register the start service with a simple schema. We avoid using vol.In or
    # complex validators here because the actions UI may ignore fields defined
    # via enumerations. A basic schema will still allow the UI to generate
    # input fields based on the translation and services.yaml definitions.
    hass.services.async_register(
        DOMAIN,
        SERVICE_START,
        handle_start,
        schema=vol.Schema(
            {
                vol.Required("mode"): cv.string,
                vol.Optional("interval"): cv.positive_int,
                vol.Optional("filename"): cv.string,
            }
        ),
    )
    hass.services.async_register(DOMAIN, SERVICE_STOP, handle_stop)
    hass.services.async_register(DOMAIN, SERVICE_STATUS, handle_status)
    # Stop protocol gracefully on Home Assistant stop
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, lambda event: hass.async_create_task(manager.async_stop()))
    return True


def _ensure_dir(directory: str) -> None:
    """Ensure that a directory exists."""
    import os
    if not os.path.exists(directory):
        os.makedirs(directory, exist_ok=True)