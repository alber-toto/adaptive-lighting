"""Test day and night settings through Home Assistant's options and actions."""

import json
from datetime import UTC, datetime, timedelta

from homeassistant import data_entry_flow
from homeassistant.components.adaptive_lighting.const import DOMAIN
from homeassistant.components.adaptive_lighting.day_night import CONF_DAY_NIGHT
from homeassistant.components.adaptive_lighting.temperature_rule import (
    CONF_TEMPERATURE_RULE,
    async_temperature_rules,
    normalize_temperature_rule,
)
from homeassistant.components.light import ATTR_EFFECT, LightEntityFeature
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_validation import custom_serializer
from homeassistant.setup import async_setup_component

from tests.common import MockConfigEntry, async_fire_time_changed

try:
    from probatio import to_field_list
except ImportError:
    from voluptuous_serialize import convert as to_field_list


async def _submit(hass, result, user_input):
    """Submit the values a Home Assistant form sends."""
    if schema := result.get("data_schema"):
        json.dumps(to_field_list(schema, custom_serializer=custom_serializer))
    return await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input=user_input,
    )


async def _open_settings(hass, entry, step):
    """Open an editor from the existing Adaptive Lighting options."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    return await _submit(hass, result, {"next_step_id": step})


async def test_day_night_editor_round_trip(hass):
    """Store area and light settings in the existing profile and reopen them."""
    area = ar.async_get(hass).async_create("Living room")
    registry = er.async_get(hass)
    shapes = registry.async_get_or_create("light", "test", "shapes")
    registry.async_update_entity(shapes.entity_id, area_id=area.id)
    hass.states.async_set(
        shapes.entity_id,
        "off",
        {"effect_list": ["TV Simulation", "Night"], "supported_color_modes": ["rgb"]},
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Main floor",
        data={"name": "Main floor"},
        options={"min_brightness": 12},
    )
    entry.add_to_hass(hass)
    result = await _open_settings(hass, entry, "day_night")
    day = {"power": "on", "brightness": 70}
    night = {"power": "on", "brightness": 50}
    result = await _submit(
        hass,
        result,
        {"lights": ["light.left"], "area": area.id, "day": day, "night": night},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["min_brightness"] == 12
    expected_settings = {
        "area": area.id,
        "day": day,
        "night": night,
        "exceptions": {},
    }
    assert entry.options[CONF_DAY_NIGHT] == expected_settings

    result = await _open_settings(hass, entry, "day_night_lights")
    assert set(result["data_schema"].schema["light"].config["include_entities"]) == {
        "light.left",
        shapes.entity_id,
    }
    result = await _submit(hass, result, {"light": shapes.entity_id})
    day_fields = result["data_schema"].schema["day"].schema.schema
    assert day_fields["effect"].config["options"] == ["Night", "TV Simulation"]
    assert "rgb_color" in day_fields
    result = await _submit(
        hass,
        result,
        {
            "day": {
                "power": "inherit",
                "effect": "TV Simulation",
                "rgb_color": [1, 2, 3],
            },
            "night": {"power": "inherit"},
        },
    )
    assert result["errors"] == {"base": "color_or_effect"}
    result = await _submit(
        hass,
        result,
        {
            "day": {"power": "inherit", "brightness": 40, "effect": "TV Simulation"},
            "night": {"power": "inherit", "rgb_color": [225, 0, 255]},
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_DAY_NIGHT]["exceptions"] == {
        shapes.entity_id: {
            "day": {"brightness": 40, "effect": "TV Simulation"},
            "night": {"rgb_color": [225, 0, 255]},
        },
    }

    result = await _open_settings(hass, entry, "day_night_lights")
    result = await _submit(hass, result, {"light": "light.left"})
    night_fields = result["data_schema"].schema["night"].schema.schema
    assert "effect" not in night_fields
    assert "rgb_color" not in night_fields
    assert "off_always" not in night_fields["power"].config["options"]
    await _submit(
        hass,
        result,
        {"day": {"power": "inherit"}, "night": {"power": "off"}},
    )
    assert entry.options[CONF_DAY_NIGHT]["exceptions"]["light.left"]["night"] == {
        "power": "off",
    }

    result = await _open_settings(hass, entry, "day_night_lights")
    result = await _submit(hass, result, {"light": "light.left"})
    await _submit(
        hass,
        result,
        {"day": {"power": "inherit"}, "night": {"power": "inherit"}},
    )
    assert "light.left" not in entry.options[CONF_DAY_NIGHT]["exceptions"]
    assert hass.states.get(shapes.entity_id).state == "off"


async def test_day_night_requires_targets(hass):
    """Invalid input stays in the editor without saving a profile."""
    entry = MockConfigEntry(domain=DOMAIN, title="Test", data={"name": "Test"})
    entry.add_to_hass(hass)
    result = await _open_settings(hass, entry, "day_night")
    result = await _submit(
        hass,
        result,
        {"lights": [], "day": {"power": "on"}, "night": {"power": "off"}},
    )
    assert result["errors"] == {"base": "required_targets"}
    assert CONF_DAY_NIGHT not in entry.options


async def _test_lights(hass, calls):
    """Register a light platform substitute that reports real state changes."""
    attrs = {
        "supported_features": LightEntityFeature.TRANSITION | LightEntityFeature.EFFECT,
        "supported_color_modes": ["rgb"],
        "effect_list": ["TV Simulation", "Night"],
    }

    async def apply(call):
        data = dict(call.data)
        calls.append((call.service, data))
        light = data[ATTR_ENTITY_ID]
        previous = hass.states.get(light)
        hass.states.async_set(
            light,
            "off" if call.service == "turn_off" else "on",
            {
                **previous.attributes,
                **{k: v for k, v in data.items() if k != ATTR_ENTITY_ID},
            },
            context=call.context,
        )

    await async_setup_component(hass, "light", {})
    hass.services.async_register("light", "turn_on", apply)
    hass.services.async_register("light", "turn_off", apply)
    for light in ("light.left", "light.right", "light.shapes", "light.strip"):
        hass.states.async_set(light, "off", attrs)


async def test_solar_and_switch_action_share_settings(hass, freezer):
    """Use one profile for transitions, per-light levels, effect, RGB and the physical switch."""
    freezer.move_to(datetime(2026, 1, 10, 23, tzinfo=UTC))
    hass.config.time_zone = "UTC"
    calls = []
    await _test_lights(hass, calls)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Main floor",
        data={"name": "Main floor"},
        options={
            "lights": ["light.left", "light.right", "light.shapes", "light.strip"],
            "sunrise_time": "08:00:00",
            "sunset_time": "20:00:00",
            "transition": 10,
            "initial_transition": 1,
            "brightness_mode": "linear",
            CONF_DAY_NIGHT: {
                "area": None,
                "day": {"power": "on", "brightness": 80},
                "night": {"power": "on", "brightness": 30},
                "exceptions": {
                    "light.left": {"night": {"power": "off_always"}},
                    "light.right": {"night": {"brightness": 50}},
                    "light.shapes": {
                        "day": {"effect": "TV Simulation"},
                        "night": {"effect": "Night"},
                    },
                    "light.strip": {"night": {"rgb_color": [225, 0, 255]}},
                },
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert calls == []  # Startup does not switch power on.
    action_data = {
        "entity_id": "switch.adaptive_lighting_main_floor",
        "mode": "turn_on",
    }

    await hass.services.async_call(
        DOMAIN,
        "apply_day_night",
        action_data,
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("light.left").state == "off"
    assert hass.states.get("light.right").attributes["brightness"] == 128
    assert hass.states.get("light.strip").attributes["rgb_color"] == [225, 0, 255]
    assert hass.states.get("light.strip").attributes["brightness"] == 76
    assert all(data.get(ATTR_EFFECT) != "Night" for _, data in calls)

    after_fade = datetime(2026, 1, 10, 23, tzinfo=UTC) + timedelta(seconds=2)
    freezer.move_to(after_fade)
    async_fire_time_changed(hass, after_fade)
    await hass.async_block_till_done()
    assert hass.states.get("light.shapes").attributes["effect"] == "Night"
    await hass.services.async_call(
        DOMAIN,
        "apply_day_night",
        action_data,
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("light.left").attributes["brightness"] == 255

    await hass.services.async_call(
        DOMAIN,
        "apply_day_night",
        {**action_data, "mode": "turn_off"},
        blocking=True,
    )
    assert hass.states.get("light.right").state == "off"

    sunrise = datetime(2026, 1, 11, 8, tzinfo=UTC)
    freezer.move_to(sunrise)
    async_fire_time_changed(hass, sunrise)
    await hass.async_block_till_done()
    assert hass.states.get("light.left").state == "on"
    assert hass.states.get("light.left").attributes["transition"] == 10

    sunset = datetime(2026, 1, 11, 20, tzinfo=UTC)
    freezer.move_to(sunset)
    async_fire_time_changed(hass, sunset)
    await hass.async_block_till_done()
    assert hass.states.get("light.left").state == "off"
    assert hass.states.get("light.left").attributes["transition"] == 10
    assert hass.states.get("light.shapes").attributes["effect"] == "Night"


async def test_on_button_can_override_a_phase_with_all_lights_off(hass, freezer):
    """A scheduled all-off phase still permits a deliberate manual turn-on."""
    freezer.move_to(datetime(2026, 1, 11, 12, tzinfo=UTC))
    hass.config.time_zone = "UTC"
    calls = []
    await _test_lights(hass, calls)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen",
        data={"name": "Kitchen"},
        options={
            "lights": ["light.left", "light.right"],
            "sunrise_time": "08:00:00",
            "sunset_time": "20:00:00",
            CONF_DAY_NIGHT: {
                "area": None,
                "day": {"power": "off"},
                "night": {"power": "on", "brightness": 30},
                "exceptions": {},
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    target = {"entity_id": "switch.adaptive_lighting_kitchen"}
    await hass.services.async_call(
        DOMAIN,
        "apply_day_night",
        {**target, "mode": "turn_on"},
        blocking=True,
    )
    assert hass.states.is_state("light.left", "on")
    assert hass.states.is_state("light.right", "on")

    await hass.services.async_call(
        DOMAIN,
        "apply_day_night",
        {**target, "mode": "apply"},
        blocking=True,
    )
    assert hass.states.is_state("light.left", "off")
    assert hass.states.is_state("light.right", "off")


async def test_temperature_rule_uses_attribute_and_restores_individual_rules(
    hass, freezer
):
    """Share a weather attribute and restore each profile's own color setting."""
    freezer.move_to(datetime(2026, 1, 11, 12, tzinfo=UTC))
    hass.config.time_zone = "UTC"
    hass.states.async_set("sensor.patio", "59", {"unit_of_measurement": "°F"})
    hass.states.async_set(
        "weather.house", "cloudy", {"temperature": 13, "temperature_unit": "°C"}
    )
    calls = []
    await _test_lights(hass, calls)
    entries = []
    for name, light, kelvin, min_kelvin, max_kelvin in (
        ("Kitchen", "light.left", 2300, 2000, 5400),
        ("Bedroom", "light.right", 3100, 2200, 5000),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={"name": name},
            options={
                "lights": [light],
                "min_color_temp": min_kelvin,
                "max_color_temp": max_kelvin,
                CONF_TEMPERATURE_RULE: {
                    "entity_id": "sensor.patio",
                    "comparison": "below",
                    "threshold": 20,
                    "target": "custom",
                    "kelvin": kelvin,
                },
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        entries.append(entry)
    await hass.async_block_till_done()
    kitchen, bedroom = entries

    def targets():
        return [
            hass.states.get(
                f"switch.adaptive_lighting_{entry.title.lower()}"
            ).attributes["color_temp_kelvin"]
            for entry in entries
        ]

    assert targets() == [2300, 3100]
    result = await _open_settings(hass, kitchen, "temperature_rule")
    input_rule = {
        "entity_id": "weather.house",
        "shared": True,
        "read_attribute": True,
        "lower": {
            "enabled": True,
            "threshold": 20,
            "target": "custom",
            "kelvin": 2700,
        },
        "upper": {
            "enabled": True,
            "threshold": 25,
            "target": "maximum",
        },
    }
    result = await _submit(hass, result, input_rule)
    assert result["step_id"] == "temperature_attribute"
    assert (
        result["data_schema"].schema["attribute"].config["entity_id"] == "weather.house"
    )
    await _submit(hass, result, {"attribute": "temperature"})
    await hass.async_block_till_done()
    assert targets() == [2700, 2700]
    assert calls == []  # Changing the temperature rule never turns lights on.

    async def weather(temperature):
        hass.states.async_set(
            "weather.house",
            "cloudy",
            {"temperature": temperature, "temperature_unit": "°C"},
        )
        await hass.async_block_till_done()

    await weather(20)
    assert targets() == [2700, 2700]
    await weather(22)
    assert all(target > 2700 for target in targets())
    await weather(25)
    assert targets() == [5400, 5000]

    result = await _open_settings(hass, bedroom, "temperature_rule")
    form = result["data_schema"].schema
    assert next(key for key in form if key == "shared").default() is True
    if hasattr(data_entry_flow, "Optional"):
        inline_attribute = next(key for key in form if key == "attribute")
        assert form[inline_attribute].config["entity_id"] == "weather.house"
        assert inline_attribute.description["suggested_value"] == "temperature"
        lower_fields = form["lower"].schema.schema
        custom_kelvin = next(key for key in lower_fields if key == "kelvin")
        assert custom_kelvin.visible == [
            {"field": "enabled", "value": True},
            {"field": "target", "value": "custom"},
        ]

    await _submit(hass, result, {**input_rule, "shared": False})
    await hass.async_block_till_done()
    assert targets() == [2300, 3100]
    assert kitchen.options[CONF_TEMPERATURE_RULE]["kelvin"] == 2300
    assert bedroom.options[CONF_TEMPERATURE_RULE]["kelvin"] == 3100

    rules = await async_temperature_rules(hass)
    overlap = {
        "entity_id": "weather.house",
        "attribute": "temperature",
        "lower": {"enabled": True, "threshold": 25, "target": "custom", "kelvin": 2700},
        "upper": {
            "enabled": True,
            "threshold": 25,
            "target": "minimum",
            "kelvin": 2700,
        },
    }
    await rules.async_set_shared(overlap, shared=True)
    await hass.async_block_till_done()
    assert targets() == [2700, 2700]
    await rules.async_set_shared(
        {**overlap, "lower": {**overlap["lower"], "enabled": False}},
        shared=True,
    )
    await hass.async_block_till_done()
    assert targets() == [2000, 2200]
    hass.states.async_set("weather.house", "unavailable")
    await hass.async_block_till_done()
    assert all(target > 2700 for target in targets())


def test_single_temperature_rule_migrates_as_an_enabled_lower_limit():
    """The saved weather attribute and Kelvin value carry over on upgrade."""
    assert normalize_temperature_rule(
        {
            "entity_id": "weather.house",
            "attribute": "temperature",
            "comparison": "below",
            "threshold": 20,
            "target": "custom",
            "kelvin": 2700,
        },
    ) == {
        "entity_id": "weather.house",
        "attribute": "temperature",
        "lower": {
            "enabled": True,
            "threshold": 20,
            "target": "custom",
            "kelvin": 2700,
        },
    }
