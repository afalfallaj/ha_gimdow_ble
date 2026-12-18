"""Tests for lock.py — GimdowBLELock construction and async_added_to_hass.

Regression coverage: async_added_to_hass must NOT restore last-known-state
from HA's RestoreEntity (deliberately removed — see the comment in
lock.py::async_added_to_hass). The lock manager's own
on_connected()/_handle_unknown_state() logic is the sole authority for
resolving lock state after a restart: restoring a possibly-stale
"locked"/"unlocked" from before an HA-down window (during which the lock
could have been operated manually) risked reasserting the wrong position.

This file also exists because lock.py had zero test coverage before this
change (homeassistant.components.lock was a bare MagicMock in conftest.py,
so `class GimdowBLELock(..., LockEntity)` couldn't even be defined) — so a
green full-suite run alone would not have caught an MRO/import break here.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from custom_components.gimdow_ble.const import (
    DEFAULT_ALWAYS_CONSIDER_LOCKED,
    DEFAULT_DOOR_OPEN_ACTION,
    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
)
from custom_components.gimdow_ble.devices import GimdowBLEData
from custom_components.gimdow_ble.gimdow_ble.lock_manager import LockTransitionState
from custom_components.gimdow_ble.lock import GimdowBLELock, GimdowBLELockMapping


def _make_device(
    *, address: str = "AA:BB:CC:DD:EE:FF", on_demand: bool = False
) -> MagicMock:
    dev = MagicMock()
    dev.address = address
    dev.on_demand = on_demand
    dev.category = "jtmspro"
    dev.product_id = "rlyxv7pe"
    dev.name = "My Lock"
    dev.device_id = "dev-001"
    dev.hardware_version = "1.0"
    dev.device_version = "3.1"
    dev.protocol_version = "2.0"
    dev.product_model = "A1 PRO MAX"
    dev.product_name = "Gimdow Lock"
    dev.datapoints = MagicMock()
    dev.register_connected_callback.return_value = MagicMock()
    return dev


def _make_lock(
    device: MagicMock,
    *,
    prevent_redundant_commands: bool = DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    always_consider_locked: bool = DEFAULT_ALWAYS_CONSIDER_LOCKED,
    door_open_action: str = DEFAULT_DOOR_OPEN_ACTION,
    has_door_sensor: bool = False,
) -> tuple[GimdowBLELock, GimdowBLEData]:
    mapping = GimdowBLELockMapping(
        lock_dp_id=46,
        unlock_dp_id=6,
        state_dp_id=47,
        unlock_value=True,
        lock_value=True,
        description=SimpleNamespace(key="lock", translation_key=None),
    )
    product = SimpleNamespace(name="A1 PRO MAX", manufacturer="Gimdow", is_lock=True)
    data = GimdowBLEData(
        title="Gimdow Lock",
        device=device,
        product=product,
        manager=MagicMock(),
        coordinator=MagicMock(),
        door_update_signal="gimdow_door_update_test",
        virtual_auto_lock_signal="gimdow_virtual_auto_lock_test",
        virtual_auto_lock_time_signal="gimdow_virtual_auto_lock_time_test",
        has_door_sensor=has_door_sensor,
        prevent_redundant_commands=prevent_redundant_commands,
        always_consider_locked=always_consider_locked,
        door_open_action=door_open_action,
    )
    hass = MagicMock()
    entity = GimdowBLELock(
        hass=hass,
        coordinator=MagicMock(),
        device=device,
        product=product,
        lock_mapping=mapping,
        data=data,
    )
    entity.hass = hass
    return entity, data


class TestLockConstruction:
    def test_constructs_without_error(self) -> None:
        device = _make_device()
        entity, _ = _make_lock(device)
        assert entity is not None

    def test_no_restore_entity_apis_referenced(self) -> None:
        device = _make_device()
        entity, _ = _make_lock(device)
        assert not hasattr(entity, "async_get_last_state")
        assert not hasattr(entity._lock_manager, "restore_last_known_state")


class TestLockAddedToHass:
    async def test_runs_without_restoring_last_known_state(self) -> None:
        device = _make_device()
        entity, _ = _make_lock(device)

        await entity.async_added_to_hass()

        assert entity._lock_manager._last_known_state is None

    async def test_door_state_known_at_add_time_still_evaluated(self) -> None:
        """is_door_open pre-populated (e.g. door sensor restored first) must
        still reach on_door_changed — unrelated to the removed restore path,
        and must keep working."""
        device = _make_device()
        entity, data = _make_lock(device)
        data.is_door_open = False

        await entity.async_added_to_hass()

        assert entity._lock_manager._door_state_known is True


class TestAutoLockArmingOnConnect:
    """Auto-lock is armed on the coordinator's connected flip, not on every handshake."""

    @staticmethod
    def _entity():
        device = _make_device()
        device.get_lock_state.return_value = None
        entity, _ = _make_lock(device)
        entity.async_write_ha_state = MagicMock()
        entity._lock_manager.on_connected = MagicMock()
        entity._lock_manager.arm_auto_lock_if_idle = MagicMock()
        return entity

    def test_connected_flip_arms_auto_lock(self) -> None:
        entity = self._entity()
        entity._coordinator.connected = True
        entity._was_connected = False

        entity._handle_coordinator_update()

        entity._lock_manager.on_connected.assert_called_once()
        entity._lock_manager.arm_auto_lock_if_idle.assert_called_once()

    def test_already_connected_does_not_arm_again(self) -> None:
        entity = self._entity()
        entity._coordinator.connected = True
        entity._was_connected = True

        entity._handle_coordinator_update()

        entity._lock_manager.arm_auto_lock_if_idle.assert_not_called()

    def test_ble_handshake_does_not_arm(self) -> None:
        entity = self._entity()

        entity._on_ble_reconnected()

        entity._lock_manager.on_connected.assert_called_once()
        entity._lock_manager.arm_auto_lock_if_idle.assert_not_called()


