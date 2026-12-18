"""Tests for GimdowBLEOptionsFlow in config_flow.py."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from custom_components.gimdow_ble.const import (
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

    def_mod = ModuleType("homeassistant.data_entry_flow")
    def_mod.FlowHandler = object
    def_mod.FlowResult = dict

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


class TestOptionsFlow:
    async def test_init_shows_form_with_defaults(self) -> None:
        cf = _load_config_flow_module()
        flow = cf.GimdowBLEOptionsFlow()
        flow.hass = MagicMock()
        flow.config_entry = SimpleNamespace(options={})

        res = await flow.async_step_init()

        assert res["type"] == "form"
        assert res["errors"] == {}
        schema_keys = {k.schema: k for k in res["data_schema"].schema}
        assert schema_keys[CONF_PREVENT_REDUNDANT_COMMANDS].default is True
        assert schema_keys[CONF_ALWAYS_CONSIDER_LOCKED].default is False
        assert schema_keys[CONF_CONNECTION_MODE].default == CONNECTION_MODE_PERSISTENT
        assert (
            schema_keys[CONF_DOOR_OPEN_ACTION].description["suggested_value"]
            == DOOR_OPEN_ACTION_NONE
        )

    async def test_saves_valid_options_and_applies_missing_defaults(self) -> None:
        cf = _load_config_flow_module()
        flow = cf.GimdowBLEOptionsFlow()
        flow.hass = MagicMock()
        flow.config_entry = SimpleNamespace(options={})

        res = await flow.async_step_init(
            {
                CONF_DOOR_SENSOR: "binary_sensor.front_door",
                CONF_CONNECTION_MODE: CONNECTION_MODE_ON_DEMAND,
                CONF_PREVENT_REDUNDANT_COMMANDS: False,
                CONF_ALWAYS_CONSIDER_LOCKED: True,
                CONF_DOOR_OPEN_ACTION: DOOR_OPEN_ACTION_UNLOCK_DELAYED,
            }
        )

        assert res["type"] == "create_entry"
        data = res["data"]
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
                CONF_DOOR_SENSOR: None,
                CONF_DOOR_OPEN_ACTION: DOOR_OPEN_ACTION_UNLOCK_DELAYED,
                CONF_ALWAYS_CONSIDER_LOCKED: True,
            }
        )

        assert res["type"] == "form"
        assert res["errors"] == {CONF_DOOR_OPEN_ACTION: "door_sensor_required"}
        # User's other selections are preserved in the re-rendered schema
        schema_keys = {k.schema: k for k in res["data_schema"].schema}
        assert schema_keys[CONF_ALWAYS_CONSIDER_LOCKED].default is True
