"""Optional fixed color temperature based on a Home Assistant entity."""

from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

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
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant, State

CONF_TEMPERATURE_RULE = "temperature_rule"
SIGNAL_TEMPERATURE_RULE = f"{DOMAIN}_temperature_rule_changed"
_STORE_KEY = f"{DOMAIN}.temperature_rule"


type TemperatureDirection = Literal["lower", "upper"]
TEMPERATURE_DIRECTIONS: tuple[TemperatureDirection, ...] = ("lower", "upper")


class TemperatureLimit(TypedDict):
    """One independently enabled threshold and its color temperature."""

    enabled: bool
    threshold: float
    target: Literal["minimum", "maximum", "custom"]
    kelvin: int


class TemperatureRule(TypedDict, total=False):
    """Source and threshold settings for a profile or the shared rule."""

    entity_id: str
    attribute: str
    lower: TemperatureLimit
    upper: TemperatureLimit


def normalize_temperature_rule(
    stored: Mapping[str, Any] | None,
) -> TemperatureRule | None:
    """Read the previous single-rule format without losing the source or target."""
    if stored is None or "comparison" not in stored:
        return cast("TemperatureRule | None", stored)

    limit = TemperatureLimit(
        enabled=True,
        threshold=stored["threshold"],
        target=stored["target"],
        kelvin=stored.get("kelvin", 2700),
    )
    rule = TemperatureRule(entity_id=stored["entity_id"])
    if attribute := stored.get("attribute"):
        rule["attribute"] = attribute
    if stored["comparison"] == "below":
        rule["lower"] = limit
    else:
        rule["upper"] = limit
    return rule


def active_temperature_entity(rule: TemperatureRule | None) -> str | None:
    """Return the source only when at least one threshold is enabled."""
    if rule and any(
        rule.get(direction) and rule[direction]["enabled"]
        for direction in TEMPERATURE_DIRECTIONS
    ):
        return rule.get("entity_id")
    return None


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
                stored = await self._store.async_load()
                self._settings = {
                    "shared": stored["shared"] if stored else False,
                    "rule": normalize_temperature_rule(stored["rule"])
                    if stored
                    else None,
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


def temperature_target(
    hass: HomeAssistant, rule: TemperatureRule, state: State | None
) -> TemperatureLimit | None:
    """Return the enabled matching limit, using the lower limit on overlap."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    attribute = rule.get("attribute")
    raw = state.attributes.get(attribute) if attribute else state.state
    if isinstance(raw, bool):
        return None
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
        return None
    if not math.isfinite(celsius):
        return None
    if (
        (lower := rule.get("lower"))
        and lower["enabled"]
        and celsius <= lower["threshold"]
    ):
        return lower
    if (
        (upper := rule.get("upper"))
        and upper["enabled"]
        and celsius >= upper["threshold"]
    ):
        return upper
    return None
