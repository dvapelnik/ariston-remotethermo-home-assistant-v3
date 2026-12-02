"""Tests for platform entity selection and zone expansion."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from ariston.ariston_api import ConnectionException
from ariston.const import (
    DeviceAttribute,
    DeviceFeatures,
    DeviceProperties,
    MenuItemNames,
    PropertyType,
    SystemType,
    WheType,
    ZoneAttribute,
)
from ariston.galevo_device import AristonGalevoDevice
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ariston import (
    binary_sensor,
    climate,
    number,
    select,
    sensor,
    switch,
    water_heater,
)
from custom_components.ariston.binary_sensor import AristonBinarySensor
from custom_components.ariston.climate import AristonThermostat
from custom_components.ariston.const import (
    ARISTON_BINARY_SENSOR_TYPES,
    BUS_ERRORS_COORDINATOR,
    COORDINATOR,
    DOMAIN,
    ENERGY_COORDINATOR,
    MENU_ITEM_CH_BACKUP_RESISTANCE_1,
    MENU_ITEM_HP_MODE,
    MENU_ITEM_HP_OUTSIDE_AIR_TEMP,
    MENU_ITEM_HP_SYS_BACKUP_RESISTANCE_2,
    MENU_ITEM_HP_SYS_BACKUP_RESISTANCE_3,
    MENU_ITEM_HP_WATER_FLOW_TEMP,
    _get_dhw_current_temperature,
)
from custom_components.ariston.coordinator import DeviceDataUpdateCoordinator
from custom_components.ariston.binary_sensor import SERVICE_CREATE_VACATION
from custom_components.ariston.entity import is_entity_description_available
from custom_components.ariston.number import AristonNumber
from custom_components.ariston.select import AristonSelect
from custom_components.ariston.sensor import AristonSensor
from custom_components.ariston.switch import AristonSwitch
from custom_components.ariston.water_heater import AristonWaterHeater


async def test_platforms_add_supported_entities_and_expand_zones(
    hass, coordinator, ariston_device
):
    ariston_device.zone_numbers = [1, 2]
    ariston_device.whe_type = WheType.Unknown

    def is_available(device_features, system_types, whe_types):
        return (not system_types or ariston_device.system_type in system_types) and (
            not whe_types or ariston_device.whe_type in whe_types
        )

    ariston_device.are_device_features_available = is_available
    ariston_device.async_set_holiday = AsyncMock()
    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: coordinator,
            ENERGY_COORDINATOR: coordinator,
            BUS_ERRORS_COORDINATOR: coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)
    platforms = {
        "binary_sensor": (binary_sensor, AristonBinarySensor),
        "climate": (climate, AristonThermostat),
        "number": (number, AristonNumber),
        "select": (select, AristonSelect),
        "sensor": (sensor, AristonSensor),
        "switch": (switch, AristonSwitch),
        "water_heater": (water_heater, AristonWaterHeater),
    }

    added_by_platform = {}
    for platform_name, (platform, entity_type) in platforms.items():
        added = []

        def add_entities(entities):
            for entity in entities:
                entity.async_write_ha_state = MagicMock()
            added.extend(entities)

        await platform.async_setup_entry(
            hass, entry, add_entities
        )
        assert added
        assert all(isinstance(entity, entity_type) for entity in added)
        added_by_platform[platform_name] = added

    assert len(added_by_platform["climate"]) == 2
    assert {
        entity.unique_id for entity in added_by_platform["climate"]
    } == {"gateway-1_1", "gateway-1_2"}
    assert len(added_by_platform["water_heater"]) == 1
    zone_numbers = [entity for entity in added_by_platform["number"] if entity.zone]
    assert {entity.zone for entity in zone_numbers} == {1, 2}

    registered_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "serial-1")},
        name="Test boiler",
    )
    await hass.services.async_call(
        DOMAIN,
        SERVICE_CREATE_VACATION,
        {ATTR_DEVICE_ID: registered_device.id},
        blocking=True,
    )
    ariston_device.async_set_holiday.assert_awaited_once_with(None)


def _make_real_galevo_device(menu_side_effect):
    api = MagicMock()
    api.async_get_properties = AsyncMock(return_value={"items": []})
    api.async_get_menu_items = AsyncMock(side_effect=menu_side_effect)
    device = AristonGalevoDevice(
        api,
        {
            DeviceAttribute.GW: "gateway-1",
            DeviceAttribute.NAME: "Test heat pump",
            DeviceAttribute.SN: "serial-1",
            DeviceAttribute.SYS: SystemType.GALEVO.value,
        },
    )
    device.features = {
        DeviceFeatures.HP_SYS: True,
        DeviceFeatures.ZONES: [{ZoneAttribute.NUM: 1}],
    }
    return device


@pytest.mark.parametrize(
    ("features", "expected"),
    [
        ({DeviceFeatures.HP_SYS: True}, True),
        ({DeviceFeatures.HYBRID_SYS: True}, True),
        (
            {
                DeviceFeatures.HP_SYS: True,
                DeviceFeatures.HYBRID_SYS: True,
            },
            True,
        ),
        (
            {
                DeviceFeatures.HP_SYS: False,
                DeviceFeatures.HYBRID_SYS: False,
            },
            False,
        ),
        ({}, False),
    ],
)
def test_heating_pump_sensor_requires_a_supported_heat_pump_feature(
    features, expected
):
    device = _make_real_galevo_device([])
    device.features = features
    coordinator = MagicMock(device=device)
    description = next(
        description
        for description in ARISTON_BINARY_SENSOR_TYPES
        if description.key == DeviceProperties.IS_HEATING_PUMP_ON
    )

    assert is_entity_description_available(coordinator, description) is expected


async def test_menu_item_feature_gating_with_real_device_hides_missing_items(hass):
    device = _make_real_galevo_device(
        [
            [
                {
                    "id": MenuItemNames.SIGNAL_STRENGTH.value,
                    PropertyType.VALUE: 80,
                    PropertyType.UNIT: "%",
                },
                {
                    "id": MenuItemNames.CH_RETURN_TEMP.value,
                    PropertyType.VALUE: 3276.0,
                    PropertyType.UNIT: "°C",
                },
            ]
        ]
    )
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    added_sensors = []
    await sensor.async_setup_entry(hass, entry, added_sensors.extend)
    sensor_keys = {entity.entity_description.key for entity in added_sensors}
    assert str(MenuItemNames.SIGNAL_STRENGTH) in sensor_keys
    assert {
        str(MenuItemNames.CH_RETURN_TEMP),
        str(MENU_ITEM_HP_WATER_FLOW_TEMP),
        str(MENU_ITEM_HP_OUTSIDE_AIR_TEMP),
        str(MENU_ITEM_HP_MODE),
    }.isdisjoint(sensor_keys)

    added_binary_sensors = []
    await binary_sensor.async_setup_entry(hass, entry, added_binary_sensors.extend)
    binary_keys = {entity.entity_description.key for entity in added_binary_sensors}
    assert DeviceProperties.IS_HEATING_PUMP_ON in binary_keys
    assert str(MENU_ITEM_CH_BACKUP_RESISTANCE_1) not in binary_keys

    await real_coordinator.async_shutdown()


async def test_delayed_menu_recovery_registers_entities_after_initial_http_550(hass):
    recovered_menu = [
        {
            "id": MenuItemNames.SIGNAL_STRENGTH.value,
            PropertyType.VALUE: 80,
            PropertyType.UNIT: "%",
        },
        {
            "id": MenuItemNames.CH_RETURN_TEMP.value,
            PropertyType.VALUE: 27.5,
            PropertyType.UNIT: "°C",
        },
        {
            "id": MENU_ITEM_CH_BACKUP_RESISTANCE_1,
            PropertyType.VALUE: 0.0,
        },
        {
            "id": MENU_ITEM_HP_MODE,
            PropertyType.VALUE: 3.0,
            PropertyType.OPTIONS: {"3": "Heating"},
        },
        {
            "id": MENU_ITEM_HP_OUTSIDE_AIR_TEMP,
            PropertyType.VALUE: 2.0,
            PropertyType.UNIT: "°C",
        },
        {
            "id": MENU_ITEM_HP_WATER_FLOW_TEMP,
            PropertyType.VALUE: 31.0,
            PropertyType.UNIT: "°C",
        },
    ]
    device = _make_real_galevo_device(
        [ConnectionException(550), recovered_menu, recovered_menu]
    )
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    sensor_calls = []
    await sensor.async_setup_entry(hass, entry, lambda entities: sensor_calls.append(list(entities)))
    initial_sensor_keys = {e.entity_description.key for e in sensor_calls[0]}
    assert {
        str(MenuItemNames.CH_RETURN_TEMP),
        str(MENU_ITEM_HP_WATER_FLOW_TEMP),
        str(MENU_ITEM_HP_OUTSIDE_AIR_TEMP),
        str(MENU_ITEM_HP_MODE),
    }.isdisjoint(initial_sensor_keys)

    binary_calls = []
    await binary_sensor.async_setup_entry(hass, entry, lambda entities: binary_calls.append(list(entities)))
    initial_binary_keys = {e.entity_description.key for e in binary_calls[0]}
    assert str(MENU_ITEM_CH_BACKUP_RESISTANCE_1) not in initial_binary_keys

    # Next poll recovers from HTTP 550 and dynamically adds the newly supported entities
    await real_coordinator.async_refresh()
    assert len(sensor_calls) == 2
    recovered_sensor_keys = {e.entity_description.key for e in sensor_calls[1]}
    assert {
        str(MenuItemNames.CH_RETURN_TEMP),
        str(MENU_ITEM_HP_WATER_FLOW_TEMP),
        str(MENU_ITEM_HP_OUTSIDE_AIR_TEMP),
        str(MENU_ITEM_HP_MODE),
    }.issubset(recovered_sensor_keys)

    assert len(binary_calls) == 2
    recovered_binary_keys = {e.entity_description.key for e in binary_calls[1]}
    assert str(MENU_ITEM_CH_BACKUP_RESISTANCE_1) in recovered_binary_keys

    # Subsequent polls do not re-register already added entities
    await real_coordinator.async_refresh()
    assert len(sensor_calls) == 2
    assert len(binary_calls) == 2

    await real_coordinator.async_shutdown()

@pytest.mark.parametrize(
    ("features", "boost_item", "expected"),
    [
        ({}, {PropertyType.VALUE: 0.0}, True),
        ({DeviceFeatures.HYBRID_SYS: True}, {PropertyType.VALUE: 0.0}, False),
        ({DeviceFeatures.HP_SYS: False}, {PropertyType.VALUE: 0.0}, False),
        ({}, {PropertyType.VALUE: 0.0, "error": True}, False),
        ({}, None, False),
    ],
)
async def test_dhw_boost_switch_is_for_heat_pumps_that_report_it(
    hass, features, boost_item, expected
):
    device = _make_real_galevo_device([[]])
    device.features.update(features)
    items = []
    if boost_item is not None:
        items.append(
            {
                "id": DeviceProperties.IS_DHW_BOOST,
                PropertyType.ZONE: 0,
                **boost_item,
            }
        )
    device.api.async_get_properties = AsyncMock(return_value={"items": items})
    device.api.async_set_property = AsyncMock()
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    added_switches = []
    await switch.async_setup_entry(hass, entry, added_switches.extend)
    switches = {entity.entity_description.key: entity for entity in added_switches}

    assert (DeviceProperties.IS_DHW_BOOST in switches) is expected
    if expected:
        boost = switches[DeviceProperties.IS_DHW_BOOST]
        assert boost.is_on is False
        await boost.entity_description.set_value(boost, True)
        assert device.api.async_set_property.await_args.args[3:6] == (
            DeviceProperties.IS_DHW_BOOST,
            1.0,
            0.0,
        )
        assert boost.is_on is True

    await real_coordinator.async_shutdown()


@pytest.mark.parametrize(
    ("has_em20", "expected_states"),
    [
        (False, {1: False, 2: True, 3: False}),
        (True, {}),
        (None, {}),
    ],
)
async def test_backup_resistance_binary_sensors_for_heat_pumps_without_em20(
    hass, has_em20, expected_states
):
    menu_items = [
        {
            "id": menu_item.value,
            PropertyType.VALUE: value,
            PropertyType.UNIT: "",
            "isEnum": True,
            "error": False,
            PropertyType.OPTIONS: {"0": "OFF", "1": "ON"},
        }
        for menu_item, value in (
            (MenuItemNames.HP_SYS_BACKUP_RESISTANCE_1, 0.0),
            (MenuItemNames.HP_SYS_BACKUP_RESISTANCE_2, 1.0),
            (MenuItemNames.HP_SYS_BACKUP_RESISTANCE_3, 0.0),
        )
    ]
    device = _make_real_galevo_device([menu_items])
    device.features[DeviceFeatures.HYBRID_SYS] = False
    if has_em20 is not None:
        device.features[DeviceFeatures.HAS_EM20] = has_em20
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    added_binary_sensors = []
    await binary_sensor.async_setup_entry(hass, entry, added_binary_sensors.extend)
    binary_sensors = {
        entity.entity_description.key: entity for entity in added_binary_sensors
    }

    keys = {
        1: str(MENU_ITEM_CH_BACKUP_RESISTANCE_1),
        2: str(MENU_ITEM_HP_SYS_BACKUP_RESISTANCE_2),
        3: str(MENU_ITEM_HP_SYS_BACKUP_RESISTANCE_3),
    }
    if has_em20 is False:
        device.api.async_get_menu_items.assert_awaited_once_with(
            "gateway-1",
            include_hybrid_items=True,
            optional_groups=MenuItemNames.hp_sys_groups(),
        )
    for number, key in keys.items():
        if number in expected_states:
            assert binary_sensors[key].is_on is expected_states[number]
        elif number == 1:
            assert key not in binary_sensors
    await real_coordinator.async_shutdown()


def _hp_sys_menu_items():
    """Menu items as reported by a heat pump without an EM20 energy manager."""

    def item(item_id, value, unit="", **extra):
        return {
            "id": item_id,
            PropertyType.VALUE: value,
            PropertyType.UNIT: unit,
            "error": False,
            **extra,
        }

    on_off = {PropertyType.OPTIONS: {"0": "OFF", "1": "ON"}, "isEnum": True}
    return [
        item(MenuItemNames.SIGNAL_STRENGTH.value, 90.0, "%"),
        item(
            60,
            3.0,
            isEnum=True,
            **{PropertyType.OPTIONS: {"0": "OFF", "3": "Heating", "9": "Defrost"}},
        ),
        item(71, 1.0, "°C"),
        item(264, 36.0, "°C"),
        item(265, 34.0, "°C"),
        item(263, 39.0, "°C"),
        item(266, 32.0, "Hz"),
        item(67, 46.0, "°C"),
        item(68, 0.0, **on_off),
        item(69, 1.0, **on_off),
        item(70, 0.0, **on_off),
    ]


async def test_heat_pump_without_em20_gets_menu_item_entities(hass):
    device = _make_real_galevo_device([_hp_sys_menu_items()])
    device.features[DeviceFeatures.HAS_EM20] = False
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    added_sensors = []
    await sensor.async_setup_entry(hass, entry, added_sensors.extend)
    sensors = {entity.entity_description.key: entity for entity in added_sensors}

    expected_values = {
        str(MENU_ITEM_HP_MODE): "Heating",
        str(MENU_ITEM_HP_OUTSIDE_AIR_TEMP): 1.0,
        str(MENU_ITEM_HP_WATER_FLOW_TEMP): 36.0,
        str(MenuItemNames.CH_RETURN_TEMP): 34.0,
        "263": 39.0,
        "266": 32.0,
    }
    assert expected_values.keys() <= sensors.keys()
    for key, value in expected_values.items():
        assert sensors[key].native_value == value, key

    assert sensors["263"].native_unit_of_measurement == "°C"
    assert sensors["266"].native_unit_of_measurement == "Hz"
    names = [entity.entity_description.name for entity in added_sensors]
    assert len(names) == len(set(names))

    added_binary_sensors = []
    await binary_sensor.async_setup_entry(hass, entry, added_binary_sensors.extend)
    binary_sensors = {
        entity.entity_description.key: entity for entity in added_binary_sensors
    }
    assert binary_sensors[str(MENU_ITEM_CH_BACKUP_RESISTANCE_1)].is_on is False
    assert binary_sensors["69"].is_on is True
    assert binary_sensors["70"].is_on is False

    dhw_entity = MagicMock(device=device)
    assert _get_dhw_current_temperature(dhw_entity) == 46.0
    device.menu_items = [
        item for item in device.menu_items if item["id"] != 67
    ]
    assert _get_dhw_current_temperature(dhw_entity) is None

    await real_coordinator.async_shutdown()


async def test_heat_pump_with_em20_has_no_em20_free_menu_item_entities(hass):
    device = _make_real_galevo_device(
        [
            [
                {
                    "id": MenuItemNames.SIGNAL_STRENGTH.value,
                    PropertyType.VALUE: 80,
                    PropertyType.UNIT: "%",
                }
            ],
            [],
            [],
            [],
            [],
        ]
    )
    device.features[DeviceFeatures.HAS_EM20] = True
    real_coordinator = DeviceDataUpdateCoordinator(
        hass, device, 300, COORDINATOR, device.async_update_state
    )
    await real_coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "entry-1": {
            COORDINATOR: real_coordinator,
            ENERGY_COORDINATOR: real_coordinator,
            BUS_ERRORS_COORDINATOR: real_coordinator,
        }
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="entry-1", data={})
    entry.add_to_hass(hass)

    added_sensors = []
    await sensor.async_setup_entry(hass, entry, added_sensors.extend)
    sensor_keys = {entity.entity_description.key for entity in added_sensors}
    assert {"263", "266"}.isdisjoint(sensor_keys)

    added_binary_sensors = []
    await binary_sensor.async_setup_entry(hass, entry, added_binary_sensors.extend)
    binary_keys = {entity.entity_description.key for entity in added_binary_sensors}
    assert {"69", "70"}.isdisjoint(binary_keys)

    await real_coordinator.async_shutdown()