class TestAlwaysConsiderLockedEntity:
    def test_forwards_options_into_lock_manager_config(self) -> None:
        device = _make_device()
        entity, _ = _make_lock(
            device,
            prevent_redundant_commands=False,
            always_consider_locked=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
            has_door_sensor=True,
        )
        cfg = entity._lock_manager._config
        assert cfg.prevent_redundant_commands is False
        assert cfg.always_consider_locked is True
        assert cfg.door_open_action == DOOR_OPEN_ACTION_UNLOCK_DELAYED

    def test_disabled_preserves_raw_unlocked_state(self) -> None:
        device = _make_device()
        device.get_lock_state.return_value = False
        entity, _ = _make_lock(device, always_consider_locked=False)
        assert entity.is_locked is False

    def test_truth_table_when_enabled(self) -> None:
        device = _make_device()
        entity, _ = _make_lock(
            device, always_consider_locked=True, has_door_sensor=True
        )

        # No door open yet + raw unlocked → Locked
        device.get_lock_state.return_value = False
        assert entity.is_locked is True
        assert entity.is_jammed is False

        # Door closed + raw unlocked → Locked
        entity._lock_manager.on_door_changed(False)
        assert entity.is_locked is True
        assert entity.is_jammed is False

        # Door open + raw unlocked → Unlocked (and NOT jammed)
        entity._lock_manager.on_door_changed(True)
        assert entity.is_locked is False
        assert entity.is_jammed is False
        assert entity.extra_state_attributes == {"lock_blocked_reason": "none"}

        # Door open + raw locked → Locked & Jammed (door_open_locked)
        device.get_lock_state.return_value = True
        assert entity.is_locked is True
        assert entity.is_jammed is True
        assert entity.extra_state_attributes == {
            "lock_blocked_reason": "door_open_locked"
        }

        # Unknown (DP47 None or TIMEOUT_UNKNOWN) stays None
        entity._lock_manager.on_door_changed(False)
        device.get_lock_state.return_value = None
        assert entity.is_locked is None

        device.get_lock_state.return_value = False
        entity._lock_manager._transition_state = LockTransitionState.TIMEOUT_UNKNOWN
        assert entity.is_locked is None

    def test_coordinator_update_passes_raw_state_not_overridden_locked(self) -> None:
        device = _make_device()
        device.get_lock_state.return_value = False
        entity, _ = _make_lock(device, always_consider_locked=True)
        entity.async_write_ha_state = MagicMock()
        entity._lock_manager.on_coordinator_update = MagicMock()
        entity._lock_manager.update_attribution = MagicMock(return_value=(False, None))

        assert entity.is_locked is True
        entity._handle_coordinator_update()

        entity._lock_manager.on_coordinator_update.assert_called_once_with(
            False, state_dp_updated=True
        )
        entity._lock_manager.update_attribution.assert_called_once_with(False, None)
        assert entity._last_is_locked is False

    def test_coordinator_update_forwards_state_dp_updated_from_last_updated_dp_ids(
        self,
    ) -> None:
        device = _make_device()
        device.get_lock_state.return_value = False
        entity, _ = _make_lock(device, always_consider_locked=True)
        entity.async_write_ha_state = MagicMock()
        entity._lock_manager.on_coordinator_update = MagicMock()

        entity._coordinator.last_updated_dp_ids = frozenset({9})  # battery only
        entity._handle_coordinator_update()
        entity._lock_manager.on_coordinator_update.assert_called_with(
            False, state_dp_updated=False
        )

        entity._coordinator.last_updated_dp_ids = frozenset({47})
        entity._handle_coordinator_update()
        entity._lock_manager.on_coordinator_update.assert_called_with(
            False, state_dp_updated=True
        )


# ---------------------------------------------------------------------------
# On-demand connection mode
# ---------------------------------------------------------------------------


class TestOnDemandHandshake:
    def test_handshake_does_not_call_on_connected_in_on_demand_mode(self) -> None:
        entity, _ = _make_lock(_make_device(on_demand=True))
        assert entity._lock_manager._config.on_demand is True
        entity._lock_manager = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity._on_ble_reconnected()
        entity._lock_manager.on_connected.assert_not_called()

    def test_handshake_calls_on_connected_in_persistent_mode(self) -> None:
        entity, _ = _make_lock(_make_device(on_demand=False))
        assert entity._lock_manager._config.on_demand is False
        entity._lock_manager = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity._on_ble_reconnected()
        entity._lock_manager.on_connected.assert_called_once()
