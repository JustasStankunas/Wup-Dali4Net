"""DALI 4Net light platform."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from typing import Any

import voluptuous as vol

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ColorMode,
    LightEntity,
)
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, CONF_UNIQUE_ID
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType

from .const import (
    ADDR_BROADCAST,
    ADDR_GROUP,
    ADDR_INDIVIDUAL,
    CMD_BYTE,
    CONF_ADDRESS,
    CONF_DEFAULT_LEVEL,
    CONF_DALI_LINE,
    CONF_LIGHTS,
    CONF_POLL_ADDRESS,
    CONTROL_NONE,
    DEFAULT_LEVEL_PCT,
    DEFAULT_PORT,
    MODE_DALI16,
)

_LOGGER = logging.getLogger(__name__)


def _pct_to_dali(pct: float) -> int:
    """Percentage (0-100) → DALI arc power level (0-254), logarithmic scale."""
    if pct <= 0:
        return 0
    return max(1, min(254, round(1 + 253 * math.log10(pct * 10) / 3)))


def _dali_to_brightness(level: int) -> int:
    """DALI arc power level (0-254) → HA brightness (0-255), logarithmic scale."""
    if level == 0:
        return 0
    pct = 10 ** ((level - 1) * 3 / 253) / 10
    return max(1, min(255, round(pct * 255 / 100)))


def _parse_dali_addr(value: str) -> tuple[str, int]:
    """'A5' → (ADDR_INDIVIDUAL, 5), 'G0' → (ADDR_GROUP, 0), 'broadcast' → (ADDR_BROADCAST, 0)."""
    v = value.strip().upper()
    if v in ("BC", "BROADCAST"):
        return ADDR_BROADCAST, 0
    m = re.fullmatch(r"([AG])(\d+)", v)
    if not m:
        raise vol.Invalid(f"Invalid DALI address '{value}'. Use A0-A63, G0-G15, or broadcast")
    kind, num = m.group(1), int(m.group(2))
    if kind == "G":
        if not 0 <= num <= 15:
            raise vol.Invalid(f"Group must be G0-G15, got G{num}")
        return ADDR_GROUP, num
    if not 0 <= num <= 63:
        raise vol.Invalid(f"Individual must be A0-A63, got A{num}")
    return ADDR_INDIVIDUAL, num


def _validate_dali_addr(value: str) -> str:
    _parse_dali_addr(value)
    return value.strip().upper()


def _validate_dali_individual_addr(value: str) -> str:
    addr_type, _ = _parse_dali_addr(value)
    if addr_type != ADDR_INDIVIDUAL:
        raise vol.Invalid(f"poll_address must be an individual address (A0-A63), got '{value}'")
    return value.strip().upper()


LIGHT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_DALI_LINE, default=0): vol.All(int, vol.Range(min=0, max=3)),
        vol.Required(CONF_ADDRESS): _validate_dali_addr,
        vol.Optional(CONF_DEFAULT_LEVEL, default=DEFAULT_LEVEL_PCT): vol.All(
            int, vol.Range(min=1, max=100)
        ),
        vol.Optional(CONF_POLL_ADDRESS): _validate_dali_individual_addr,
    }
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_HOST): cv.string,
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
        vol.Optional(CONF_NAME): cv.string,
        vol.Required(CONF_LIGHTS): vol.All(cv.ensure_list, [LIGHT_SCHEMA]),
    }
)


def setup_platform(
    hass,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info=None,
) -> None:
    hub = Dali4NetHub(config[CONF_HOST], config[CONF_PORT])
    hub_id = config.get(CONF_NAME) or config[CONF_HOST]
    lights_cfg = [
        cfg if CONF_UNIQUE_ID in cfg
        else {**cfg, CONF_UNIQUE_ID: f"wup_dali4net_{hub_id}_{cfg[CONF_DALI_LINE]}_{cfg[CONF_ADDRESS]}"}
        for cfg in config[CONF_LIGHTS]
    ]
    poll_lines = {
        cfg[CONF_DALI_LINE]
        for cfg in lights_cfg
        if _parse_dali_addr(cfg[CONF_ADDRESS])[0] == ADDR_INDIVIDUAL
        or CONF_POLL_ADDRESS in cfg
    }
    for line in poll_lines:
        hub.enable_line_polling(line)
    add_entities(
        [Dali4NetLight(hub, cfg) for cfg in lights_cfg],
        update_before_add=True,
    )


# ---------------------------------------------------------------------------
# Modbus hub
# ---------------------------------------------------------------------------


class Dali4NetHub:
    """Thread-safe Modbus TCP connection to one DALI 4Net device."""

    def __init__(self, host: str, port: int) -> None:
        from pyModbusTCP.client import ModbusClient

        self._client = ModbusClient(
            host=host, port=port, timeout=5, auto_open=True, auto_close=False
        )
        self._seq = 0
        self._lock = threading.Lock()

    def _next_seq(self) -> int:
        self._seq = self._seq % 254 + 1
        return self._seq

    def send_dali16(
        self,
        unit_id: int,
        dali_mid: int,
        dali_lo: int,
        control: int = CONTROL_NONE,
    ) -> list[int] | None:
        """Write DALI 16-bit command via FC23; return 5 response words or None."""
        with self._lock:
            seq = self._next_seq()
            regs = [
                (CMD_BYTE << 8) | seq,
                (control << 8) | MODE_DALI16,
                0x0000,
                (dali_mid << 8) | dali_lo,
                0x0000,
                0x0000,
            ]
            self._client.unit_id = unit_id
            try:
                return self._client.write_read_multiple_registers(
                    write_addr=100,
                    write_values=regs,
                    read_addr=101,
                    read_nb=5,
                )
            except Exception as err:
                _LOGGER.error("Modbus error talking to DALI 4Net: %s", err)
                return None

    def enable_line_polling(self, dali_line: int) -> None:
        """Enable DALI 4Net automatic polling for a line (Register 1)."""
        with self._lock:
            self._client.unit_id = 0xFF
            current = self._client.read_holding_registers(1, 4) or [0, 0, 0, 0]
            regs = list(current)
            regs[dali_line] = regs[dali_line] | 0x0100
            ok = self._client.write_multiple_registers(1, regs)
            _LOGGER.debug("enable_line_polling line=%d regs=%s ok=%s", dali_line, regs, ok)

    def query_status(self, unit_id: int, addr: int) -> dict | None:
        """Read DALI status from polled register 9100+addr (FC03)."""
        with self._lock:
            self._client.unit_id = unit_id
            result = self._client.read_holding_registers(9100, addr + 1)
        if not result or len(result) < addr + 1:
            return None
        word = result[addr]
        ext = (word >> 8) & 0xFF
        sta = word & 0xFF
        return {
            "lamp_failure": bool(sta & 0x02),
            "gear_failure": bool(sta & 0x01),
            "comm_error": bool(ext & 0x01),
            "power_cycle": bool(sta & 0x80),
        }

    def query_level(self, unit_id: int, addr: int) -> int | None:
        """Read DALI actual level from polled register 9000+addr (FC03).

        Returns 0–254 or None (no device / comms error).
        """
        with self._lock:
            self._client.unit_id = unit_id
            result = self._client.read_holding_registers(9000, addr + 1)
        _LOGGER.debug("query_level unit=%d addr=%d result=%s", unit_id, addr, result)
        if not result or len(result) < addr + 1:
            return None
        word = result[addr]
        short_addr = (word >> 8) & 0xFF
        if short_addr == 0xFF:
            _LOGGER.debug("query_level no device at addr=%d (short_addr=0xFF)", addr)
            return None
        actual_level = word & 0xFF
        return actual_level


# ---------------------------------------------------------------------------
# Address helpers
# ---------------------------------------------------------------------------


def _unit_id(dali_line: int) -> int:
    """DALI line 0–3 → Modbus unit ID (bitwise)."""
    return 1 << dali_line


def _dapc_addr(addr_type: str, addr_num: int) -> int:
    """Address byte for DAPC (direct arc power). Bit 0 = 0."""
    if addr_type == ADDR_BROADCAST:
        return 0xFE
    if addr_type == ADDR_GROUP:
        return 0x80 | ((addr_num & 0x0F) << 1)
    return (addr_num & 0x3F) << 1



# ---------------------------------------------------------------------------
# Light entity
# ---------------------------------------------------------------------------


class Dali4NetLight(LightEntity):
    """A DALI gear/group/broadcast addressable as an HA light."""

    _attr_should_poll = True

    def __init__(self, hub: Dali4NetHub, config: dict) -> None:
        self._hub = hub
        self._attr_name = config[CONF_NAME]
        self._attr_unique_id = config.get(CONF_UNIQUE_ID)

        dali_line: int = config[CONF_DALI_LINE]
        addr_type, addr_num = _parse_dali_addr(config[CONF_ADDRESS])

        self._unit_id = _unit_id(dali_line)
        self._dapc_addr = _dapc_addr(addr_type, addr_num)

        self._attr_icon = (
            "mdi:lightbulb-group" if addr_type == ADDR_GROUP
            else "mdi:lightbulb-multiple" if addr_type == ADDR_BROADCAST
            else "mdi:lightbulb"
        )

        poll_str = config.get(CONF_POLL_ADDRESS)
        if addr_type == ADDR_INDIVIDUAL:
            self._poll_addr = addr_num
            self._can_poll = True
        elif poll_str is not None:
            _, self._poll_addr = _parse_dali_addr(poll_str)
            self._can_poll = True
        else:
            self._poll_addr = None
            self._can_poll = False

        pct = config.get(CONF_DEFAULT_LEVEL, DEFAULT_LEVEL_PCT)
        self._default_dali_level = _pct_to_dali(pct)

        self._last_command_time: float = 0.0
        self._fault: dict = {}
        self._attr_brightness: int | None = None
        self._attr_is_on: bool | None = None
        self._attr_available = True
        # Groups/broadcast: HA should not expect exact state feedback
        self._attr_assumed_state = not self._can_poll

    @property
    def extra_state_attributes(self) -> dict:
        return self._fault

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        return {ColorMode.BRIGHTNESS}

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.BRIGHTNESS

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def turn_on(self, **kwargs: Any) -> None:
        _LOGGER.debug("turn_on kwargs=%s default_dali=%d", kwargs, self._default_dali_level)
        brightness: int | None = kwargs.get(ATTR_BRIGHTNESS)

        if brightness is not None:
            dali_level = _pct_to_dali(brightness * 100 / 255)
        else:
            dali_level = self._default_dali_level
        self._hub.send_dali16(self._unit_id, self._dapc_addr, dali_level)
        self._last_command_time = time.monotonic()
        self._attr_brightness = _dali_to_brightness(dali_level)
        self._attr_is_on = True
        self.schedule_update_ha_state()

    def turn_off(self, **kwargs: Any) -> None:
        self._hub.send_dali16(self._unit_id, self._dapc_addr, 0)
        self._last_command_time = time.monotonic()
        self._attr_is_on = False
        self._attr_brightness = 0
        self.schedule_update_ha_state()

    # ------------------------------------------------------------------
    # State polling (individual addresses only)
    # ------------------------------------------------------------------

    def update(self) -> None:
        if not self._can_poll:
            return
        if time.monotonic() - self._last_command_time < 3.0:
            return

        level = self._hub.query_level(self._unit_id, self._poll_addr)

        if level is None:
            self._attr_available = False
            return

        self._attr_available = True
        if level == 0:
            self._attr_is_on = False
            self._attr_brightness = 0
        else:
            self._attr_is_on = True
            self._attr_brightness = _dali_to_brightness(level)

        status = self._hub.query_status(self._unit_id, self._poll_addr)
        if status is not None:
            self._fault = status
