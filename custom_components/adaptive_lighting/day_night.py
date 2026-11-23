"""Day and night settings for an Adaptive Lighting profile."""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict, cast

import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.components.light import ATTR_EFFECT_LIST, ATTR_SUPPORTED_COLOR_MODES
from homeassistant.components.light.const import COLOR_MODES_COLOR
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry
from homeassistant.helpers.selector import (
    AreaSelector,
    ColorRGBSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
)

from .const import CONF_LIGHTS
from .hass_utils import area_entities

CONF_DAY_NIGHT = "day_night"
type Phase = Literal["day", "night"]
PHASES: tuple[Phase, ...] = ("day", "night")
_KEEP = "keep"
_INHERIT = "inherit"
_POWER_OPTIONS = [_KEEP, "on", "off"]


class LightSettings(TypedDict, total=False):
    """The explicitly chosen settings for a light during one phase."""

    power: str
    brightness: int
    rgb_color: list[int]
    effect: str


class DayNightSettings(TypedDict):
    """The common settings and light exceptions of a profile."""

    area: str | None
    day: LightSettings
    night: LightSettings
    exceptions: dict[str, dict[Phase, LightSettings]]


def profile_lights(
    hass: HomeAssistant,
    lights: list[str],
    settings: DayNightSettings | None,
) -> list[str]:
    """Add current area members to the explicitly selected lights."""
    if settings is None or not (area := settings["area"]):
        return lights
    return sorted(
        set(lights)
        | {
            entity
            for entity in area_entities(hass, area)
            if entity.startswith("light.")
        },
    )


def light_settings(
    settings: DayNightSettings,
    phase: Phase,
    light: str,
) -> LightSettings:
    """Resolve the phase defaults and override only the settings supplied."""
    values = settings["exceptions"].get(light, {}).get(phase, {})
    result: LightSettings = {**settings[phase], **values}
    if result.get("power") == "off_always":
        result["power"] = "off"
    if "effect" in values:
        result.pop("rgb_color", None)
    return result


def _optional(key: str, values: Mapping[str, Any]) -> vol.Optional:
    """Prefill a field without preventing the user from clearing it."""
    return vol.Optional(
        key,
        description={"suggested_value": values[key]} if key in values else None,
    )


def _phase_section(
    values: LightSettings,
    *,
    color: bool,
    effects: list[str] | None = None,
) -> data_entry_flow.section:
    """Build the Home Assistant fields for one phase."""
    power = _POWER_OPTIONS if effects is None else [_INHERIT, *_POWER_OPTIONS]
    saved_power = values.get("power", power[0])
    if saved_power == "off_always":
        saved_power = "off"
    fields: dict[Any, Any] = {
        vol.Required("power", default=saved_power): SelectSelector(
            SelectSelectorConfig(options=power, translation_key="day_night_power"),
        ),
        _optional("brightness", values): NumberSelector(
            NumberSelectorConfig(min=1, max=100, step=1, unit_of_measurement="%"),
        ),
    }
    if color:
        fields[_optional("rgb_color", values)] = ColorRGBSelector()
    if effects:
        fields[_optional("effect", values)] = SelectSelector(
            SelectSelectorConfig(options=effects),
        )
    return data_entry_flow.section(vol.Schema(fields))


def _phase_settings(values: dict[str, Any]) -> LightSettings:
    """Keep off separate from brightness and keep omitted settings inherited."""
    result: LightSettings = {}
    if values["power"] != _INHERIT:
        result["power"] = values["power"]
    if values["power"] != "off":
        if "brightness" in values:
            result["brightness"] = round(values["brightness"])
        if "rgb_color" in values:
            result["rgb_color"] = list(values["rgb_color"])
        if "effect" in values:
            result["effect"] = values["effect"]
    return result


