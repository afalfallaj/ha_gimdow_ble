"""Tests for GimdowBLEOptionsFlow in config_flow.py."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from custom_components.gimdow_ble.const import (
    CONF_ADAPTER,
    CONF_ALWAYS_CONSIDER_LOCKED,
    CONF_AUTO_LOCK_DELAY_FALLBACK,
    CONF_CONNECTION_MODE,
    CONF_DOOR_OPEN_ACTION,
    CONF_DOOR_SENSOR,
    CONF_PREVENT_REDUNDANT_COMMANDS,
    CONF_TRANSITION_TIMEOUT,
    CONF_UNKNOWN_STATE_ACTION,
    CONNECTION_MODE_ON_DEMAND,
    CONNECTION_MODE_PERSISTENT,
    DEFAULT_ALWAYS_CONSIDER_LOCKED,
    DEFAULT_AUTO_LOCK_DELAY_FALLBACK,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_DOOR_OPEN_ACTION,
    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    DEFAULT_UNKNOWN_STATE_ACTION,
    DOOR_OPEN_ACTION_NONE,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
)


def _load_config_flow_module():
    """Import config_flow with minimal scoped stubs (voluptuous is not in venv)."""

    class _VolOptional:
        def __init__(self, key, default=None, description=None):
            self.schema = key
            self.default = default
            self.description = description

        def __hash__(self):
            return hash(self.schema)

        def __eq__(self, other):
            return isinstance(other, _VolOptional) and self.schema == other.schema

    class _VolRequired(_VolOptional):
        pass

    class _VolSchema:
        def __init__(self, schema):
            self.schema = schema

    vol_mod = ModuleType("voluptuous")
    vol_mod.Optional = _VolOptional
    vol_mod.Required = _VolRequired
    vol_mod.Schema = _VolSchema
    vol_mod.In = lambda opts: opts
    vol_mod.All = lambda *args: args
    vol_mod.Length = lambda **kw: kw

    class _ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            pass

    class _OptionsFlowWithReload:
        def __init__(self):
            self.hass = MagicMock()
            self.config_entry = SimpleNamespace(options={})

        def async_show_form(self, **kwargs):
            return {"type": "form", **kwargs}

        def async_create_entry(self, **kwargs):
            return {"type": "create_entry", **kwargs}

    ce_mod = ModuleType("homeassistant.config_entries")
    ce_mod.ConfigEntry = MagicMock
    ce_mod.ConfigFlow = _ConfigFlow
    ce_mod.OptionsFlowWithReload = _OptionsFlowWithReload

    sel_mod = ModuleType("homeassistant.helpers.selector")
    sel_mod.BooleanSelector = lambda *a, **kw: ("BooleanSelector", a, kw)
    sel_mod.EntitySelector = lambda cfg=None: ("EntitySelector", cfg)
    sel_mod.EntitySelectorConfig = lambda **kw: kw
    sel_mod.SelectSelector = lambda cfg=None: ("SelectSelector", cfg)
    sel_mod.SelectSelectorConfig = lambda **kw: kw
    sel_mod.SelectSelectorMode = SimpleNamespace(DROPDOWN="dropdown")
    sel_mod.NumberSelector = lambda cfg=None: ("NumberSelector", cfg)
    sel_mod.NumberSelectorConfig = lambda **kw: kw
    sel_mod.NumberSelectorMode = SimpleNamespace(BOX="box")

    class _Section:
        def __init__(self, schema, options=None):
            self.schema = schema
            self.options = options or {}

    def_mod = ModuleType("homeassistant.data_entry_flow")
    def_mod.FlowHandler = object
    def_mod.FlowResult = dict
    def_mod.section = lambda schema, options=None: _Section(schema, options)

    bt_mod = ModuleType("homeassistant.components.bluetooth")
    bt_mod.BluetoothServiceInfoBleak = MagicMock
    bt_mod.async_discovered_service_info = lambda hass: []

    saved_cf = sys.modules.pop("custom_components.gimdow_ble.config_flow", None)
    try:
        with patch.dict(
            sys.modules,
            {
                "voluptuous": vol_mod,
                "homeassistant.config_entries": ce_mod,
                "homeassistant.helpers.selector": sel_mod,
                "homeassistant.data_entry_flow": def_mod,
                "homeassistant.components.bluetooth": bt_mod,
            },
        ):
            mod = importlib.import_module(
                "custom_components.gimdow_ble.config_flow"
            )
            return mod
    finally:
        sys.modules.pop("custom_components.gimdow_ble.config_flow", None)
        if saved_cf is not None:
            sys.modules["custom_components.gimdow_ble.config_flow"] = saved_cf


def _unwrap_sections(data_schema):
    """Return ordered (section_names, per_section_fields, flat_fields) from schema."""
    section_names = []
    per_section = {}
    flat = {}
    for key, val in data_schema.schema.items():
        name = key.schema
        section_names.append(name)
        fields = {}
        for fkey, fval in val.schema.schema.items():
            fields[fkey.schema] = (fkey, fval)
            flat[fkey.schema] = (fkey, fval)
        per_section[name] = fields
    return section_names, per_section, flat


class TestOptionsFlow:
    async def test_init_shows_grouped_sections_in_consistent_order(self) -> None:
        cf = _load_config_flow_module()
        flow = cf.GimdowBLEOptionsFlow()
        flow.hass = MagicMock()
        flow.config_entry = SimpleNamespace(options={})

        res = await flow.async_step_init()

        assert res["type"] == "form"
        assert res["errors"] == {}
        section_names, per_section, flat = _unwrap_sections(res["data_schema"])
        assert section_names == ["connection", "door_behavior", "recovery_timing"]
        assert list(per_section["connection"].keys()) == [
            CONF_CONNECTION_MODE,
            CONF_ADAPTER,
        ]
        assert list(per_section["door_behavior"].keys()) == [
            CONF_DOOR_SENSOR,
            CONF_DOOR_OPEN_ACTION,
            CONF_ALWAYS_CONSIDER_LOCKED,
            CONF_PREVENT_REDUNDANT_COMMANDS,
        ]
        assert list(per_section["recovery_timing"].keys()) == [
            CONF_UNKNOWN_STATE_ACTION,
            CONF_TRANSITION_TIMEOUT,
            CONF_AUTO_LOCK_DELAY_FALLBACK,
        ]

        # All sections expanded by default
        for sec_val in res["data_schema"].schema.values():
            assert sec_val.options == {"collapsed": False}

        # Defaults & selector consistency
        assert flat[CONF_CONNECTION_MODE][0].default == CONNECTION_MODE_PERSISTENT
        assert flat[CONF_DOOR_OPEN_ACTION][0].default == DOOR_OPEN_ACTION_NONE
        assert flat[CONF_PREVENT_REDUNDANT_COMMANDS][0].default is True
        assert flat[CONF_ALWAYS_CONSIDER_LOCKED][0].default is False
        assert flat[CONF_UNKNOWN_STATE_ACTION][0].default == DEFAULT_UNKNOWN_STATE_ACTION
        assert flat[CONF_TRANSITION_TIMEOUT][1][1]["unit_of_measurement"] == "s"
        assert flat[CONF_AUTO_LOCK_DELAY_FALLBACK][1][1]["unit_of_measurement"] == "s"

        # Optional fields keep suggested_value description
        assert "suggested_value" in flat[CONF_ADAPTER][0].description
        assert "suggested_value" in flat[CONF_DOOR_SENSOR][0].description

    async def test_flattens_sectioned_submission_and_applies_missing_defaults(
        self,
    ) -> None:
        cf = _load_config_flow_module()
        flow = cf.GimdowBLEOptionsFlow()
        flow.hass = MagicMock()
        flow.config_entry = SimpleNamespace(options={})

        res = await flow.async_step_init(
            {
                "connection": {
                    CONF_CONNECTION_MODE: CONNECTION_MODE_ON_DEMAND,
                },
                "door_behavior": {
                    CONF_DOOR_SENSOR: "binary_sensor.front_door",
                    CONF_PREVENT_REDUNDANT_COMMANDS: False,
                    CONF_ALWAYS_CONSIDER_LOCKED: True,
                    CONF_DOOR_OPEN_ACTION: DOOR_OPEN_ACTION_UNLOCK_DELAYED,
                },
                "recovery_timing": {},
            }
        )

        assert res["type"] == "create_entry"
        data = res["data"]
        assert "connection" not in data
        assert "door_behavior" not in data
        assert "recovery_timing" not in data
        assert data[CONF_DOOR_SENSOR] == "binary_sensor.front_door"
        assert data[CONF_CONNECTION_MODE] == CONNECTION_MODE_ON_DEMAND
        assert data[CONF_PREVENT_REDUNDANT_COMMANDS] is False
        assert data[CONF_ALWAYS_CONSIDER_LOCKED] is True
        assert data[CONF_DOOR_OPEN_ACTION] == DOOR_OPEN_ACTION_UNLOCK_DELAYED
        assert data[CONF_UNKNOWN_STATE_ACTION] == DEFAULT_UNKNOWN_STATE_ACTION
        assert data[CONF_TRANSITION_TIMEOUT] == 60
        assert (
            data[CONF_AUTO_LOCK_DELAY_FALLBACK] == DEFAULT_AUTO_LOCK_DELAY_FALLBACK
        )

        # Empty submission fills all defaults
        res_empty = await flow.async_step_init({})
        assert res_empty["type"] == "create_entry"
        assert res_empty["data"][CONF_CONNECTION_MODE] == DEFAULT_CONNECTION_MODE
        assert (
            res_empty["data"][CONF_PREVENT_REDUNDANT_COMMANDS]
            is DEFAULT_PREVENT_REDUNDANT_COMMANDS
        )
        assert (
            res_empty["data"][CONF_ALWAYS_CONSIDER_LOCKED]
            is DEFAULT_ALWAYS_CONSIDER_LOCKED
        )
        assert res_empty["data"][CONF_DOOR_OPEN_ACTION] == DEFAULT_DOOR_OPEN_ACTION

    async def test_rejects_door_open_action_without_door_sensor(self) -> None:
        cf = _load_config_flow_module()
        flow = cf.GimdowBLEOptionsFlow()
        flow.hass = MagicMock()
        flow.config_entry = SimpleNamespace(options={})

        res = await flow.async_step_init(
            {
                "door_behavior": {
                    CONF_DOOR_SENSOR: None,
                    CONF_DOOR_OPEN_ACTION: DOOR_OPEN_ACTION_UNLOCK_DELAYED,
                    CONF_ALWAYS_CONSIDER_LOCKED: True,
                }
            }
        )

        assert res["type"] == "form"
        assert res["errors"] == {CONF_DOOR_OPEN_ACTION: "door_sensor_required"}
        # User's other selections are preserved in the re-rendered schema
        _, _, flat = _unwrap_sections(res["data_schema"])
        assert flat[CONF_ALWAYS_CONSIDER_LOCKED][0].default is True
