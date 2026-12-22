"""Tests for __init__.py — adapter pinning in resolution, setup, and BLE callbacks."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.gimdow_ble import (
    _async_resolve_ble_device,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.gimdow_ble.const import (
    CONF_ADAPTER,
    CONF_ALWAYS_CONSIDER_LOCKED,
    CONF_CONNECTION_MODE,
    CONF_DOOR_OPEN_ACTION,
    CONF_PREVENT_REDUNDANT_COMMANDS,
    CONNECTION_MODE_ON_DEMAND,
    DOOR_OPEN_ACTION_NONE,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
)
from homeassistant.components import bluetooth
from homeassistant.const import CONF_ADDRESS
from homeassistant.exceptions import ConfigEntryNotReady


def _make_scanner_device(
    source: str,
    *,
    name: str = "Lock",
    address: str = "AA:BB:CC:DD:EE:FF",
) -> MagicMock:
    scanner_dev = MagicMock()
    scanner_dev.scanner = MagicMock()
    scanner_dev.scanner.source = source
    scanner_dev.ble_device = MagicMock(
        name=f"{name}@{source}",
        address=address,
        details={"source": source},
    )
    scanner_dev.advertisement = MagicMock(rssi=-75)
    return scanner_dev


def _make_entry(
    *,
    address: str = "aa:bb:cc:dd:ee:ff",
    adapter: str | None = None,
) -> MagicMock:
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.title = "Test Lock"
    entry.data = {CONF_ADDRESS: address}
    entry.options = {CONF_ADAPTER: adapter} if adapter is not None else {}
    return entry


# ---------------------------------------------------------------------------
# TestResolveBleDevice
# ---------------------------------------------------------------------------


class TestResolveBleDevice:
    def test_pinned_adapter_returns_only_matching_scanner_device(self) -> None:
        hass = MagicMock()
        other = _make_scanner_device("22:33:44:55:66:77")
        pinned = _make_scanner_device("11:22:33:44:55:66")

        with (
            patch.object(
                bluetooth,
                "async_scanner_devices_by_address",
                return_value=[other, pinned],
            ) as by_addr_mock,
            patch.object(bluetooth, "async_ble_device_from_address") as global_mock,
        ):
            result = _async_resolve_ble_device(
                hass, "aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66"
            )

        assert result is pinned.ble_device
        by_addr_mock.assert_called_once_with(
            hass, "AA:BB:CC:DD:EE:FF", connectable=True
        )
        global_mock.assert_not_called()

    def test_pinned_adapter_returns_none_when_only_other_scanners_see_device(
        self,
    ) -> None:
        hass = MagicMock()
        other = _make_scanner_device("22:33:44:55:66:77")

        with (
            patch.object(
                bluetooth,
                "async_scanner_devices_by_address",
                return_value=[other],
            ),
            patch.object(bluetooth, "async_ble_device_from_address") as global_mock,
        ):
            result = _async_resolve_ble_device(
                hass, "aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66"
            )

        assert result is None
        global_mock.assert_not_called()

    def test_unpinned_delegates_to_async_ble_device_from_address(self) -> None:
        hass = MagicMock()
        expected = MagicMock(name="best_ble_device")

        with (
            patch.object(
                bluetooth,
                "async_ble_device_from_address",
                return_value=expected,
            ) as global_mock,
            patch.object(bluetooth, "async_scanner_devices_by_address") as by_addr_mock,
        ):
            result = _async_resolve_ble_device(hass, "aa:bb:cc:dd:ee:ff", None)

        assert result is expected
        global_mock.assert_called_once_with(hass, "AA:BB:CC:DD:EE:FF", True)
        by_addr_mock.assert_not_called()


# ---------------------------------------------------------------------------
# TestAsyncSetupEntryAdapterPinning
# ---------------------------------------------------------------------------


class TestAsyncSetupEntryAdapterPinning:
    async def test_raises_not_ready_when_pinned_adapter_lacks_device(self) -> None:
        hass = MagicMock()
        entry = _make_entry(adapter="11:22:33:44:55:66")
        other = _make_scanner_device("22:33:44:55:66:77")

        with (
            patch.object(
                bluetooth,
                "async_scanner_devices_by_address",
                return_value=[other],
            ),
            patch(
                "custom_components.gimdow_ble.get_device", new=AsyncMock()
            ) as get_dev_mock,
        ):
            with pytest.raises(ConfigEntryNotReady, match="11:22:33:44:55:66"):
                await async_setup_entry(hass, entry)

        get_dev_mock.assert_not_called()

    async def test_setup_uses_pinned_device_connectable_matcher_and_callback(
        self,
    ) -> None:
        hass = MagicMock()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.bus = MagicMock()

        pinned_addr = "11:22:33:44:55:66"
        other_addr = "22:33:44:55:66:77"
        entry = _make_entry(adapter=pinned_addr)

        initial_pinned = _make_scanner_device(pinned_addr)
        other_scanner = _make_scanner_device(other_addr)
        refreshed_pinned = _make_scanner_device(pinned_addr)

        mock_device = MagicMock()
        mock_device.address = "AA:BB:CC:DD:EE:FF"
        mock_device.initialize = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.async_config_entry_first_refresh = AsyncMock()

        registered_callbacks: list = []

        def _capture_register(_hass, cb, matcher, _mode):
            registered_callbacks.append((cb, matcher))
            return MagicMock()

        with (
            patch.object(
                bluetooth,
                "async_scanner_devices_by_address",
                side_effect=[
                    [other_scanner, initial_pinned],  # setup lookup
                    [other_scanner, refreshed_pinned],  # _async_update_ble fallback
                    [other_scanner],  # _async_update_ble when pinned absent
                    [other_scanner, refreshed_pinned],  # device ble_device_callback
                ],
            ),
            patch.object(
                bluetooth, "async_register_callback", side_effect=_capture_register
            ),
            patch(
                "custom_components.gimdow_ble.HASSGimdowBLEDeviceManager"
            ),
            patch(
                "custom_components.gimdow_ble.GimdowBLEDevice",
                return_value=mock_device,
            ) as dev_cls,
            patch(
                "custom_components.gimdow_ble.get_device_product_info",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.gimdow_ble.GimdowBLECoordinator",
                return_value=mock_coordinator,
            ),
        ):
            result = await async_setup_entry(hass, entry)

            assert result is True
            assert dev_cls.call_args.args[1] is initial_pinned.ble_device
            ble_cb = dev_cls.call_args.kwargs["ble_device_callback"]

            assert len(registered_callbacks) == 1
            update_cb, matcher = registered_callbacks[0]
            assert matcher == {"address": "AA:BB:CC:DD:EE:FF", "connectable": True}

            # 1. Event from pinned adapter updates directly with service_info
            pinned_info = MagicMock(
                source=pinned_addr,
                device=MagicMock(name="direct_pinned"),
                advertisement=MagicMock(name="direct_adv"),
            )
            update_cb(pinned_info, bluetooth.BluetoothChange.ADVERTISEMENT)
            mock_device.set_ble_device_and_advertisement_data.assert_called_with(
                pinned_info.device, pinned_info.advertisement
            )

            mock_device.set_ble_device_and_advertisement_data.reset_mock()

            # 2. Event from non-pinned scanner refreshes from pinned scanner instead
            other_info = MagicMock(
                source=other_addr,
                device=other_scanner.ble_device,
                advertisement=other_scanner.advertisement,
            )
            update_cb(other_info, bluetooth.BluetoothChange.ADVERTISEMENT)
            mock_device.set_ble_device_and_advertisement_data.assert_called_once_with(
                refreshed_pinned.ble_device, refreshed_pinned.advertisement
            )

            mock_device.set_ble_device_and_advertisement_data.reset_mock()

            # 3. Event from non-pinned scanner when pinned adapter absent does nothing
            update_cb(other_info, bluetooth.BluetoothChange.ADVERTISEMENT)
            mock_device.set_ble_device_and_advertisement_data.assert_not_called()

            # 4. ble_device_callback passed to GimdowBLEDevice resolves pinned adapter
            assert ble_cb() is refreshed_pinned.ble_device

            # 5. Default options populated on runtime_data
            assert entry.runtime_data.prevent_redundant_commands is True
            assert entry.runtime_data.always_consider_locked is False
            assert entry.runtime_data.door_open_action == DOOR_OPEN_ACTION_NONE

    async def test_setup_loads_new_options_from_entry_options(self) -> None:
        hass = MagicMock()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.bus = MagicMock()

        entry = _make_entry()
        entry.options = {
            CONF_PREVENT_REDUNDANT_COMMANDS: False,
            CONF_ALWAYS_CONSIDER_LOCKED: True,
            CONF_DOOR_OPEN_ACTION: DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        }

        scanner_dev = _make_scanner_device("11:22:33:44:55:66")
        mock_device = MagicMock()
        mock_device.address = "AA:BB:CC:DD:EE:FF"
        mock_device.initialize = AsyncMock()
        mock_coordinator = MagicMock()
        mock_coordinator.async_config_entry_first_refresh = AsyncMock()

        with (
            patch.object(
                bluetooth,
                "async_ble_device_from_address",
                return_value=scanner_dev.ble_device,
            ),
            patch.object(bluetooth, "async_register_callback", return_value=MagicMock()),
            patch("custom_components.gimdow_ble.HASSGimdowBLEDeviceManager"),
            patch("custom_components.gimdow_ble.GimdowBLEDevice", return_value=mock_device),
            patch(
                "custom_components.gimdow_ble.get_device_product_info",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.gimdow_ble.GimdowBLECoordinator",
                return_value=mock_coordinator,
            ),
        ):
            result = await async_setup_entry(hass, entry)

        assert result is True
        assert entry.runtime_data.prevent_redundant_commands is False
        assert entry.runtime_data.always_consider_locked is True
        assert entry.runtime_data.door_open_action == DOOR_OPEN_ACTION_UNLOCK_DELAYED

    async def test_setup_on_demand_wires_device_coordinator_and_pinned_advert_only(
        self,
    ) -> None:
        hass = MagicMock()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.bus = MagicMock()

        pinned_addr = "11:22:33:44:55:66"
        other_addr = "22:33:44:55:66:77"
        entry = _make_entry(adapter=pinned_addr)
        entry.options[CONF_CONNECTION_MODE] = CONNECTION_MODE_ON_DEMAND

        pinned_dev = _make_scanner_device(pinned_addr)
        other_dev = _make_scanner_device(other_addr)
        mock_device = MagicMock()
        mock_device.address = "AA:BB:CC:DD:EE:FF"
        mock_device.initialize = AsyncMock()
        mock_coordinator = MagicMock()
        mock_coordinator.async_config_entry_first_refresh = AsyncMock()

        registered_callbacks: list = []

        def _capture_register(_hass, cb, matcher, _mode):
            registered_callbacks.append((cb, matcher))
            return MagicMock()

        with (
            patch.object(
                bluetooth,
                "async_scanner_devices_by_address",
                side_effect=[
                    [other_dev, pinned_dev],  # setup lookup
                    [other_dev],  # non-pinned advert while pinned absent
                    [other_dev, pinned_dev],  # non-pinned advert while pinned present
                ],
            ),
            patch.object(
                bluetooth, "async_register_callback", side_effect=_capture_register
            ),
            patch("custom_components.gimdow_ble.HASSGimdowBLEDeviceManager"),
            patch(
                "custom_components.gimdow_ble.GimdowBLEDevice",
                return_value=mock_device,
            ),
            patch(
                "custom_components.gimdow_ble.get_device_product_info",
                return_value=MagicMock(),
            ),
            patch(
                "custom_components.gimdow_ble.GimdowBLECoordinator",
                return_value=mock_coordinator,
            ) as coord_cls,
        ):
            result = await async_setup_entry(hass, entry)

            assert result is True
            mock_device.set_on_demand.assert_called_once_with(True)
            assert coord_cls.call_args.kwargs["on_demand"] is True
            assert coord_cls.call_args.kwargs["config_entry"] is entry

            update_cb, _ = registered_callbacks[0]
            other_info = MagicMock(
                source=other_addr,
                device=other_dev.ble_device,
                advertisement=other_dev.advertisement,
            )
            # Non-pinned scanner advert with pinned adapter absent must NOT update or notify coordinator
            update_cb(other_info, bluetooth.BluetoothChange.ADVERTISEMENT)
            mock_device.set_ble_device_and_advertisement_data.assert_not_called()
            mock_coordinator.async_handle_advertisement.assert_not_called()

            # Non-pinned scanner advert with pinned adapter present refreshes from pinned adapter and notifies coordinator
            update_cb(other_info, bluetooth.BluetoothChange.ADVERTISEMENT)
            mock_device.set_ble_device_and_advertisement_data.assert_called_once_with(
                pinned_dev.ble_device, pinned_dev.advertisement
            )
            mock_coordinator.async_handle_advertisement.assert_called_once()

            mock_device.set_ble_device_and_advertisement_data.reset_mock()
            mock_coordinator.async_handle_advertisement.reset_mock()

            # Direct pinned scanner advert updates and calls async_handle_advertisement
            update_cb(
                MagicMock(
                    source=pinned_addr,
                    device=pinned_dev.ble_device,
                    advertisement=pinned_dev.advertisement,
                ),
                bluetooth.BluetoothChange.ADVERTISEMENT,
            )
            mock_device.set_ble_device_and_advertisement_data.assert_called_once_with(
                pinned_dev.ble_device, pinned_dev.advertisement
            )
            mock_coordinator.async_handle_advertisement.assert_called_once()

    async def test_unload_calls_coordinator_async_shutdown(self) -> None:
        hass = MagicMock()
        hass.config_entries = MagicMock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        entry = _make_entry()
        entry.runtime_data = MagicMock()
        entry.runtime_data.coordinator.async_shutdown = AsyncMock()
        entry.runtime_data.device.stop = AsyncMock()

        assert await async_unload_entry(hass, entry) is True
        entry.runtime_data.coordinator.stop.assert_called_once()
        entry.runtime_data.coordinator.async_shutdown.assert_awaited_once()
        entry.runtime_data.device.stop.assert_awaited_once()
