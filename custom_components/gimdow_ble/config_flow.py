"""Config flow for Gimdow BLE integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from .tuya_api import AuthType, TUYA_REGIONS

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    OptionsFlowWithReload,
)
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_DEVICE_ID,
    CONF_COUNTRY_CODE,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowHandler, FlowResult, section

from .gimdow_ble import SERVICE_UUID

from .const import (
    CONF_ACCESS_ID,
    CONF_ACCESS_SECRET,
    CONF_APP_TYPE,
    CONF_AUTH_TYPE,
    CONF_AUTO_LOCK_DELAY_FALLBACK,
    CONF_CATEGORY,
    CONF_DEVICE_NAME,
    CONF_ENDPOINT,
    CONF_FUNCTIONS,
    CONF_LOCAL_KEY,
    CONF_PRODUCT_ID,
    CONF_PRODUCT_MODEL,
    CONF_PRODUCT_NAME,
    CONF_STATUS_RANGE,
    CONF_UUID,
    CONF_DOOR_SENSOR,
    CONF_ADAPTER,
    CONF_UNKNOWN_STATE_ACTION,
    CONF_TRANSITION_TIMEOUT,
    CONF_CONNECTION_MODE,
    CONF_PREVENT_REDUNDANT_COMMANDS,
    CONF_ALWAYS_CONSIDER_LOCKED,
    CONF_DOOR_OPEN_ACTION,
    CONNECTION_MODE_ON_DEMAND,
    CONNECTION_MODE_PERSISTENT,
    DEFAULT_AUTO_LOCK_DELAY_FALLBACK,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_UNKNOWN_STATE_ACTION,
    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    DEFAULT_ALWAYS_CONSIDER_LOCKED,
    DEFAULT_DOOR_OPEN_ACTION,
    DOOR_OPEN_ACTION_NONE,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
    DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
    UNKNOWN_STATE_ACTION_CONFIRM_LAST,
    UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
    UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
    OPTIONS_ONLY_KEYS,
    GIMDOW_CATEGORY,
    GIMDOW_PRODUCT_ID,
    GIMDOW_PRODUCT_MODEL,
    GIMDOW_PRODUCT_NAME,
    DOMAIN,
    SMARTLIFE_APP,
    TUYA_RESPONSE_CODE,
    TUYA_RESPONSE_MSG,
    TUYA_RESPONSE_SUCCESS,
    TUYA_SMART_APP,
)
from .devices import get_device_readable_name
from .cloud import HASSGimdowBLEDeviceManager

_LOGGER = logging.getLogger(__name__)


async def _try_login(
    manager: HASSGimdowBLEDeviceManager,
    user_input: dict[str, Any],
    errors: dict[str, str],
    placeholders: dict[str, Any],
) -> dict[str, Any] | None:
    response: dict[Any, Any] | None = None
    data: dict[str, Any]

    region = next(
        (r for r in TUYA_REGIONS if r.name == user_input.get("region")),
        None,
    )
    if region is None:
        errors["base"] = "invalid_auth"
        return None

    data = {
        CONF_ENDPOINT: region.endpoint,
        CONF_AUTH_TYPE: AuthType.CUSTOM,
        CONF_ACCESS_ID: user_input[CONF_ACCESS_ID].strip(),
        CONF_ACCESS_SECRET: user_input[CONF_ACCESS_SECRET].strip(),
        CONF_USERNAME: user_input[CONF_USERNAME].strip(),
        CONF_PASSWORD: user_input[CONF_PASSWORD].strip(),
        CONF_COUNTRY_CODE: region.country_code,
    }

    for app_type in (TUYA_SMART_APP, SMARTLIFE_APP, ""):
        data[CONF_APP_TYPE] = app_type
        if app_type == "":
            data[CONF_AUTH_TYPE] = AuthType.CUSTOM
        else:
            data[CONF_AUTH_TYPE] = AuthType.SMART_HOME

        response = await manager.login_with_credentials(data, True)

        if response.get(TUYA_RESPONSE_SUCCESS, False):
            return data

    errors["base"] = "login_error"
    if response:
        placeholders.update(
            {
                TUYA_RESPONSE_CODE: response.get(TUYA_RESPONSE_CODE),
                TUYA_RESPONSE_MSG: response.get(TUYA_RESPONSE_MSG),
            }
        )

    return None


def _show_login_form(
    flow: FlowHandler,
    user_input: dict[str, Any],
    errors: dict[str, str],
    placeholders: dict[str, Any],
    step_id: str = "login",
) -> FlowResult:
    """Shows the Tuya IOT platform login form."""
    schema = {
        vol.Required(
            "region",
            default=user_input.get("region", "Europe"),
        ): vol.In(
            [region.name for region in TUYA_REGIONS]
        ),
        vol.Required(CONF_ACCESS_ID, default=user_input.get(CONF_ACCESS_ID, "")): str,
        vol.Required(
            CONF_ACCESS_SECRET,
            default=user_input.get(CONF_ACCESS_SECRET, ""),
        ): str,
        vol.Required(CONF_USERNAME, default=user_input.get(CONF_USERNAME, "")): str,
        vol.Required(CONF_PASSWORD, default=user_input.get(CONF_PASSWORD, "")): str,
    }

    placeholders.setdefault(
        "tuya_docs_url", "https://www.home-assistant.io/integrations/tuya/"
    )
    return flow.async_show_form(
        step_id=step_id,
        data_schema=vol.Schema(schema),
        errors=errors,
        description_placeholders=placeholders,
    )


SECTION_CONNECTION = "connection"
SECTION_DOOR_BEHAVIOR = "door_behavior"
SECTION_RECOVERY_TIMING = "recovery_timing"
_OPTION_SECTIONS = (
    SECTION_CONNECTION,
    SECTION_DOOR_BEHAVIOR,
    SECTION_RECOVERY_TIMING,
)


def _flatten_section_input(user_input: dict[str, Any]) -> dict[str, Any]:
    """Flatten section dicts from Options flow submission into a flat dict."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in _OPTION_SECTIONS and isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def _get_options_schema(hass, defaults: dict | None = None) -> vol.Schema:
    """Return the options schema grouped into consistent, expanded sections."""
    defaults = defaults or {}

    adapters = sorted(
        {
            service_info.source
            for service_info in async_discovered_service_info(hass)
        }
    )

    connection_schema = vol.Schema(
        {
            vol.Required(
                CONF_CONNECTION_MODE,
                default=defaults.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[CONNECTION_MODE_PERSISTENT, CONNECTION_MODE_ON_DEMAND],
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=False,
                    translation_key=CONF_CONNECTION_MODE,
                )
            ),
            vol.Optional(
                CONF_ADAPTER,
                description={"suggested_value": defaults.get(CONF_ADAPTER)},
            ): SelectSelector(
                SelectSelectorConfig(
                    options=adapters,
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=False,
                )
            ),
        }
    )

    door_behavior_schema = vol.Schema(
        {
            vol.Optional(
                CONF_DOOR_SENSOR,
                description={"suggested_value": defaults.get(CONF_DOOR_SENSOR)},
            ): EntitySelector(EntitySelectorConfig(domain="binary_sensor")),
            vol.Required(
                CONF_DOOR_OPEN_ACTION,
                default=defaults.get(CONF_DOOR_OPEN_ACTION, DEFAULT_DOOR_OPEN_ACTION),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        DOOR_OPEN_ACTION_NONE,
                        DOOR_OPEN_ACTION_UNLOCK_DELAYED,
                        DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=False,
                    translation_key=CONF_DOOR_OPEN_ACTION,
                )
            ),
            vol.Required(
                CONF_ALWAYS_CONSIDER_LOCKED,
                default=defaults.get(
                    CONF_ALWAYS_CONSIDER_LOCKED,
                    DEFAULT_ALWAYS_CONSIDER_LOCKED,
                ),
            ): BooleanSelector(),
            vol.Required(
                CONF_PREVENT_REDUNDANT_COMMANDS,
                default=defaults.get(
                    CONF_PREVENT_REDUNDANT_COMMANDS,
                    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
                ),
            ): BooleanSelector(),
        }
    )

    recovery_timing_schema = vol.Schema(
        {
            vol.Required(
                CONF_UNKNOWN_STATE_ACTION,
                default=defaults.get(
                    CONF_UNKNOWN_STATE_ACTION, DEFAULT_UNKNOWN_STATE_ACTION
                ),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
                        UNKNOWN_STATE_ACTION_CONFIRM_LAST,
                        UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=False,
                    translation_key=CONF_UNKNOWN_STATE_ACTION,
                )
            ),
            vol.Required(
                CONF_TRANSITION_TIMEOUT,
                default=defaults.get(CONF_TRANSITION_TIMEOUT, 60),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=300,
                    step=1,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_AUTO_LOCK_DELAY_FALLBACK,
                default=defaults.get(
                    CONF_AUTO_LOCK_DELAY_FALLBACK, DEFAULT_AUTO_LOCK_DELAY_FALLBACK
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=5,
                    max=300,
                    step=1,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
        }
    )

    return vol.Schema(
        {
            vol.Required(SECTION_CONNECTION): section(
                connection_schema, {"collapsed": False}
            ),
            vol.Required(SECTION_DOOR_BEHAVIOR): section(
                door_behavior_schema, {"collapsed": False}
            ),
            vol.Required(SECTION_RECOVERY_TIMING): section(
                recovery_timing_schema, {"collapsed": False}
            ),
        }
    )


class GimdowBLEOptionsFlow(OptionsFlowWithReload):
    """Handle a Gimdow BLE options flow."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            flat_input = _flatten_section_input(user_input)
            if CONF_DOOR_SENSOR not in flat_input:
                flat_input[CONF_DOOR_SENSOR] = None
            if CONF_ADAPTER not in flat_input:
                flat_input[CONF_ADAPTER] = None
            if CONF_UNKNOWN_STATE_ACTION not in flat_input:
                flat_input[CONF_UNKNOWN_STATE_ACTION] = DEFAULT_UNKNOWN_STATE_ACTION
            if CONF_TRANSITION_TIMEOUT not in flat_input:
                flat_input[CONF_TRANSITION_TIMEOUT] = 60
            if CONF_AUTO_LOCK_DELAY_FALLBACK not in flat_input:
                flat_input[CONF_AUTO_LOCK_DELAY_FALLBACK] = (
                    DEFAULT_AUTO_LOCK_DELAY_FALLBACK
                )
            if CONF_CONNECTION_MODE not in flat_input:
                flat_input[CONF_CONNECTION_MODE] = DEFAULT_CONNECTION_MODE
            if CONF_PREVENT_REDUNDANT_COMMANDS not in flat_input:
                flat_input[CONF_PREVENT_REDUNDANT_COMMANDS] = (
                    DEFAULT_PREVENT_REDUNDANT_COMMANDS
                )
            if CONF_ALWAYS_CONSIDER_LOCKED not in flat_input:
                flat_input[CONF_ALWAYS_CONSIDER_LOCKED] = (
                    DEFAULT_ALWAYS_CONSIDER_LOCKED
                )
            if CONF_DOOR_OPEN_ACTION not in flat_input:
                flat_input[CONF_DOOR_OPEN_ACTION] = DEFAULT_DOOR_OPEN_ACTION

            if flat_input[CONF_DOOR_OPEN_ACTION] != DOOR_OPEN_ACTION_NONE and not (
                flat_input.get(CONF_DOOR_SENSOR)
            ):
                errors[CONF_DOOR_OPEN_ACTION] = "door_sensor_required"
                return self.async_show_form(
                    step_id="init",
                    data_schema=_get_options_schema(self.hass, flat_input),
                    errors=errors,
                )

            options = {**self.config_entry.options, **flat_input}
            return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="init",
            data_schema=_get_options_schema(self.hass, self.config_entry.options),
            errors=errors,
        )


class GimdowBLEConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Gimdow BLE."""

    VERSION = 4

    def __init__(self) -> None:
        """Initialize the config flow."""
        super().__init__()
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}
        self._data: dict[str, Any] = {}
        self._manager: HASSGimdowBLEDeviceManager | None = None
        self._get_device_info_error = False

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """Handle the bluetooth discovery step."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovery_info = discovery_info
        if self._manager is None:
            self._manager = HASSGimdowBLEDeviceManager(self.hass, self._data)
        await self._manager.build_cache()
        self.context["title_placeholders"] = {
            "name": await get_device_readable_name(
                discovery_info,
                self._manager,
            )
        }
        return self.async_show_menu(step_id="user", menu_options=["login", "manual"])

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the user step."""
        if self._manager is None:
            self._manager = HASSGimdowBLEDeviceManager(self.hass, self._data)
        await self._manager.build_cache()
        return self.async_show_menu(step_id="user", menu_options=["login", "manual"])

    async def async_step_login(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the Tuya IOT platform login step."""
        data: dict[str, Any] | None = None
        errors: dict[str, str] = {}
        placeholders: dict[str, Any] = {}

        if user_input is not None:
            data = await _try_login(
                self._manager,
                user_input,
                errors,
                placeholders,
            )
            if data:
                self._data.update(data)
                return await self.async_step_device()

        if user_input is None:
            user_input = {}
            if self._discovery_info:
                await self._manager.get_device_credentials(
                    self._discovery_info.address,
                    False,
                    True,
                )
            if self._data is None or len(self._data) == 0:
                self._manager.get_login_from_cache(
                    self._discovery_info.address if self._discovery_info else None
                )
            if self._data is not None and len(self._data) > 0:
                user_input.update(self._data)

        return _show_login_form(self, user_input, errors, placeholders)

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the user step to pick discovered device."""
        errors: dict[str, str] = {}

        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            discovery_info = self._discovered_devices[address]
            local_name = await get_device_readable_name(discovery_info, self._manager)
            await self.async_set_unique_id(
                discovery_info.address, raise_on_progress=False
            )
            self._abort_if_unique_id_configured()
            credentials = await self._manager.get_device_credentials(
                discovery_info.address, self._get_device_info_error, True
            )
            self._data[CONF_ADDRESS] = discovery_info.address
            if credentials is None:
                self._get_device_info_error = True
                errors["base"] = "device_not_registered"
            else:
                opts = {k: v for k, v in self._data.items() if k in OPTIONS_ONLY_KEYS}
                creds = {
                    k: v for k, v in self._data.items() if k not in OPTIONS_ONLY_KEYS
                }
                return self.async_create_entry(
                    title=local_name,
                    data={CONF_ADDRESS: discovery_info.address, **creds},
                    options=opts,
                )

        if discovery := self._discovery_info:
            self._discovered_devices[discovery.address] = discovery
        else:
            current_addresses = self._async_current_ids()
            for discovery in async_discovered_service_info(self.hass):
                if (
                    discovery.address in current_addresses
                    or discovery.address in self._discovered_devices
                    or discovery.service_data is None
                    or SERVICE_UUID not in discovery.service_data.keys()
                ):
                    continue
                self._discovered_devices[discovery.address] = discovery

        if not self._discovered_devices:
            return self.async_abort(reason="no_unconfigured_devices")

        def_address: str = (
            user_input.get(CONF_ADDRESS) if user_input else None
        ) or list(self._discovered_devices)[0]

        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ADDRESS,
                        default=def_address,
                    ): vol.In(
                        {
                            service_info.address: await get_device_readable_name(
                                service_info,
                                self._manager,
                            )
                            for service_info in self._discovered_devices.values()
                        }
                    ),
                },
            ),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the manual entry step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()

            # Create credentials dict
            creds = {
                CONF_UUID: user_input[CONF_UUID],
                CONF_LOCAL_KEY: user_input[CONF_LOCAL_KEY],
                CONF_DEVICE_ID: user_input[CONF_DEVICE_ID],
                CONF_DEVICE_NAME: user_input.get(CONF_DEVICE_NAME, GIMDOW_PRODUCT_NAME),
                CONF_CATEGORY: GIMDOW_CATEGORY,
                CONF_PRODUCT_ID: GIMDOW_PRODUCT_ID,
                CONF_PRODUCT_MODEL: GIMDOW_PRODUCT_MODEL,
                CONF_PRODUCT_NAME: GIMDOW_PRODUCT_NAME,
                CONF_FUNCTIONS: [],
                CONF_STATUS_RANGE: [],
            }

            return self.async_create_entry(
                title=user_input.get(CONF_DEVICE_NAME, GIMDOW_PRODUCT_NAME),
                data={CONF_ADDRESS: address, **creds},
                options={},
            )

        # Populate address list
        current_addresses = self._async_current_ids()
        for discovery in async_discovered_service_info(self.hass):
            if (
                discovery.address in current_addresses
                or discovery.address in self._discovered_devices
                or discovery.service_data is None
                or SERVICE_UUID not in discovery.service_data.keys()
            ):
                continue
            self._discovered_devices[discovery.address] = discovery

        addresses = list(self._discovered_devices.keys())

        schema = {
            vol.Required(CONF_ADDRESS): SelectSelector(
                SelectSelectorConfig(
                    options=addresses,
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            ),
            vol.Required(CONF_UUID): vol.All(str, vol.Length(min=1)),
            vol.Required(CONF_LOCAL_KEY): vol.All(str, vol.Length(min=1)),
            vol.Required(CONF_DEVICE_ID): vol.All(str, vol.Length(min=1)),
            vol.Optional(CONF_DEVICE_NAME): str,
        }

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Handle re-authentication with Tuya."""
        self._data.update(entry_data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm re-authentication with Tuya."""
        errors: dict[str, str] = {}
        placeholders: dict[str, Any] = {}

        if user_input is not None:
            if self._manager is None:
                self._manager = HASSGimdowBLEDeviceManager(self.hass, self._data)
            await self._manager.build_cache()
            # Try to login with new credentials
            data = await _try_login(
                self._manager,
                user_input,
                errors,
                placeholders,
            )

            if data:
                # Update the existing entry
                entry = self._get_reauth_entry()
                creds = {k: v for k, v in data.items() if k not in OPTIONS_ONLY_KEYS}
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, **creds},
                )
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(entry.entry_id)
                )
                return self.async_abort(reason="reauth_successful")

        # Pre-fill with existing data if available
        if user_input is None:
            user_input = {
                k: v
                for k, v in self._data.items()
                if k
                in [
                    CONF_ACCESS_ID,
                    CONF_ACCESS_SECRET,
                    CONF_USERNAME,
                    CONF_PASSWORD,
                    "region",
                ]
            }

        return _show_login_form(
            self, user_input, errors, placeholders, step_id="reauth_confirm"
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> GimdowBLEOptionsFlow:
        """Get the options flow for this handler."""
        return GimdowBLEOptionsFlow()
