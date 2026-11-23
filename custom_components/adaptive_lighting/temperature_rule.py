"""Optional fixed color temperature based on a Home Assistant entity."""

from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant, State

CONF_TEMPERATURE_RULE = "temperature_rule"
SIGNAL_TEMPERATURE_RULE = f"{DOMAIN}_temperature_rule_changed"
_STORE_KEY = f"{DOMAIN}.temperature_rule"


class TemperatureRule(TypedDict):
    """An entity reading, a threshold in Celsius and a color temperature target."""

    entity_id: str
    attribute: NotRequired[str]
    comparison: Literal["below", "at_least"]
    threshold: float
    target: Literal["minimum", "maximum", "custom"]
    kelvin: int


class SharedTemperatureSettings(TypedDict):
    """The shared rule, independently of the profiles' individual rules."""

    shared: bool
    rule: TemperatureRule | None


class TemperatureRules:
    """Persist one shared rule and notify loaded profiles when it changes."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[SharedTemperatureSettings] = Store(hass, 1, _STORE_KEY)
        self._lock = asyncio.Lock()
        self._settings: SharedTemperatureSettings | None = None

    async def async_load(self) -> None:
        """Load once, even when profiles are set up concurrently."""
        async with self._lock:
            if self._settings is None:
                self._settings = await self._store.async_load() or {
                    "shared": False,
                    "rule": None,
                }

    @property
    def shared(self) -> bool:
        """Return whether all profiles use the shared setting."""
        return bool(self._settings and self._settings["shared"])

    def effective(self, personal: TemperatureRule | None) -> TemperatureRule | None:
        """Return the current shared or individual rule."""
        if self._settings and self._settings["shared"]:
            return self._settings["rule"]
        return personal

    async def async_set_shared(
        self, rule: TemperatureRule | None, *, shared: bool
    ) -> None:
        """Publish a shared rule, or restore the individual rules for all profiles."""
        async with self._lock:
            settings: SharedTemperatureSettings = {"shared": shared, "rule": rule}
            if self._settings == settings:
                return
            await self._store.async_save(settings)
            self._settings = settings
        async_dispatcher_send(self.hass, SIGNAL_TEMPERATURE_RULE)


async def async_temperature_rules(hass: HomeAssistant) -> TemperatureRules:
    """Get the rule store shared by profiles and the options flow."""
    if (rules := hass.data.get(_STORE_KEY)) is None:
        rules = hass.data[_STORE_KEY] = TemperatureRules(hass)
    await rules.async_load()
    return rules


def temperature_rule_matches(
    hass: HomeAssistant, rule: TemperatureRule, state: State | None
) -> bool:
    """Compare a valid state or attribute with the Celsius threshold."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return False
    attribute = rule.get("attribute")
    raw = state.attributes.get(attribute) if attribute else state.state
    if isinstance(raw, bool):
        return False
    unit = (
        (
            state.attributes.get("temperature_unit")
            if attribute
            else state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        )
        or state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        or hass.config.units.temperature_unit
    )
    try:
        celsius = TemperatureConverter.convert(
            float(raw), unit, UnitOfTemperature.CELSIUS
        )
    except (TypeError, ValueError, HomeAssistantError):
        return False
    if not math.isfinite(celsius):
        return False
    return (
        celsius < rule["threshold"]
        if rule["comparison"] == "below"
        else celsius >= rule["threshold"]
    )
