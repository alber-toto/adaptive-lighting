"""Config flow for Adaptive Lighting integration."""

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    AttributeSelector,
    AttributeSelectorConfig,
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
)

from .const import (  # pylint: disable=unused-import
    BASIC_OPTIONS,
    CONF_LIGHTS,
    DOMAIN,
    EXTRA_VALIDATION,
    NONE_STR,
    VALIDATION_TUPLES,
)
from .day_night import CONF_DAY_NIGHT, DayNightOptionsFlow
from .switch import validate
from .temperature_rule import (
    CONF_TEMPERATURE_RULE,
    TEMPERATURE_DIRECTIONS,
    TemperatureLimit,
    TemperatureRule,
    async_temperature_rules,
    normalize_temperature_rule,
)

_LOGGER = logging.getLogger(__name__)

OPTIONS_FLOW_DESCRIPTION_PLACEHOLDERS = {
    "webapp_url": "https://basnijholt.github.io/adaptive-lighting",
    "docs_url": "https://github.com/basnijholt/adaptive-lighting#readme",
}
ADVANCED_OPTIONS_SECTION = "advanced"

# Home Assistant 2026.11 added native conditional fields to options flows.
_TEMPERATURE_FIELD_VISIBILITY = hasattr(data_entry_flow, "Optional")
if _TEMPERATURE_FIELD_VISIBILITY:
    import probatio as temperature_schema
else:
    import voluptuous as temperature_schema


def _temperature_field(key, default, visible):
    """Use native field dependencies on Home Assistant versions that support them."""
    if _TEMPERATURE_FIELD_VISIBILITY:
        return data_entry_flow.Required(key, default=default, visible=visible)
    return vol.Required(key, default=default)


def _temperature_limit_section(limit):
    """Show the threshold and color only while this limit is enabled."""
    enabled = {"field": "enabled", "value": True}
    custom = {"field": "target", "value": "custom"}
    return data_entry_flow.section(
        temperature_schema.Schema(
            {
                temperature_schema.Required(
                    "enabled",
                    default=limit.get("enabled", False),
                ): BooleanSelector(),
                _temperature_field(
                    "threshold", limit.get("threshold", 20), enabled
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=-100,
                        max=100,
                        step=0.1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="°C",
                    ),
                ),
                _temperature_field(
                    "target", limit.get("target", "custom"), enabled
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=["minimum", "maximum", "custom"],
                        translation_key="temperature_rule_target",
                    ),
                ),
                _temperature_field(
                    "kelvin", limit.get("kelvin", 2700), [enabled, custom]
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=1000,
                        max=10000,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="K",
                    ),
                ),
            },
        ),
    )