class DayNightOptionsFlow(config_entries.OptionsFlow):
    """Edit day and night inside an existing Adaptive Lighting profile."""

    _exception_light: str

    @property
    def _day_night_settings(self) -> DayNightSettings | None:
        return cast(
            "DayNightSettings | None", self.config_entry.options.get(CONF_DAY_NIGHT)
        )

    @property
    def _configured_lights(self) -> list[str]:
        entry = self.config_entry
        return cast(
            "list[str]", entry.options.get(CONF_LIGHTS, entry.data.get(CONF_LIGHTS, []))
        )

    async def async_step_day_night(self, user_input: dict[str, Any] | None = None):
        """Edit the area's common day and night settings."""
        saved = self._day_night_settings
        values = user_input if user_input is not None else saved or {}
        errors: dict[str, str] = {}
        if user_input is not None:
            area = user_input.get("area")
            lights = user_input[CONF_LIGHTS]
            if area and not area_registry.async_get(self.hass).async_get_area(area):
                errors["area"] = "unknown_area"
            if not (area or lights):
                errors["base"] = "required_targets"
            if not errors:
                settings = DayNightSettings(
                    area=area,
                    day=_phase_settings(user_input["day"]),
                    night=_phase_settings(user_input["night"]),
                    exceptions=saved["exceptions"] if saved else {},
                )
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_LIGHTS: lights,
                        CONF_DAY_NIGHT: settings,
                    },
                )

        form_values = {key: value for key, value in values.items() if value is not None}
        return self.async_show_form(
            step_id="day_night",
            data_schema=vol.Schema(
                {
                    _optional("area", form_values): AreaSelector(),
                    vol.Required(
                        CONF_LIGHTS,
                        default=form_values.get(CONF_LIGHTS, self._configured_lights),
                    ): EntitySelector(
                        EntitySelectorConfig(domain="light", multiple=True),
                    ),
                    **{
                        phase: _phase_section(values.get(phase, {}), color=True)
                        for phase in PHASES
                    },
                },
            ),
            errors=errors,
        )

    async def async_step_day_night_lights(
        self,
        user_input: dict[str, Any] | None = None,
    ):
        """Choose a light in the profile for a day and night exception."""
        settings = self._day_night_settings
        assert settings is not None
        lights = set(profile_lights(self.hass, self._configured_lights, settings))
        lights.update(settings["exceptions"])
        if not lights:
            return self.async_abort(reason="no_zone_lights")
        if user_input is not None:
            self._exception_light = user_input["light"]
            return await self.async_step_day_night_exception()
        return self.async_show_form(
            step_id="day_night_lights",
            data_schema=vol.Schema(
                {
                    vol.Required("light"): EntitySelector(
                        EntitySelectorConfig(
                            domain="light",
                            include_entities=sorted(lights),
                        ),
                    ),
                },
            ),
        )

    async def async_step_day_night_exception(
        self,
        user_input: dict[str, Any] | None = None,
    ):
        """Set this light's exceptions without changing the common settings."""
        settings = self._day_night_settings
        assert settings is not None
        light = self._exception_light
        saved = settings["exceptions"].get(light, {})
        values = user_input if user_input is not None else saved
        errors: dict[str, str] = {}
        if user_input is not None:
            if any(
                {"rgb_color", "effect"} <= user_input[phase].keys()
                and user_input[phase]["power"] != "off"
                for phase in PHASES
            ):
                errors["base"] = "color_or_effect"
            else:
                exceptions = dict(settings["exceptions"])
                updated = {
                    phase: _phase_settings(user_input[phase]) for phase in PHASES
                }
                if any(updated.values()):
                    exceptions[light] = updated
                else:
                    exceptions.pop(light, None)
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_DAY_NIGHT: {**settings, "exceptions": exceptions},
                    },
                )

        state = self.hass.states.get(light)
        attributes = state.attributes if state else {}
        effects = set(attributes.get(ATTR_EFFECT_LIST) or [])
        effects.update(value["effect"] for value in saved.values() if "effect" in value)
        color = bool(
            COLOR_MODES_COLOR.intersection(
                attributes.get(ATTR_SUPPORTED_COLOR_MODES) or [],
            ),
        )
        color |= any("rgb_color" in value for value in saved.values())
        return self.async_show_form(
            step_id="day_night_exception",
            data_schema=vol.Schema(
                {
                    phase: _phase_section(
                        values.get(phase, {}),
                        color=color,
                        effects=sorted(effects),
                    )
                    for phase in PHASES
                },
            ),
            errors=errors,
            description_placeholders={"light": state.name if state else light},
        )
