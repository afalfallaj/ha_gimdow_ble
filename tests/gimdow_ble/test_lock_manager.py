"""Tests for GimdowBLELockManager — full state machine coverage.

Covers:
  lock/unlock       — normal path, door-open pending, exception, attribution, already-locked
  unknown state     — DOUBLE_ON_ACTION, CONFIRM_LAST, deduplication, unlock path
  transition timeout — zero no-op, positive task, fires unknown, cancel, coordinator cancel
  on_connected      — transition reset, first-boot None guard, dedup, all strategies
  cleanup (M5)      — cancels all background tasks
  auto-lock timer   — N4 property, arms in unknown state (N7 guard removed), start/stop lifecycle
  attribution (S7)  — update_attribution all sources; None-guard short-circuit
  double-command (S6) — echo timeout → TIMEOUT_UNKNOWN; CancelledError; exception
  coordinator update  — transition flag clearing; safety-net timer restart
  door changed        — pending intent, auto-lock timer, state tracking
  auto-lock callback  — already locked skip; not locked fires lock(); unknown follows the strategy
  setting callbacks   — on_auto_lock_setting_changed / on_auto_lock_time_changed
  PendingLockIntent   — set/clear/bool/should_auto_execute
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.gimdow_ble.gimdow_ble.lock_manager import (
    GimdowBLELockManager,
    LockBlockedReason,
    LockManagerConfig,
    LockTransitionState,
    PendingLockIntent,
)
from custom_components.gimdow_ble.const import (
    ACTION_SOURCE_AUTO,
    ACTION_SOURCE_HA,
    DEFAULT_ALWAYS_CONSIDER_LOCKED,
    DEFAULT_DOOR_OPEN_ACTION,
    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    DOOR_OPEN_ACTION_NONE,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
    DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
    UNKNOWN_STATE_ACTION_CONFIRM_LAST,
    UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
    UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _make_manager(
    *,
    last_known_state: bool | None = None,
    unknown_state_action: str = UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
    virtual_auto_lock: bool = False,
    is_locked_return: bool | None = None,
    transition_timeout: float = 0,
    has_door_sensor: bool = False,
    prevent_redundant_commands: bool = DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    always_consider_locked: bool = DEFAULT_ALWAYS_CONSIDER_LOCKED,
    door_open_action: str = DEFAULT_DOOR_OPEN_ACTION,
    on_demand: bool = False,
) -> tuple[GimdowBLELockManager, MagicMock, MagicMock]:
    """Return (manager, hass_mock, device_mock)."""
    device = MagicMock()
    device.address = "AA:BB:CC:DD:EE:FF"
    device.get_lock_state.return_value = is_locked_return
    device.datapoints.__getitem__.return_value = None  # dp36 = None → delay=10
    device.send_control_datapoint = AsyncMock()
    device.send_command_wait_state_echo = AsyncMock(return_value=True)

    hass = MagicMock()
    hass.async_create_task.side_effect = asyncio.create_task

    config = LockManagerConfig(
        unknown_state_action=unknown_state_action,
        transition_timeout=transition_timeout,
        auto_lock_delay_fallback=30,
        lock_dp_id=46,
        unlock_dp_id=6,
        state_dp_id=47,
        lock_value=True,
        unlock_value=True,
        get_auto_lock=lambda: virtual_auto_lock,
        has_door_sensor=has_door_sensor,
        prevent_redundant_commands=prevent_redundant_commands,
        always_consider_locked=always_consider_locked,
        door_open_action=door_open_action,
        on_demand=on_demand,
    )

    mgr = GimdowBLELockManager(device, hass, config, MagicMock())
    mgr._last_known_state = last_known_state
    return mgr, hass, device


# ---------------------------------------------------------------------------
# TestOnConnected — transition reset, first-boot None guard, dedup, strategies
# ---------------------------------------------------------------------------


class TestOnConnected:
    def test_clears_transition_state_and_flags(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.LOCKING

        mgr.on_connected()

        assert mgr._transition_state == LockTransitionState.IDLE
        assert mgr.is_locking is False
        assert mgr.is_unlocking is False
        assert mgr.is_timeout_unknown is False

    def test_confirm_last_no_prior_state_no_task(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            last_known_state=None,
        )
        mgr.on_connected()
        hass.async_create_task.assert_not_called()
        assert mgr._resolution_task is None

    def test_confirm_last_with_prior_state_creates_task(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            last_known_state=True,
        )
        hass.async_create_task.side_effect = lambda coro, **kw: coro.close()
        mgr.on_connected()
        hass.async_create_task.assert_called_once()

    def test_confirm_last_does_not_duplicate_running_task(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            last_known_state=True,
        )
        fake_task = MagicMock()
        fake_task.done.return_value = False
        mgr._resolution_task = fake_task

        mgr.on_connected()

        hass.async_create_task.assert_not_called()

    def test_force_lock_twice_no_prior_state_no_task(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
            last_known_state=None,
        )
        mgr.on_connected()
        hass.async_create_task.assert_not_called()
        assert mgr._resolution_task is None

    def test_force_lock_twice_with_prior_state_creates_task(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
            last_known_state=False,
        )
        hass.async_create_task.side_effect = lambda coro, **kw: coro.close()
        mgr.on_connected()
        hass.async_create_task.assert_called_once()

    def test_double_on_action_no_task_on_connected(self) -> None:
        mgr, hass, _ = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        mgr.on_connected()
        hass.async_create_task.assert_not_called()


# ---------------------------------------------------------------------------
# TestCleanup (M5)
# ---------------------------------------------------------------------------


class TestCleanup:
    async def test_cleanup_cancels_transition_timeout_task(self) -> None:
        mgr, _, _ = _make_manager()

        async def _noop():
            await asyncio.sleep(100)

        mgr._transition_timeout_task = asyncio.create_task(_noop())
        assert not mgr._transition_timeout_task.cancelled()

        mgr.cleanup()
        await asyncio.sleep(0)

        assert mgr._transition_timeout_task is None

    async def test_cleanup_cancels_resolution_task(self) -> None:
        mgr, _, _ = _make_manager()

        async def _noop():
            await asyncio.sleep(100)

        mgr._resolution_task = asyncio.create_task(_noop())
        assert not mgr._resolution_task.done()

        mgr.cleanup()
        await asyncio.sleep(0)

        assert mgr._resolution_task is None

    def test_cleanup_cancels_auto_lock_timer(self) -> None:
        mgr, _, _ = _make_manager()
        fake_cancel = MagicMock()
        mgr._auto_lock_timer = fake_cancel

        mgr.cleanup()

        fake_cancel.assert_called_once()
        assert mgr._auto_lock_timer is None

    def test_cleanup_safe_with_no_tasks(self) -> None:
        mgr, _, _ = _make_manager()
        mgr.cleanup()  # must not raise


# ---------------------------------------------------------------------------
# TestAutoLockTimer (N7 — start_auto_lock_timer guards)
# ---------------------------------------------------------------------------


class TestAutoLockTimer:
    def test_not_started_when_door_state_unknown(self) -> None:
        """start_auto_lock_timer skips when door state has never been reported (N7)."""
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mgr.start_auto_lock_timer()
            mock_acl.assert_not_called()
        assert mgr._auto_lock_timer is None

    def test_started_when_is_locked_none(self) -> None:
        """Unknown lock state is not a barrier: the strategy decides at fire time."""
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=None)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.on_door_changed(False)  # marks door known and arms the timer
            mock_acl.assert_called_once()
        assert mgr._auto_lock_timer is not None

    def test_started_in_timeout_unknown_even_with_stale_locked_dp(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=True)
        mgr._door_state_known = True
        mgr._transition_state = LockTransitionState.TIMEOUT_UNKNOWN
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.start_auto_lock_timer()
            mock_acl.assert_called_once()

    def test_not_started_while_locking(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=None)
        mgr._door_state_known = True
        mgr._transition_state = LockTransitionState.LOCKING
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mgr.start_auto_lock_timer()
            mock_acl.assert_not_called()
        assert mgr._auto_lock_timer is None

    def test_not_started_when_already_locked(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=True)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mgr.start_auto_lock_timer()
            mock_acl.assert_not_called()
        assert mgr._auto_lock_timer is None

    def test_not_started_when_auto_lock_disabled(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=False, is_locked_return=False)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mgr.start_auto_lock_timer()
            mock_acl.assert_not_called()

    def test_started_when_unlocked_and_door_known(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        mgr.on_door_changed(False)  # mark door state known
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.start_auto_lock_timer()
            mock_acl.assert_called_once()
        assert mgr._auto_lock_timer is not None


# ---------------------------------------------------------------------------
# TestAutoLockTimerRestoreRace — restart restore-ordering regression
#
# On a full HA restart, start_auto_lock_timer() can run (via the door-sensor
# path) before the auto_lock_time NUMBER entity has finished restoring DP36
# into the datapoint cache — HA sets up all platforms concurrently, with no
# ordering guarantee between them. If that race is lost, the timer latches
# onto auto_lock_delay_fallback instead of the user's configured delay, and
# the coordinator's safety net never corrects it afterwards because it only
# fires when _auto_lock_timer is None. The integration's fix re-dispatches
# the door signal once every platform's entities are guaranteed restored,
# forcing exactly the stop-and-replace this test asserts.
# ---------------------------------------------------------------------------


class TestAutoLockTimerRestoreRace:
    def test_falls_back_when_datapoint_absent(self) -> None:
        mgr, _, device = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        device.datapoints.__getitem__.return_value = None  # DP36 not yet restored
        mgr.on_door_changed(False)  # mark door state known + first (racy) trigger

        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.start_auto_lock_timer()

        assert mock_acl.call_args.args[1] == 30  # auto_lock_delay_fallback

    def test_uses_restored_delay_when_datapoint_present(self) -> None:
        mgr, _, device = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        fake_dp = MagicMock()
        fake_dp.value = 300
        device.datapoints.__getitem__.return_value = fake_dp
        mgr.on_door_changed(False)

        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.start_auto_lock_timer()

        assert mock_acl.call_args.args[1] == 300

    def test_late_restore_cancels_and_replaces_fallback_timer(self) -> None:
        """The actual bug-fix contract: a re-trigger after DP36 finally lands
        must cancel the wrongly-delayed timer, not leave it running forever."""
        mgr, _, device = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        device.datapoints.__getitem__.return_value = None  # racy: not restored yet

        first_cancel = MagicMock()
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = first_cancel
            mgr.on_door_changed(False)  # first (racy) trigger — latches fallback
            assert mock_acl.call_args.args[1] == 30

        # NUMBER entity's restore lands late, populating DP36 = 300s.
        fake_dp = MagicMock()
        fake_dp.value = 300
        device.datapoints.__getitem__.return_value = fake_dp

        # __init__.py's post-forward re-dispatch fires the door signal again.
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.on_door_changed(False)
            assert mock_acl.call_args.args[1] == 300

        first_cancel.assert_called_once()

    def test_safety_net_does_not_correct_an_already_running_timer(self) -> None:
        """Documents why the re-dispatch fix is necessary: on_coordinator_update's
        safety net is gated on _auto_lock_timer is None, so once ANY timer is
        running (even with the wrong delay), it will not self-correct on its
        own — something must explicitly call start_auto_lock_timer() again."""
        mgr, _, _ = _make_manager(virtual_auto_lock=True)
        mgr._auto_lock_timer = MagicMock()  # a (possibly wrong-delay) timer exists
        mgr._is_door_open = False
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_coordinator_update(False)

        mgr.start_auto_lock_timer.assert_not_called()


# ---------------------------------------------------------------------------
# TestAutoLockProperty (N4)
# ---------------------------------------------------------------------------


class TestAutoLockProperty:
    def test_false_with_no_timer(self) -> None:
        mgr, _, _ = _make_manager()
        assert mgr.auto_lock_timer_active is False

    def test_true_when_timer_set(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._auto_lock_timer = MagicMock()
        assert mgr.auto_lock_timer_active is True

    def test_false_after_stop(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._auto_lock_timer = MagicMock()
        mgr.stop_auto_lock_timer()
        assert mgr.auto_lock_timer_active is False


# ---------------------------------------------------------------------------
# TestAutoLockSettingChanged
# ---------------------------------------------------------------------------


class TestAutoLockSettingChanged:
    def test_calls_start_auto_lock_timer(self) -> None:
        """on_auto_lock_setting_changed must call start_auto_lock_timer."""
        mgr, _, _ = _make_manager()
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_auto_lock_setting_changed()

        mgr.start_auto_lock_timer.assert_called_once()


# ---------------------------------------------------------------------------
# TestAutoLockTimeChanged
# ---------------------------------------------------------------------------


class TestAutoLockTimeChanged:
    def test_calls_start_auto_lock_timer(self) -> None:
        """on_auto_lock_time_changed must call start_auto_lock_timer."""
        mgr, _, _ = _make_manager()
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_auto_lock_time_changed()

        mgr.start_auto_lock_timer.assert_called_once()


# ---------------------------------------------------------------------------
# TestUpdateAttribution (S7)
# ---------------------------------------------------------------------------


class TestUpdateAttribution:
    def test_none_current_returns_false_none(self) -> None:
        """update_attribution short-circuits when current_is_locked is None (S7)."""
        mgr, _, _ = _make_manager()
        changed, by = mgr.update_attribution(
            current_is_locked=None, last_is_locked=False
        )
        assert changed is False
        assert by is None

    def test_no_transition_when_state_same(self) -> None:
        mgr, _, _ = _make_manager()
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=True
        )
        assert changed is False
        assert by is None

    def test_no_transition_when_last_is_none(self) -> None:
        mgr, _, _ = _make_manager()
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=None
        )
        assert changed is False
        assert by is None

    def test_auto_source_returns_auto_lock_string(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = ACTION_SOURCE_AUTO
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=False
        )
        assert changed is True
        assert by == "Auto Lock"

    def test_ha_source_returns_none(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = ACTION_SOURCE_HA
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=False
        )
        assert changed is True
        assert by is None

    def test_manual_source_returns_manual_string(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = None
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=False
        )
        assert changed is True
        assert by == "Manual"

    def test_clears_pending_source_after_transition(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = ACTION_SOURCE_AUTO
        mgr.update_attribution(current_is_locked=False, last_is_locked=True)
        assert mgr._pending_action_source is None

    def test_auto_source_consumed_on_unknown_to_locked(self) -> None:
        """Auto-lock resolving unknown -> locked must not leak the AUTO source."""
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = ACTION_SOURCE_AUTO
        changed, by = mgr.update_attribution(
            current_is_locked=True, last_is_locked=None
        )
        assert (changed, by) == (True, "Auto Lock")
        assert mgr._pending_action_source is None

        # The next real transition is a manual one.
        changed, by = mgr.update_attribution(
            current_is_locked=False, last_is_locked=True
        )
        assert (changed, by) == (True, "Manual")

    def test_auto_source_not_consumed_on_unknown_to_unlocked(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._pending_action_source = ACTION_SOURCE_AUTO
        changed, by = mgr.update_attribution(
            current_is_locked=False, last_is_locked=None
        )
        assert (changed, by) == (False, None)
        assert mgr._pending_action_source == ACTION_SOURCE_AUTO


# ---------------------------------------------------------------------------
# TestDoubleCommandToState (S6)
# ---------------------------------------------------------------------------


class TestDoubleCommandToState:
    async def test_both_echo_timeout_sets_timeout_unknown(self) -> None:
        """TIMEOUT_UNKNOWN when both attempts time out."""
        mgr, _, device = _make_manager(is_locked_return=None)
        device.send_command_wait_state_echo = AsyncMock(return_value=False)

        await mgr._double_command_to_state(True)

        assert mgr.is_timeout_unknown is True
        assert device.send_command_wait_state_echo.call_count == 2

    async def test_always_sends_two_commands(self) -> None:
        """Both commands are always sent even when attempt 1 echo confirms target state."""
        mgr, _, device = _make_manager(is_locked_return=True)
        device.send_command_wait_state_echo = AsyncMock(return_value=True)

        await mgr._double_command_to_state(True)

        assert device.send_command_wait_state_echo.call_count == 2

    async def test_echo_success_clears_flags(self) -> None:
        """is_timeout_unknown=False and transition cleared after both echoes confirm."""
        mgr, _, device = _make_manager(is_locked_return=True)
        device.send_command_wait_state_echo = AsyncMock(return_value=True)

        await mgr._double_command_to_state(True)

        assert mgr.is_timeout_unknown is False
        assert mgr.is_locking is False
        assert mgr.is_unlocking is False

    async def test_attempt1_timeout_still_sends_attempt2(self) -> None:
        """No echo on attempt 1 must not abort — attempt 2 is always sent."""
        mgr, _, device = _make_manager(is_locked_return=False)
        device.send_command_wait_state_echo = AsyncMock(side_effect=[False, True])

        await mgr._double_command_to_state(False)

        assert device.send_command_wait_state_echo.call_count == 2
        assert mgr.is_timeout_unknown is False

    async def test_cancelled_error_raises_and_cleans_up(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=None)
        mgr._transition_state = LockTransitionState.LOCKING
        device.send_command_wait_state_echo = AsyncMock(
            side_effect=asyncio.CancelledError
        )

        with pytest.raises(asyncio.CancelledError):
            await mgr._double_command_to_state(True)

        assert mgr.is_locking is False
        assert mgr.is_unlocking is False

    async def test_exception_cleans_up_flags(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=None)
        device.send_command_wait_state_echo = AsyncMock(
            side_effect=RuntimeError("fail")
        )

        await mgr._double_command_to_state(True)  # must not raise

        assert mgr.is_locking is False
        assert mgr.is_unlocking is False

    async def test_unlock_starts_auto_lock_timer(self) -> None:
        mgr, _, device = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        device.send_command_wait_state_echo = AsyncMock(return_value=True)
        mgr.start_auto_lock_timer = MagicMock()

        await mgr._double_command_to_state(target_lock=False)

        mgr.start_auto_lock_timer.assert_called()


# ---------------------------------------------------------------------------
# TestOnCoordinatorUpdate
# ---------------------------------------------------------------------------


class TestOnCoordinatorUpdate:
    def test_locked_clears_is_locking(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.LOCKING
        mgr.on_coordinator_update(True)
        assert mgr.is_locking is False

    def test_locked_does_not_clear_is_unlocking(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.UNLOCKING
        mgr.on_coordinator_update(True)
        assert mgr.is_unlocking is True

    def test_unlocked_clears_is_unlocking(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.UNLOCKING
        mgr.on_coordinator_update(False)
        assert mgr.is_unlocking is False

    def test_unlocked_does_not_clear_is_locking(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.LOCKING
        mgr.on_coordinator_update(False)
        assert mgr.is_locking is True

    def test_none_leaves_flags_unchanged(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._transition_state = LockTransitionState.LOCKING
        mgr._last_known_state = True
        mgr.on_coordinator_update(None)
        assert mgr.is_locking is True
        assert mgr._last_known_state is True

    def test_updates_last_known_state(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._last_known_state = None
        mgr.on_coordinator_update(True)
        assert mgr._last_known_state is True

    def test_none_does_not_update_last_known_state(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._last_known_state = True
        mgr.on_coordinator_update(None)
        assert mgr._last_known_state is True

    def test_safety_net_restarts_timer_when_unlocked(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True)
        mgr._auto_lock_timer = None
        mgr._is_door_open = False
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_coordinator_update(is_locked=False)

        mgr.start_auto_lock_timer.assert_called()

    def test_safety_net_skipped_if_timer_exists(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True)
        mgr._auto_lock_timer = MagicMock()
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_coordinator_update(is_locked=False)

        mgr.start_auto_lock_timer.assert_not_called()

    def test_safety_net_skipped_if_locked(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True)
        mgr._auto_lock_timer = None
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_coordinator_update(is_locked=True)

        mgr.start_auto_lock_timer.assert_not_called()

    def test_safety_net_skipped_if_door_open(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, has_door_sensor=True)
        mgr._auto_lock_timer = None
        mgr._is_door_open = True
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_coordinator_update(is_locked=False)

        mgr.start_auto_lock_timer.assert_not_called()


# ---------------------------------------------------------------------------
# TestOnDoorChanged
# ---------------------------------------------------------------------------


class TestOnDoorChanged:
    async def test_door_close_with_pending_creates_lock_task(self) -> None:
        """Door closes while pending → lock() task created, pending cleared."""
        mgr, hass, _ = _make_manager()
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
        assert mgr._pending.active

        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ):
            mgr.on_door_changed(is_open=False)

        hass.async_create_task.assert_called_once()
        assert not mgr._pending.active

    def test_door_close_without_pending_no_lock_task(self) -> None:
        """Door closes with no pending intent → no lock() task created."""
        mgr, hass, _ = _make_manager()
        assert not mgr._pending.active

        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ):
            mgr.on_door_changed(is_open=False)

        hass.async_create_task.assert_not_called()

    def test_door_closed_calls_start_auto_lock_timer(self) -> None:
        mgr, _, _ = _make_manager()
        mgr.start_auto_lock_timer = MagicMock()

        mgr.on_door_changed(False)

        mgr.start_auto_lock_timer.assert_called_once()

    def test_door_open_with_pending_does_not_call_lock(self) -> None:
        mgr, hass, _ = _make_manager()
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)

        mgr.on_door_changed(True)

        hass.async_create_task.assert_not_called()

    def test_door_open_sets_door_state(self) -> None:
        mgr, _, _ = _make_manager()
        mgr.on_door_changed(is_open=True)
        assert mgr._is_door_open is True

    def test_door_close_sets_door_state(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._is_door_open = True
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ):
            mgr.on_door_changed(is_open=False)
        assert mgr._is_door_open is False


# ---------------------------------------------------------------------------
# TestAutoLockTimerLifecycle
# ---------------------------------------------------------------------------


class TestAutoLockTimerLifecycle:
    def test_stop_timer_safe_when_none(self) -> None:
        mgr, _, _ = _make_manager()
        mgr.stop_auto_lock_timer()  # must not raise

    def test_stop_cancels_running_timer(self) -> None:
        mgr, _, _ = _make_manager()
        cancel_fn = MagicMock()
        mgr._auto_lock_timer = cancel_fn
        mgr.stop_auto_lock_timer()
        cancel_fn.assert_called_once()
        assert mgr._auto_lock_timer is None

    def test_start_then_stop(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=False)
        mgr.on_door_changed(False)  # mark door state known
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            cancel_fn = MagicMock()
            mock_acl.return_value = cancel_fn
            mgr.start_auto_lock_timer()
            assert mgr._auto_lock_timer is not None

            mgr.stop_auto_lock_timer()
            cancel_fn.assert_called_once()
            assert mgr._auto_lock_timer is None


# ---------------------------------------------------------------------------
# TestAutoLockCallback
# ---------------------------------------------------------------------------


class TestAutoLockCallback:
    async def test_already_locked_skips_lock(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        device.send_command_wait_state_echo = AsyncMock()

        await mgr._auto_lock_callback(None)

        device.send_command_wait_state_echo.assert_not_awaited()

    async def test_not_locked_calls_lock(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        device.send_control_datapoint = AsyncMock()

        await mgr._auto_lock_callback(None)

        device.send_control_datapoint.assert_awaited()

    async def test_resets_auto_lock_timer_reference(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        mgr._auto_lock_timer = MagicMock()

        await mgr._auto_lock_callback(None)

        assert mgr._auto_lock_timer is None


class TestAutoLockCallbackUnknownState:
    """Auto-lock fired in unknown state follows the configured strategy."""

    async def test_double_on_action_double_commands_lock(self) -> None:
        mgr, _, device = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
            is_locked_return=None,
        )

        await mgr._auto_lock_callback(None)
        await mgr._resolution_task

        assert device.send_command_wait_state_echo.await_count == 2
        for call in device.send_command_wait_state_echo.await_args_list:
            assert call.args[0] == 46  # lock DP

    @pytest.mark.parametrize(
        "action",
        [UNKNOWN_STATE_ACTION_CONFIRM_LAST, UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE],
    )
    async def test_reconnect_strategies_send_nothing_and_drop_source(
        self, action: str
    ) -> None:
        mgr, _, device = _make_manager(unknown_state_action=action, is_locked_return=None)

        await mgr._auto_lock_callback(None)

        assert mgr._resolution_task is None
        device.send_command_wait_state_echo.assert_not_awaited()
        device.send_control_datapoint.assert_not_awaited()
        assert mgr._pending_action_source is None

    async def test_timeout_unknown_with_stale_locked_dp_still_fires(self) -> None:
        mgr, _, device = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
            is_locked_return=True,  # stale raw DP47
        )
        mgr._transition_state = LockTransitionState.TIMEOUT_UNKNOWN

        await mgr._auto_lock_callback(None)
        await mgr._resolution_task

        assert device.send_command_wait_state_echo.await_count == 2

    async def test_fire_during_running_resolution_is_ignored_and_source_dropped(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
            is_locked_return=None,
        )
        mgr._resolution_task = asyncio.create_task(asyncio.sleep(10))
        try:
            await mgr._auto_lock_callback(None)

            device.send_command_wait_state_echo.assert_not_awaited()
            assert mgr._pending_action_source is None
            # A later manual None -> unlocked must not be mislabeled.
            changed, by = mgr.update_attribution(
                current_is_locked=False, last_is_locked=None
            )
            assert (changed, by) == (False, None)
        finally:
            mgr._resolution_task.cancel()
            await asyncio.gather(mgr._resolution_task, return_exceptions=True)

    async def test_door_open_pending_relock_still_double_commands(self) -> None:
        """Door-close pending lock stays explicit under every strategy."""
        mgr, _, device = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            is_locked_return=None,
        )
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)

        await mgr.lock()
        await mgr._resolution_task

        assert device.send_command_wait_state_echo.await_count == 2

    async def test_manual_lock_in_timeout_unknown_keeps_raw_read(self) -> None:
        """lock() must not use the entity-level unknown, or it cancels recovery."""
        mgr, _, device = _make_manager(
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            is_locked_return=False,  # raw DP47 says unlocked
        )
        mgr._transition_state = LockTransitionState.TIMEOUT_UNKNOWN
        recovery = asyncio.create_task(asyncio.sleep(10))
        mgr._resolution_task = recovery
        try:
            await mgr.lock()

            assert not recovery.cancelled()
            device.send_control_datapoint.assert_awaited_once()
        finally:
            recovery.cancel()
            await asyncio.gather(recovery, return_exceptions=True)


class TestArmAutoLockIfIdle:
    def test_arms_when_idle_and_door_known(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=None)
        mgr._door_state_known = True
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            mgr.arm_auto_lock_if_idle()
            mock_acl.assert_called_once()
        assert mgr._auto_lock_timer is not None

    def test_does_not_restart_running_timer(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=None)
        mgr._door_state_known = True
        running = MagicMock()
        mgr._auto_lock_timer = running
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mgr.arm_auto_lock_if_idle()
            mock_acl.assert_not_called()
        assert mgr._auto_lock_timer is running

    def test_skipped_when_door_state_unknown(self) -> None:
        mgr, _, _ = _make_manager(virtual_auto_lock=True, is_locked_return=None)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl, patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.pn_async_create"
        ) as mock_pn:
            mgr.arm_auto_lock_if_idle()
            mock_acl.assert_not_called()
            mock_pn.assert_not_called()  # no "no door sensor" notification at startup


# ---------------------------------------------------------------------------
# TestPendingLockIntent
# ---------------------------------------------------------------------------


class TestPendingLockIntent:
    def test_initially_inactive(self) -> None:
        p = PendingLockIntent(MagicMock())
        assert not p.active
        assert not bool(p)

    def test_set_makes_active(self) -> None:
        cb = MagicMock()
        p = PendingLockIntent(cb)
        p.set(LockBlockedReason.DOOR_OPEN_PENDING)
        assert p.active
        assert p.reason == LockBlockedReason.DOOR_OPEN_PENDING
        cb.assert_called_once()

    def test_clear_makes_inactive(self) -> None:
        cb = MagicMock()
        p = PendingLockIntent(cb)
        p.set(LockBlockedReason.DOOR_OPEN_PENDING)
        p.clear()
        assert not p.active

    def test_clear_noop_when_already_clear(self) -> None:
        cb = MagicMock()
        p = PendingLockIntent(cb)
        p.clear()  # must not raise or call cb
        cb.assert_not_called()

    def test_should_auto_execute_false_when_auto_lock_active(self) -> None:
        p = PendingLockIntent(MagicMock())
        p.set(LockBlockedReason.DOOR_OPEN_PENDING)
        assert p.should_auto_execute(auto_lock_active=True) is False

    def test_should_auto_execute_true_when_auto_lock_inactive(self) -> None:
        p = PendingLockIntent(MagicMock())
        p.set(LockBlockedReason.DOOR_OPEN_PENDING)
        assert p.should_auto_execute(auto_lock_active=False) is True


# ---------------------------------------------------------------------------
# TestLockNormalPath
# ---------------------------------------------------------------------------


class TestLockNormalPath:
    async def test_lock_sets_is_locking_true(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        await mgr.lock()
        assert mgr.is_locking is True

    async def test_lock_sends_control_datapoint(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        await mgr.lock()
        device.send_control_datapoint.assert_awaited_once_with(46, True)

    async def test_lock_sets_action_source_ha(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        await mgr.lock()
        assert mgr._pending_action_source == ACTION_SOURCE_HA

    async def test_lock_calls_stop_auto_lock_timer_first(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        cancel_fn = MagicMock()
        mgr._auto_lock_timer = cancel_fn
        await mgr.lock()
        cancel_fn.assert_called_once()

    async def test_lock_door_open_sets_pending_not_locking(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False, has_door_sensor=True)
        mgr._is_door_open = True
        mgr._door_state_known = True
        await mgr.lock()
        assert mgr._pending.active
        assert mgr._pending.reason == LockBlockedReason.DOOR_OPEN_PENDING
        assert mgr.is_locking is False
        device.send_control_datapoint.assert_not_awaited()

    async def test_lock_exception_clears_is_locking(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        device.send_control_datapoint = AsyncMock(side_effect=Exception("BLE error"))
        with pytest.raises(Exception, match="BLE error"):
            await mgr.lock()
        assert mgr.is_locking is False

    async def test_lock_already_locked_skips_command(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        await mgr.lock()
        device.send_control_datapoint.assert_not_awaited()
        assert mgr.is_locking is False


# ---------------------------------------------------------------------------
# TestUnlockNormalPath
# ---------------------------------------------------------------------------


class TestUnlockNormalPath:
    async def test_unlock_sets_is_unlocking_true(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        await mgr.unlock()
        assert mgr.is_unlocking is True

    async def test_unlock_sends_control_datapoint(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        await mgr.unlock()
        device.send_control_datapoint.assert_awaited_once_with(6, True)

    async def test_unlock_sets_action_source_ha(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        await mgr.unlock()
        assert mgr._pending_action_source == ACTION_SOURCE_HA

    async def test_unlock_with_active_pending_clears_pending_only(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False)
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
        await mgr.unlock()
        assert not mgr._pending.active
        assert mgr.is_unlocking is False
        device.send_control_datapoint.assert_not_awaited()

    async def test_unlock_exception_clears_is_unlocking(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True)
        device.send_control_datapoint = AsyncMock(side_effect=Exception("BLE error"))
        with pytest.raises(Exception, match="BLE error"):
            await mgr.unlock()
        assert mgr.is_unlocking is False

    async def test_unlock_starts_auto_lock_timer_on_success(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=True, virtual_auto_lock=True)
        mgr.on_door_changed(False)
        # First call: True (so unlock() sends the command); subsequent calls: False
        # (so start_auto_lock_timer() sees the device as unlocked and starts the timer).
        device.get_lock_state.side_effect = [True, False]
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later"
        ) as mock_acl:
            mock_acl.return_value = MagicMock()
            await mgr.unlock()
        mock_acl.assert_called_once()


# ---------------------------------------------------------------------------
# TestTransitionTimeout
# ---------------------------------------------------------------------------


class TestTransitionTimeout:
    def test_zero_timeout_creates_no_task(self) -> None:
        mgr, _, _ = _make_manager(transition_timeout=0)
        mgr._start_transition_timeout()
        assert mgr._transition_timeout_task is None

    async def test_positive_timeout_creates_task(self) -> None:
        mgr, _, _ = _make_manager(transition_timeout=1)
        mgr._start_transition_timeout()
        assert mgr._transition_timeout_task is not None
        mgr._cancel_transition_timeout()

    async def test_timeout_fires_sets_unknown_and_clears_flags(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False, transition_timeout=0.05)
        await mgr.lock()
        assert mgr.is_locking is True
        assert mgr._transition_timeout_task is not None
        await asyncio.sleep(0.15)
        assert mgr.is_timeout_unknown is True
        assert mgr.is_locking is False
        assert mgr.is_unlocking is False

    async def test_cancel_transition_timeout_safe_when_none(self) -> None:
        mgr, _, _ = _make_manager()
        mgr._cancel_transition_timeout()

    async def test_coordinator_update_cancels_timeout_task(self) -> None:
        mgr, _, device = _make_manager(is_locked_return=False, transition_timeout=60)
        await mgr.lock()
        assert mgr._transition_timeout_task is not None
        mgr.on_coordinator_update(True)
        assert mgr.is_locking is False
        assert mgr._transition_timeout_task is None


# ---------------------------------------------------------------------------
# TestLockUnknownState
# ---------------------------------------------------------------------------


class TestLockUnknownState:
    async def test_double_action_creates_resolution_task(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=None,
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        device.send_command_wait_state_echo = AsyncMock(return_value=True)
        await mgr.lock()
        assert mgr._resolution_task is not None

    async def test_user_command_cancels_running_resolution_task(self) -> None:
        mgr, hass, device = _make_manager(
            is_locked_return=None,
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        async def _slow_echo(*args, **kwargs):
            await asyncio.sleep(10)
            return True
        device.send_command_wait_state_echo = AsyncMock(side_effect=_slow_echo)
        await mgr.lock()
        first_task = mgr._resolution_task
        assert first_task is not None
        device.get_lock_state.return_value = None
        await mgr.unlock()
        await asyncio.sleep(0)
        second_task = mgr._resolution_task
        assert second_task is not None
        assert second_task is not first_task
        assert first_task.cancelled() or first_task.done()

    async def test_non_user_command_deduplicates_running_task(self) -> None:
        mgr, hass, device = _make_manager(
            is_locked_return=None,
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        async def _slow_echo(*args, **kwargs):
            await asyncio.sleep(10)
            return True
        device.send_command_wait_state_echo = AsyncMock(side_effect=_slow_echo)
        await mgr._handle_unknown_state(target_lock=True, user_initiated=False)
        first_task = mgr._resolution_task
        await mgr._handle_unknown_state(target_lock=True, user_initiated=False)
        assert mgr._resolution_task is first_task

    async def test_confirm_last_in_unknown_state_is_ignored(self) -> None:
        mgr, hass, device = _make_manager(
            is_locked_return=None,
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
        )
        await mgr.lock()
        assert mgr._resolution_task is None
        device.send_control_datapoint.assert_not_awaited()

    async def test_unlock_unknown_double_action_creates_resolution_task(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=None,
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        device.send_command_wait_state_echo = AsyncMock(return_value=True)
        await mgr.unlock()
        assert mgr._resolution_task is not None

    async def test_double_command_overall_timeout(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=None,
            transition_timeout=0.01,
            unknown_state_action=UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
        )
        async def _slow_echo(*args, **kwargs):
            await asyncio.sleep(1)
            return True
        device.send_command_wait_state_echo = AsyncMock(side_effect=_slow_echo)
        await mgr._double_command_to_state(True)
        assert mgr.is_timeout_unknown is True


# ---------------------------------------------------------------------------
# TestRedundantCommandsOption (Option 1)
# ---------------------------------------------------------------------------


class TestRedundantCommandsOption:
    async def test_default_skips_redundant_lock_and_unlock(self) -> None:
        mgr_locked, _, dev_locked = _make_manager(is_locked_return=True)
        await mgr_locked.lock()
        dev_locked.send_control_datapoint.assert_not_awaited()

        mgr_unlocked, _, dev_unlocked = _make_manager(is_locked_return=False)
        await mgr_unlocked.unlock()
        dev_unlocked.send_control_datapoint.assert_not_awaited()

    async def test_redundant_lock_shows_locking_and_clears_only_on_fresh_dp47_or_soft_timeout(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            transition_timeout=0.05,
            prevent_redundant_commands=False,
        )
        await mgr.lock()
        device.send_control_datapoint.assert_awaited_once_with(46, True)
        assert mgr.is_locking is True
        assert mgr._transition_timeout_task is not None
        assert mgr.pending_action_source is None

        # Unrelated DP push (state_dp_updated=False) must NOT clear LOCKING
        mgr.on_coordinator_update(True, state_dp_updated=False)
        assert mgr.is_locking is True

        # Fresh DP47 echo clears LOCKING and cancels timeout
        mgr.on_coordinator_update(True, state_dp_updated=True)
        assert mgr.is_locking is False
        assert mgr._transition_timeout_task is None

        # Without fresh DP47 echo, soft timeout returns cleanly to IDLE (NOT TIMEOUT_UNKNOWN)
        mgr._attempt_timeout_recovery = MagicMock()
        await mgr.lock()
        assert mgr.is_locking is True
        await asyncio.sleep(0.1)
        assert mgr.is_locking is False
        assert mgr.is_timeout_unknown is False
        mgr._attempt_timeout_recovery.assert_not_called()

    async def test_redundant_lock_still_defers_when_door_open(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            prevent_redundant_commands=False,
        )
        mgr.on_door_changed(True)
        await mgr.lock()
        device.send_control_datapoint.assert_not_awaited()
        assert mgr.pending.reason == LockBlockedReason.DOOR_OPEN_PENDING

    async def test_redundant_unlock_shows_unlocking_and_clears_on_echo_or_exception(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=False,
            transition_timeout=60,
            prevent_redundant_commands=False,
            virtual_auto_lock=True,
        )
        mgr.on_door_changed(False)
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.async_call_later",
            return_value=MagicMock(),
        ) as mock_acl:
            await mgr.unlock()
        device.send_control_datapoint.assert_awaited_once_with(6, True)
        assert mgr.is_unlocking is True
        assert mgr._transition_timeout_task is not None
        assert mgr.pending_action_source is None
        mock_acl.assert_called_once()

        # Unrelated DP push keeps UNLOCKING; fresh DP47 clears it
        mgr.on_coordinator_update(False, state_dp_updated=False)
        assert mgr.is_unlocking is True
        mgr.on_coordinator_update(False, state_dp_updated=True)
        assert mgr.is_unlocking is False
        assert mgr._transition_timeout_task is None

        # Exception during redundant unlock resets UNLOCKING and cancels timeout
        device.send_control_datapoint = AsyncMock(side_effect=Exception("BLE error"))
        with pytest.raises(Exception, match="BLE error"):
            await mgr.unlock()
        assert mgr.is_unlocking is False
        assert mgr._transition_timeout_task is None

    async def test_redundant_lock_exception_clears_is_locking(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            transition_timeout=60,
            prevent_redundant_commands=False,
        )
        device.send_control_datapoint = AsyncMock(side_effect=Exception("BLE error"))
        with pytest.raises(Exception, match="BLE error"):
            await mgr.lock()
        assert mgr.is_locking is False
        assert mgr._transition_timeout_task is None

    async def test_internal_auto_lock_and_door_close_still_skip_when_locked(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            prevent_redundant_commands=False,
        )
        await mgr._auto_lock_callback(None)
        device.send_control_datapoint.assert_not_awaited()

        mgr.on_door_changed(True)
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
        mgr.on_door_changed(False)
        await asyncio.sleep(0)
        assert not mgr.pending.active
        device.send_control_datapoint.assert_not_awaited()


# ---------------------------------------------------------------------------
# TestAlwaysConsiderLockedInteraction (Option 2 + Option 1)
# ---------------------------------------------------------------------------


class TestAlwaysConsiderLockedInteraction:
    async def test_unlock_shows_unlocking_and_clears_on_door_open_or_dp47_echo(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=False,
            transition_timeout=60,
            prevent_redundant_commands=True,
            always_consider_locked=True,
            has_door_sensor=True,
        )
        mgr.on_door_changed(False)
        await mgr.unlock()
        device.send_control_datapoint.assert_awaited_once_with(6, True)
        assert mgr.is_unlocking is True
        assert mgr._transition_timeout_task is not None
        assert mgr.pending_action_source is None

        # Opening the self-latching door confirms unlatch and clears UNLOCKING
        mgr.on_door_changed(True)
        assert mgr.is_unlocking is False
        assert mgr._transition_timeout_task is None

        # Fresh DP47 echo also clears UNLOCKING when door hasn't opened yet
        mgr.on_door_changed(False)
        await mgr.unlock()
        assert mgr.is_unlocking is True
        mgr.on_coordinator_update(False, state_dp_updated=True)
        assert mgr.is_unlocking is False
        assert mgr._transition_timeout_task is None

    async def test_lock_still_skips_when_already_locked_and_prevent_true(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            prevent_redundant_commands=True,
            always_consider_locked=True,
        )
        await mgr.lock()
        device.send_control_datapoint.assert_not_awaited()

    async def test_lock_still_locks_when_raw_unlocked(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=False,
            prevent_redundant_commands=True,
            always_consider_locked=True,
        )
        await mgr.lock()
        device.send_control_datapoint.assert_awaited_once_with(46, True)
        assert mgr.is_locking is True


# ---------------------------------------------------------------------------
# TestDoorOpenAction (Option 3)
# ---------------------------------------------------------------------------


class TestDoorOpenAction:
    async def test_none_is_noop(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_NONE,
        )
        mgr.on_door_changed(False)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_not_awaited()

    async def test_startup_unknown_door_and_duplicate_open_do_not_trigger(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
        )
        # First call sets _door_state_known from False → True (startup / post-setup re-emit)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_not_awaited()

        # Duplicate True → True does not trigger either
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_not_awaited()

    async def test_immediate_unlocks_when_locked(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
        )
        mgr.on_door_changed(False)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_awaited_once_with(6, True)
        assert mgr.is_unlocking is True

    async def test_immediate_sends_single_unlock_when_state_unknown(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=None,
            has_door_sensor=True,
            unknown_state_action=UNKNOWN_STATE_ACTION_CONFIRM_LAST,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
        )
        mgr.on_door_changed(False)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_awaited_once_with(6, True)
        device.send_command_wait_state_echo.assert_not_awaited()
        assert mgr._resolution_task is None

    async def test_immediate_noop_when_unlocked_or_busy(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=False,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
        )
        mgr.on_door_changed(False)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_not_awaited()

        device.get_lock_state.return_value = True
        mgr.on_door_changed(False)
        mgr._transition_state = LockTransitionState.LOCKING
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_not_awaited()

    async def test_immediate_handles_ble_error_without_unhandled_task_error(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_IMMEDIATE,
        )
        device.send_control_datapoint = AsyncMock(side_effect=OSError("BLE down"))
        mgr.on_door_changed(False)
        mgr.on_door_changed(True)
        await asyncio.sleep(0)
        assert mgr._door_open_unlock_task is None

    async def test_delayed_unlocks_after_delay_for_locked_and_unknown(self) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        )
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.DOOR_OPEN_UNLOCK_DELAY_SECONDS",
            0.02,
        ):
            mgr.on_door_changed(False)
            mgr.on_door_changed(True)
            device.send_control_datapoint.assert_not_awaited()
            await asyncio.sleep(0.05)
        device.send_control_datapoint.assert_awaited_once_with(6, True)

        mgr2, _, dev2 = _make_manager(
            is_locked_return=None,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        )
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.DOOR_OPEN_UNLOCK_DELAY_SECONDS",
            0.02,
        ):
            mgr2.on_door_changed(False)
            mgr2.on_door_changed(True)
            await asyncio.sleep(0.05)
        dev2.send_control_datapoint.assert_awaited_once_with(6, True)

    async def test_delayed_cancels_on_door_close_dp47_unlock_and_cleanup(self) -> None:
        # 1. Door closes before delay expires
        mgr1, _, dev1 = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        )
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.DOOR_OPEN_UNLOCK_DELAY_SECONDS",
            0.05,
        ):
            mgr1.on_door_changed(False)
            mgr1.on_door_changed(True)
            assert mgr1._door_open_unlock_task is not None
            mgr1.on_door_changed(False)
            await asyncio.sleep(0.08)
        dev1.send_control_datapoint.assert_not_awaited()

        # 2. DP47=unlocked arrives before delay expires
        mgr2, _, dev2 = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        )
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.DOOR_OPEN_UNLOCK_DELAY_SECONDS",
            0.05,
        ):
            mgr2.on_door_changed(False)
            mgr2.on_door_changed(True)
            assert mgr2._door_open_unlock_task is not None
            mgr2.on_coordinator_update(False)
            await asyncio.sleep(0.08)
        dev2.send_control_datapoint.assert_not_awaited()

        # 3. cleanup() cancels pending task
        mgr3, _, dev3 = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            door_open_action=DOOR_OPEN_ACTION_UNLOCK_DELAYED,
        )
        with patch(
            "custom_components.gimdow_ble.gimdow_ble.lock_manager.DOOR_OPEN_UNLOCK_DELAY_SECONDS",
            0.05,
        ):
            mgr3.on_door_changed(False)
            mgr3.on_door_changed(True)
            assert mgr3._door_open_unlock_task is not None
            mgr3.cleanup()
            await asyncio.sleep(0.08)
        dev3.send_control_datapoint.assert_not_awaited()


# ---------------------------------------------------------------------------
# TestOnDemandAlwaysSends
# ---------------------------------------------------------------------------


class TestOnDemandAlwaysSends:
    """In on-demand mode, cached state may be stale: commands always send via
    the safe redundant path (Locking/Unlocking, soft timeout, no attribution leak)."""

    async def test_lock_sent_safely_even_when_shown_locked_and_prevent_true(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            transition_timeout=0.05,
            prevent_redundant_commands=True,
            on_demand=True,
        )
        mgr._attempt_timeout_recovery = MagicMock()
        await mgr.lock()
        device.send_control_datapoint.assert_awaited_once_with(46, True)
        assert mgr.is_locking is True
        assert mgr.pending_action_source is None
        await asyncio.sleep(0.1)
        assert mgr.is_locking is False
        assert mgr.is_timeout_unknown is False
        mgr._attempt_timeout_recovery.assert_not_called()

    async def test_unlock_sent_safely_even_when_shown_unlocked_and_prevent_true(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=False,
            transition_timeout=60,
            prevent_redundant_commands=True,
            on_demand=True,
        )
        await mgr.unlock()
        device.send_control_datapoint.assert_awaited_once_with(6, True)
        assert mgr.is_unlocking is True
        assert mgr._transition_timeout_task is not None
        assert mgr.pending_action_source is None
        mgr.on_coordinator_update(False, state_dp_updated=True)
        assert mgr.is_unlocking is False
        assert mgr._transition_timeout_task is None

    async def test_door_close_executes_pending_lock_in_on_demand_even_when_stale_locked(
        self,
    ) -> None:
        mgr, _, device = _make_manager(
            is_locked_return=True,
            has_door_sensor=True,
            transition_timeout=60,
            prevent_redundant_commands=True,
            on_demand=True,
        )
        mgr.on_door_changed(True)
        mgr._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
        mgr.on_door_changed(False)
        await asyncio.sleep(0)
        device.send_control_datapoint.assert_awaited_once_with(46, True)
        assert not mgr.pending.active
        assert mgr.is_locking is True
        assert mgr._awaiting_fresh_state_echo is True
        mgr.cleanup()