def _updated_temperature_limit(submitted, saved) -> TemperatureLimit:
    """Remember a disabled limit and a hidden custom temperature."""
    if not submitted.get("enabled"):
        return TemperatureLimit(
            enabled=False,
            threshold=saved.get("threshold", 20),
            target=saved.get("target", "custom"),
            kelvin=saved.get("kelvin", 2700),
        )
    target = submitted.get("target", saved.get("target", "custom"))
    kelvin = saved.get("kelvin", 2700)
    if target == "custom":
        kelvin = round(submitted.get("kelvin", kelvin))
    return TemperatureLimit(
        enabled=True,
        threshold=submitted.get("threshold", saved.get("threshold", 20)),
        target=target,
        kelvin=kelvin,
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Adaptive Lighting."""

    VERSION = 1

    source_options: dict[str, Any] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Handle the initial step."""
        if user_input is None and self._async_current_entries():
            return await self.async_step_menu()
        return await self.async_step_wait_for_name(user_input)

    async def async_step_menu(self, user_input: dict[str, Any] | None = None):
        """Handle the menu step."""
        if user_input is not None:
            if user_input["action"] != "new":
                entry_id = user_input["action"]
                entry = self.hass.config_entries.async_get_entry(entry_id)
                if entry:
                    self.source_options = {
                        key: value
                        for key, value in entry.options.items()
                        if key != CONF_DAY_NIGHT
                    }
            return await self.async_step_wait_for_name()

        entries = self._async_current_entries()
        options = {"new": "Create new instance"}
        for entry in entries:
            options[entry.entry_id] = f"Duplicate '{entry.title}'"

        return self.async_show_form(
            step_id="menu",
            data_schema=vol.Schema(
                {vol.Required("action", default="new"): vol.In(options)},
            ),
        )

    async def async_step_wait_for_name(self, user_input: dict[str, Any] | None = None):
        """Handle the name step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_NAME])
            self._abort_if_unique_id_configured()
            options = self.source_options
            return self.async_create_entry(
                title=user_input[CONF_NAME],
                data=user_input,
                options=options,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_NAME): str}),
            errors=errors,
        )

    async def async_step_import(self, user_input: dict[str, Any] | None = None):
        """Handle configuration by YAML file."""
        if user_input is None:
            return self.async_abort(reason="no_data")

        await self.async_set_unique_id(user_input[CONF_NAME])
        # Keep a list of switches that are configured via YAML
        data = self.hass.data.setdefault(DOMAIN, {})
        data.setdefault("__yaml__", set()).add(self.unique_id)

        for entry in self._async_current_entries():
            if entry.unique_id == self.unique_id:
                self.hass.config_entries.async_update_entry(entry, data=user_input)
                self._abort_if_unique_id_configured()

        return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,  # noqa: ARG004
    ) -> "OptionsFlowHandler":
        """Get the options flow for this handler."""
        return OptionsFlowHandler()


def validate_options(user_input: dict[str, Any], errors: dict[str, str]) -> None:
    """Validate the options in the OptionsFlow.

    This is an extra validation step because the validators
    in `EXTRA_VALIDATION` cannot be serialized to json.
    """
    for key, (_validate, _) in EXTRA_VALIDATION.items():
        # these are unserializable validators
        value = user_input.get(key)
        try:
            if value is not None and value != NONE_STR:
                _validate(value)
        except vol.Invalid:
            _LOGGER.exception("Configuration option %s=%s is incorrect", key, value)
            errors["base"] = "option_error"


class OptionsFlowHandler(DayNightOptionsFlow):
    """Handle a option flow for Adaptive Lighting."""

    def _flatten_section_input(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Flatten section input by merging nested 'advanced' dict into top level."""
        flat_input: dict[str, Any] = {}
        for key, value in user_input.items():
            if key == ADVANCED_OPTIONS_SECTION and isinstance(value, dict):
                flat_input.update(value)
            else:
                flat_input[key] = value
        return flat_input

    _editing_adaptive = False

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Open the options menu, or process the existing adaptive form."""
        if (
            self._editing_adaptive
            or self.config_entry.source == config_entries.SOURCE_IMPORT
        ):
            return await self.async_step_adaptive(user_input)
        return await self.async_step_settings()

    async def async_step_settings(self, user_input=None):  # noqa: ARG002
        """Show the native options menu."""
        options = ["adaptive", "temperature_rule", "day_night"]
        if self._day_night_settings is not None:
            options.append("day_night_lights")
        return self.async_show_menu(step_id="settings", menu_options=options)

    async def async_step_temperature_rule(
        self, user_input: dict[str, Any] | None = None
    ):
        """Edit the shared or individual rule and its two independently enabled limits."""
        rules = await async_temperature_rules(self.hass)
        personal = normalize_temperature_rule(
            self.config_entry.options.get(CONF_TEMPERATURE_RULE),
        )
        current = rules.effective(personal) or {}
        errors = {}
        read_attribute = bool(current.get("attribute"))
        shared = rules.shared
        if user_input is not None:
            shared = user_input["shared"]
            if rules.shared and not shared:
                await rules.async_set_shared(None, shared=False)
                return self.async_create_entry(title="", data=self.config_entry.options)

            entity_id = user_input.get("entity_id")
            read_attribute = user_input.get("read_attribute", False)
            rule = TemperatureRule(
                lower=_updated_temperature_limit(
                    user_input.get("lower", {}), current.get("lower", {})
                ),
                upper=_updated_temperature_limit(
                    user_input.get("upper", {}), current.get("upper", {})
                ),
            )
            if entity_id:
                rule["entity_id"] = entity_id
            if entity_id and read_attribute:
                known_attribute = (
                    user_input.get("attribute")
                    if entity_id == current.get("entity_id")
                    else None
                )
                if not known_attribute:
                    self._pending_temperature_rule = (shared, rule)
                    self._suggested_temperature_attribute = (
                        current.get("attribute")
                        if current.get("entity_id") == entity_id
                        else None
                    ) or ("temperature" if entity_id.startswith("weather.") else None)
                    return await self.async_step_temperature_attribute()
                rule["attribute"] = known_attribute
            if not entity_id and (rule["lower"]["enabled"] or rule["upper"]["enabled"]):
                errors["entity_id"] = "temperature_source_required"
                current = rule
            else:
                return await self._save_temperature_rule(shared, rule)

        entity_id = current.get("entity_id")
        source = temperature_schema.Optional(
            "entity_id",
            description={"suggested_value": entity_id} if entity_id else None,
        )
        fields: dict[Any, Any] = {
            temperature_schema.Required("shared", default=shared): BooleanSelector(),
            source: EntitySelector(
                EntitySelectorConfig(domain=["sensor", "weather", "climate"]),
            ),
            _temperature_field(
                "read_attribute",
                read_attribute,
                {"field": "entity_id", "operator": "exists"},
            ): BooleanSelector(),
        }
        if _TEMPERATURE_FIELD_VISIBILITY and entity_id:
            fields[
                data_entry_flow.Optional(
                    "attribute",
                    description={"suggested_value": current["attribute"]}
                    if current.get("attribute")
                    else None,
                    visible=[
                        {"field": "read_attribute", "value": True},
                        {"field": "entity_id", "value": entity_id},
                    ],
                )
            ] = AttributeSelector(AttributeSelectorConfig(entity_id=entity_id))
        for direction in TEMPERATURE_DIRECTIONS:
            fields[temperature_schema.Required(direction)] = _temperature_limit_section(
                current.get(direction, {})
            )
        return self.async_show_form(
            step_id="temperature_rule",
            data_schema=temperature_schema.Schema(fields),
            errors=errors,
        )

    async def async_step_temperature_attribute(self, user_input=None):
        """Select a property of the previously chosen entity."""
        shared, rule = self._pending_temperature_rule
        if user_input is not None:
            rule["attribute"] = user_input["attribute"]
            return await self._save_temperature_rule(shared, rule)

        suggested = self._suggested_temperature_attribute
        attribute = (
            temperature_schema.Required("attribute", default=suggested)
            if suggested
            else temperature_schema.Required("attribute")
        )
        return self.async_show_form(
            step_id="temperature_attribute",
            data_schema=temperature_schema.Schema(
                {
                    attribute: AttributeSelector(
                        AttributeSelectorConfig(entity_id=rule["entity_id"])
                    )
                },
            ),
        )

    async def _save_temperature_rule(self, shared, rule):
        """Keep local rules independent from the shared configuration."""
        options = dict(self.config_entry.options)
        if shared:
            rules = await async_temperature_rules(self.hass)
            await rules.async_set_shared(rule, shared=True)
        elif rule is None:
            options.pop(CONF_TEMPERATURE_RULE, None)
        else:
            options[CONF_TEMPERATURE_RULE] = rule
        return self.async_create_entry(title="", data=options)

    async def async_step_adaptive(self, user_input: dict[str, Any] | None = None):
        """Handle options flow with collapsible sections."""
        self._editing_adaptive = True
        conf = self.config_entry
        data = validate(conf)
        form_data = {**conf.data, **conf.options}
        if conf.source == config_entries.SOURCE_IMPORT:
            return self.async_show_form(
                step_id="init",
                data_schema=None,
                description_placeholders=OPTIONS_FLOW_DESCRIPTION_PLACEHOLDERS,
            )
        errors: dict[str, str] = {}
        if user_input is not None:
            flat_input = self._flatten_section_input(user_input)
            validate_options(flat_input, errors)
            if not errors:
                for key in (CONF_DAY_NIGHT, CONF_TEMPERATURE_RULE):
                    if key in conf.options:
                        flat_input[key] = conf.options[key]
                return self.async_create_entry(title="", data=flat_input)
            data.update(flat_input)
            form_data.update(flat_input)

        # Validate that all configured lights still exist
        all_lights = set(self.hass.states.async_entity_ids("light"))
        for configured_light in data[CONF_LIGHTS]:
            if configured_light not in all_lights:
                errors[CONF_LIGHTS] = "entity_missing"
                _LOGGER.error(
                    "%s: light entity %s is configured, but was not found",
                    data[CONF_NAME],
                    configured_light,
                )

        to_replace: dict[str, Any] = {
            CONF_LIGHTS: EntitySelector(
                EntitySelectorConfig(
                    domain="light",
                    multiple=True,
                ),
            ),
        }

        basic_schema: dict[vol.Marker, Any] = {}
        advanced_schema: dict[vol.Marker, Any] = {}
        for name, default, validation in VALIDATION_TUPLES:
            key = vol.Optional(name, default=form_data.get(name, default))
            schema = basic_schema if name in BASIC_OPTIONS else advanced_schema
            schema[key] = to_replace.get(name, validation)

        full_schema = {
            **basic_schema,
            vol.Required(ADVANCED_OPTIONS_SECTION): data_entry_flow.section(
                vol.Schema(advanced_schema),
                data_entry_flow.SectionConfig(collapsed=True),
            ),
        }

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(full_schema),
            errors=errors,
            description_placeholders=OPTIONS_FLOW_DESCRIPTION_PLACEHOLDERS,
        )
