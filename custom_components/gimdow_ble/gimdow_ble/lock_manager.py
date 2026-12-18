"""Gimdow BLE lock manager — lock state machine, auto-lock timer, and pending intent.

``GimdowBLELockManager`` owns all lock business logic. The HA ``GimdowBLELock``
entity is a thin delegate: it calls into this class for every lock/unlock
operation and reads properties back for HA state.

No direct HA entity code lives here. The only HA dependency is:
  - ``homeassistant.helpers.event.async_call_later`` (auto-lock timer)
  - ``homeassistant.components.persistent_notification`` (misconfiguration alerts)
  - ``homeassistant.core.HomeAssistant`` (for async task creation)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Callable

from homeassistant.components.persistent_notification import (
    async_create as pn_async_create,
    async_dismiss as pn_async_dismiss,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_call_later

from ..const import (
    ACTION_SOURCE_AUTO,
    ACTION_SOURCE_HA,
    DEFAULT_ALWAYS_CONSIDER_LOCKED,
    DEFAULT_DOOR_OPEN_ACTION,
    DEFAULT_PREVENT_REDUNDANT_COMMANDS,
    DOOR_OPEN_ACTION_NONE,
    DOOR_OPEN_ACTION_UNLOCK_DELAYED,
    DOOR_OPEN_UNLOCK_DELAY_SECONDS,
    UNKNOWN_STATE_ACTION_CONFIRM_LAST,
    UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION,
    UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE,
)

from .const import DP_AUTO_LOCK_TIME

if TYPE_CHECKING:
    from .device import GimdowBLEDevice

_LOGGER = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Blocked-reason model
# ---------------------------------------------------------------------------


class LockBlockedReason(Enum):
    """Why the lock cannot currently execute a lock command."""

    NONE = "none"
    DOOR_OPEN_PENDING = (
        "door_open_pending"  # HA asked to lock while door open → waiting
    )
    DOOR_OPEN_LOCKED = "door_open_locked"  # Lock engaged but door is physically open


class LockTransitionState(Enum):
    """Active lock/unlock transition state.

    Replaces three independent booleans (_is_locking, _is_unlocking,
    _is_timeout_unknown) with a single four-value FSM, eliminating the
    invalid combinations that the three-bool model allowed.
    """

    IDLE = "idle"
    LOCKING = "locking"
    UNLOCKING = "unlocking"
    TIMEOUT_UNKNOWN = "timeout_unknown"


@dataclass(frozen=True)
class LockManagerConfig:
    """Static + dynamic configuration for GimdowBLELockManager.

    All mapping IDs and static options are frozen at construction time.
    ``get_auto_lock`` is a callable because ``virtual_auto_lock`` is a live
    HA switch entity that can change at runtime.
    """

    unknown_state_action: str
    transition_timeout: int
    auto_lock_delay_fallback: int
    lock_dp_id: int
    unlock_dp_id: int
    state_dp_id: int
    lock_value: bool
    unlock_value: bool
    get_auto_lock: Callable[[], bool]
    has_door_sensor: bool = False
    prevent_redundant_commands: bool = DEFAULT_PREVENT_REDUNDANT_COMMANDS
    always_consider_locked: bool = DEFAULT_ALWAYS_CONSIDER_LOCKED
    door_open_action: str = DEFAULT_DOOR_OPEN_ACTION
    # On-demand connection mode: the known state can be stale (a manual
    # operation while no BLE link is up is never reported, not even on the next
    # connection), so commands are always sent via the safe redundant path.
    on_demand: bool = False


class PendingLockIntent:
    """Encapsulates a deferred lock request.

    Every state transition automatically calls ``on_state_change`` so the
    HA entity never has to call ``async_write_ha_state()`` manually after
    set/clear. ``async_write_ha_state`` is passed as ``on_state_change``.
    """

    def __init__(self, on_state_change: Callable[[], None]) -> None:
        self._reason: LockBlockedReason = LockBlockedReason.NONE
        self._on_state_change = on_state_change

    # --- Public interface ---------------------------------------------------

    @property
    def active(self) -> bool:
        return self._reason != LockBlockedReason.NONE

    @property
    def reason(self) -> LockBlockedReason:
        return self._reason

    def set(self, reason: LockBlockedReason) -> None:
        """Activate with reason and notify HA."""
        self._reason = reason
        self._on_state_change()

    def clear(self) -> None:
        """Clear and notify HA (no-op if already clear)."""
        if self.active:
            self._reason = LockBlockedReason.NONE
            self._on_state_change()

    def should_auto_execute(self, auto_lock_active: bool) -> bool:
        """True if the door-close callback must fire a manual lock.

        Returns False when auto-lock is on — auto-lock will handle it,
        preventing a race condition where both paths call async_lock().
        """
        return self.active and not auto_lock_active

    def __bool__(self) -> bool:
        return self.active

    def __repr__(self) -> str:
        return f"PendingLockIntent({self._reason.value})"


# ---------------------------------------------------------------------------
# Lock manager
# ---------------------------------------------------------------------------


class GimdowBLELockManager:
    """Manages the Gimdow BLE lock state machine.

    Responsibilities:
    - Execute lock / unlock commands (with unknown-state handling)
    - Manage auto-lock timer
    - Track pending lock intent and blocked reason
    - Coordinate door-sensor changes with lock decisions
    - Track attribution (changed_by)
    """

    def __init__(
        self,
        device: GimdowBLEDevice,
        hass: HomeAssistant,
        config: LockManagerConfig,
        on_state_change: Callable[[], None],
    ) -> None:
        self._device = device
        self._hass = hass
        self._config = config
        self._on_state_change = on_state_change

        self._transition_state: LockTransitionState = LockTransitionState.IDLE
        self._awaiting_fresh_state_echo: bool = False

        # Deferred lock intent
        self._pending = PendingLockIntent(on_state_change)

        # Auto-lock timer handle
        self._auto_lock_timer = None

        # Transition timeout handle
        self._transition_timeout_task: asyncio.Task | None = None

        # Door state mirror (updated by the HA entity via on_door_changed)
        self._is_door_open: bool = False
        self._door_state_known: bool = False

        # Attribution tracking
        self._pending_action_source: str | None = None

        # Background resolution task
        self._resolution_task: asyncio.Task | None = None

        # Task created when door closes with a pending lock intent
        self._door_close_lock_task: asyncio.Task | None = None

        # Task created when door opens while locked/unknown (Option 3)
        self._door_open_unlock_task: asyncio.Task | None = None

        # Last state HA had for this lock (updated on every coordinator update)
        self._last_known_state: bool | None = None

    # ------------------------------------------------------------------
    # Properties consumed by the HA entity
    # ------------------------------------------------------------------

    @property
    def is_locking(self) -> bool:
        return self._transition_state == LockTransitionState.LOCKING

    @property
    def is_unlocking(self) -> bool:
        return self._transition_state == LockTransitionState.UNLOCKING

    @property
    def is_timeout_unknown(self) -> bool:
        return self._transition_state == LockTransitionState.TIMEOUT_UNKNOWN

    @property
    def pending(self) -> PendingLockIntent:
        return self._pending

    @property
    def is_door_open(self) -> bool:
        return self._is_door_open

    @property
    def pending_action_source(self) -> str | None:
        return self._pending_action_source

    @property
    def auto_lock_timer_active(self) -> bool:
        return self._auto_lock_timer is not None

    @property
    def _resolution_active(self) -> bool:
        return bool(self._resolution_task and not self._resolution_task.done())

    def _lock_state(self) -> bool | None:
        """Lock state as the entity shows it: None while TIMEOUT_UNKNOWN.

        Auto-lock only. ``lock()``/``unlock()`` keep the raw DP47 read so a manual
        command during TIMEOUT_UNKNOWN doesn't cancel the recovery task.
        """
        if self._transition_state == LockTransitionState.TIMEOUT_UNKNOWN:
            return None
        return self._device.get_lock_state(self._config.state_dp_id)

    # ------------------------------------------------------------------
    # External event hooks (called by HA entity dispatchers)
    # ------------------------------------------------------------------

    def on_door_changed(self, is_open: bool) -> None:
        """Door sensor state changed."""
        was_known = self._door_state_known
        prev = self._is_door_open
        self._is_door_open = is_open
        self._door_state_known = True
        pn_async_dismiss(
            self._hass,
            f"gimdow_ble_autolock_no_sensor_{self._device.address}",
        )
        _LOGGER.debug(
            "[%s] Door: %s → %s. pending=%s auto_lock=%s",
            self._device.address,
            prev,
            is_open,
            self._pending,
            self._config.get_auto_lock(),
        )

        if not is_open:
            self._cancel_door_open_unlock()
            if self._pending.active:
                _LOGGER.debug(
                    "[%s] Door closed — pending lock intent active; issuing lock command.",
                    self._device.address,
                )
                is_locked = self._device.get_lock_state(self._config.state_dp_id)
                if is_locked and not self._config.on_demand:
                    # Already locked (e.g. manually locked while door was open);
                    # just clear pending — no motor command needed, no timeout to set.
                    self._pending.clear()
                    return
                # Set LOCKING before clearing PENDING so the UI shows "Locking" not "Unlocked"
                self._transition_state = LockTransitionState.LOCKING
                if is_locked:
                    self._awaiting_fresh_state_echo = True
                    self._start_transition_timeout(mark_unknown_on_timeout=False)
                else:
                    self._start_transition_timeout()
                self._pending.clear()
                self._door_close_lock_task = self._hass.async_create_task(
                    self.lock(), name="gimdow_door_close_lock"
                )
                # Skip auto-lock timer — the lock task above is already in flight.
                return
        elif was_known and not prev:
            if (
                self._awaiting_fresh_state_echo
                and self._transition_state == LockTransitionState.UNLOCKING
            ):
                # Redundant unlock (e.g. pulling a self-latching door) where
                # opening the door confirms the unlatch immediately.
                self._transition_state = LockTransitionState.IDLE
                self._awaiting_fresh_state_echo = False
                self._cancel_transition_timeout()
            self._maybe_schedule_door_open_unlock()

        # When the door opens, start_auto_lock_timer() is called so that if the timer
        # fires while the door is still open, lock() sets DOOR_OPEN_PENDING and the
        # bolt fires the instant the door closes. The timer is also restarted on
        # door-close (below path), so the net UX effect is: auto-lock countdown
        # runs from the last door-close event. This is intentional — do not remove.
        self.start_auto_lock_timer()

    def on_auto_lock_setting_changed(self) -> None:
        """Virtual auto-lock switch toggled."""
        _LOGGER.debug(
            "[%s] Auto-lock setting changed: %s",
            self._device.address,
            self._config.get_auto_lock(),
        )
        self.start_auto_lock_timer()

    def on_auto_lock_time_changed(self) -> None:
        """Auto-lock delay (DP 36) changed."""
        _LOGGER.debug("[%s] Auto-lock delay changed.", self._device.address)
        self.start_auto_lock_timer()

    def on_connected(self) -> None:
        """Reset transition state on BLE reconnect, then auto-start if configured."""
        _LOGGER.debug(
            "[%s] on_connected: clearing transition state.", self._device.address
        )
        # Skip reset if a resolution task is already running (e.g. double-fire when
        # both the BLE callback and the coordinator grace-expiry path call on_connected).
        if not self._resolution_active:
            self._transition_state = LockTransitionState.IDLE
            self._awaiting_fresh_state_echo = False
            self._cancel_transition_timeout()

        action = self._config.unknown_state_action

        if action == UNKNOWN_STATE_ACTION_CONFIRM_LAST:
            if self._last_known_state is None:
                _LOGGER.debug(
                    "[%s] confirm_last: no prior state known — staying unknown.",
                    self._device.address,
                )
                return
            _LOGGER.warning(
                "[%s] on_connected: confirm_last → confirming last known state=%s.",
                self._device.address,
                "LOCK" if self._last_known_state else "UNLOCK",
            )
            if not self._resolution_active:
                self._resolution_task = self._hass.async_create_task(
                    self._double_command_to_state(self._last_known_state),
                    name="gimdow_confirm_last_resolution",
                )

        elif action == UNKNOWN_STATE_ACTION_FORCE_LOCK_TWICE:
            if self._last_known_state is None:
                _LOGGER.debug(
                    "[%s] force_lock_twice: no prior state — skipping first-boot lock.",
                    self._device.address,
                )
                return
            _LOGGER.warning(
                "[%s] on_connected: force_lock_twice → locking twice.",
                self._device.address,
            )
            if not self._resolution_active:
                self._resolution_task = self._hass.async_create_task(
                    self._double_command_to_state(True),
                    name="gimdow_force_lock_twice_resolution",
                )

    def on_coordinator_update(
        self, is_locked: bool | None, *, state_dp_updated: bool = True
    ) -> None:
        """Called by the HA entity after every coordinator update.

        Only clear the transition flag whose *target* state has been reached:
        - is_locked=False  → unlock completed, clear _is_unlocking
        - is_locked=True   → lock completed,   clear _is_locking

        The opposite flag (e.g. _is_locking while still unlocked) is left
        alone so the UI keeps showing "locking" until the device confirms
        or the transition timeout fires.
        """
        if is_locked is False:
            self._cancel_door_open_unlock()

        if is_locked is not None:
            self._last_known_state = is_locked
            can_clear_transition = (
                not self._awaiting_fresh_state_echo or state_dp_updated
            )
            target_reached = (
                can_clear_transition
                and (
                    (
                        is_locked is False
                        and self._transition_state == LockTransitionState.UNLOCKING
                    )
                    or (
                        is_locked is True
                        and self._transition_state == LockTransitionState.LOCKING
                    )
                )
                or self._transition_state == LockTransitionState.TIMEOUT_UNKNOWN
            )
            if target_reached:
                self._transition_state = LockTransitionState.IDLE
                self._awaiting_fresh_state_echo = False
                self._cancel_transition_timeout()

        # Safety net: if unlocked with no timer and auto-lock is on, restart timer
        if (
            self._config.get_auto_lock()
            and is_locked is False
            and not self._is_door_open
            and self._auto_lock_timer is None
        ):
            _LOGGER.debug(
                "[%s] Coordinator: unlocked without timer → restarting.",
                self._device.address,
            )
            self.start_auto_lock_timer()

    def update_attribution(
        self, current_is_locked: bool | None, last_is_locked: bool | None
    ) -> tuple[bool, str | None]:
        """Return (True, changed_by) when a state transition occurs, else (False, None)."""
        if current_is_locked is None:
            return False, None
        if (
            last_is_locked is None
            and current_is_locked is True
            and self._pending_action_source == ACTION_SOURCE_AUTO
        ):
            # Auto-lock resolved an unknown state to locked. Consume the source so
            # it can't leak onto the next (e.g. manual) transition.
            self._pending_action_source = None
            return True, "Auto Lock"
        if last_is_locked is not None and current_is_locked != last_is_locked:
            if self._pending_action_source == ACTION_SOURCE_AUTO:
                changed_by: str | None = "Auto Lock"
            elif self._pending_action_source == ACTION_SOURCE_HA:
                changed_by = None
            else:
                changed_by = "Manual"
            _LOGGER.debug(
                "[%s] Attribution: %s → %s. source=%s. changed_by=%s",
                self._device.address,
                last_is_locked,
                current_is_locked,
                self._pending_action_source,
                changed_by,
            )
            self._pending_action_source = None
            return True, changed_by
        return False, None  # no transition

    # ------------------------------------------------------------------
    # Main lock / unlock operations
    # ------------------------------------------------------------------

    async def lock(self) -> None:
        """Execute a lock command through the full state machine."""
        is_locked = self._device.get_lock_state(self._config.state_dp_id)

        _LOGGER.debug(
            "[%s] lock() called. is_locked=%s door_open=%s auto_lock=%s pending=%s",
            self._device.address,
            is_locked,
            self._is_door_open,
            self._config.get_auto_lock(),
            self._pending,
        )

        # --- Already locked ---
        already_locked = is_locked is True
        allow_redundant_lock = (
            not self._config.prevent_redundant_commands or self._config.on_demand
        )
        if already_locked and not allow_redundant_lock:
            _LOGGER.debug(
                "[%s] Already locked — no command sent.", self._device.address
            )
            return

        # --- Unknown state ---
        if is_locked is None:
            await self._handle_unknown_state(
                target_lock=True,
                user_initiated=(self._pending_action_source != ACTION_SOURCE_AUTO),
            )
            return

        # --- Door open (or door sensor configured but state not yet received) ---
        if self._config.has_door_sensor and (
            not self._door_state_known or self._is_door_open
        ):
            _LOGGER.debug(
                "[%s] Door open → setting pending lock intent.",
                self._device.address,
            )
            self._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
            return

        # Cancel the auto-lock timer only now that we're definitely sending a command.
        # Cancelling before the door-open check would lose the timer on blocked calls.
        self.stop_auto_lock_timer()

        # --- Redundant lock (prevent_redundant_commands=False) ---
        self._pending.clear()
        if already_locked:
            _LOGGER.debug(
                "[%s] Already locked — sending redundant lock command.",
                self._device.address,
            )
            if self._transition_state != LockTransitionState.TIMEOUT_UNKNOWN:
                self._transition_state = LockTransitionState.LOCKING
                self._awaiting_fresh_state_echo = True
                self._start_transition_timeout(mark_unknown_on_timeout=False)
                self._on_state_change()
            try:
                await self._device.send_control_datapoint(
                    self._config.lock_dp_id, self._config.lock_value
                )
            except Exception as e:
                _LOGGER.error("[%s] redundant lock() failed: %s", self._device.address, e)
                if self._awaiting_fresh_state_echo:
                    self._transition_state = LockTransitionState.IDLE
                    self._awaiting_fresh_state_echo = False
                    self._cancel_transition_timeout()
                    self._on_state_change()
                raise
            return

        # --- Normal lock ---
        if self._transition_state != LockTransitionState.LOCKING:
            self._transition_state = LockTransitionState.LOCKING
            self._start_transition_timeout()
            self._on_state_change()
        try:
            dp = await self._device.send_control_datapoint(
                self._config.lock_dp_id, self._config.lock_value
            )
            if dp and self._pending_action_source != ACTION_SOURCE_AUTO:
                self._pending_action_source = ACTION_SOURCE_HA
        except Exception as e:
            _LOGGER.error(
                "[%s] lock() failed: %s. pending=%s locking=%s door=%s",
                self._device.address,
                e,
                self._pending,
                self.is_locking,
                self._is_door_open,
            )
            self._transition_state = LockTransitionState.IDLE
            self._cancel_transition_timeout()
            self._pending_action_source = None
            self._on_state_change()
            raise

    async def unlock(self) -> None:
        """Execute an unlock command."""
        is_locked = self._device.get_lock_state(self._config.state_dp_id)

        _LOGGER.debug(
            "[%s] unlock() called. is_locked=%s pending=%s",
            self._device.address,
            is_locked,
            self._pending,
        )

        # Clear any pending lock intent (e.g. door-open-blocked lock request).
        if self._pending:
            _LOGGER.debug("[%s] Unlock clears pending intent.", self._device.address)
            self._pending.clear()

        # --- Unknown state ---
        if is_locked is None:
            await self._handle_unknown_state(target_lock=False, user_initiated=True)
            return

        # --- Already unlocked ---
        already_unlocked = is_locked is False
        allow_redundant_unlock = (
            not self._config.prevent_redundant_commands
            or self._config.always_consider_locked
            or self._config.on_demand
        )
        if already_unlocked and not allow_redundant_unlock:
            _LOGGER.debug(
                "[%s] Already unlocked — no command sent.", self._device.address
            )
            return

        if already_unlocked:
            _LOGGER.debug(
                "[%s] Already unlocked — sending redundant unlock command.",
                self._device.address,
            )
            if self._transition_state != LockTransitionState.TIMEOUT_UNKNOWN:
                self._transition_state = LockTransitionState.UNLOCKING
                self._awaiting_fresh_state_echo = True
                self._start_transition_timeout(mark_unknown_on_timeout=False)
                self._on_state_change()
            try:
                dp = await self._device.send_control_datapoint(
                    self._config.unlock_dp_id, self._config.unlock_value
                )
                if dp:
                    self.start_auto_lock_timer()
            except Exception as e:
                _LOGGER.error(
                    "[%s] redundant unlock() failed: %s", self._device.address, e
                )
                if self._awaiting_fresh_state_echo:
                    self._transition_state = LockTransitionState.IDLE
                    self._awaiting_fresh_state_echo = False
                    self._cancel_transition_timeout()
                    self._on_state_change()
                raise
            return

        # --- Normal unlock ---
        self._transition_state = LockTransitionState.UNLOCKING
        self._start_transition_timeout()
        self._on_state_change()
        try:
            dp = await self._device.send_control_datapoint(
                self._config.unlock_dp_id, self._config.unlock_value
            )
            if dp:
                self._pending_action_source = ACTION_SOURCE_HA
                self.start_auto_lock_timer()
        except Exception as e:
            _LOGGER.error(
                "[%s] unlock() failed: %s. unlocking=%s",
                self._device.address,
                e,
                self.is_unlocking,
            )
            self._transition_state = LockTransitionState.IDLE
            self._cancel_transition_timeout()
            self._pending_action_source = None
            self._on_state_change()
            raise

    # ------------------------------------------------------------------
    # Unknown state handling
    # ------------------------------------------------------------------

    async def _handle_unknown_state(
        self, target_lock: bool, user_initiated: bool = False
    ) -> None:
        if self._resolution_active:
            if user_initiated:
                _LOGGER.warning(
                    "[%s] Unknown-state resolution already in progress — cancelling previous resolution for user %s command.",
                    self._device.address,
                    "LOCK" if target_lock else "UNLOCK",
                )
                if self._resolution_task and not self._resolution_task.done():
                    old_task = self._resolution_task
                    self._resolution_task = None
                    old_task.cancel()
                    await asyncio.gather(old_task, return_exceptions=True)
            else:
                _LOGGER.debug(
                    "[%s] Unknown-state task already in progress. Ignoring.",
                    self._device.address,
                )
                self._drop_auto_action_source()
                return

        action = self._config.unknown_state_action

        # An explicit lock request (door-close pending) must never be silently
        # dropped, regardless of strategy. The double-command covers both starting
        # states and will re-set DOOR_OPEN_PENDING if the door is still open.
        # Auto-lock is deliberately NOT explicit: it follows the configured strategy
        # like any other command (see AGENTS.md "Auto-Lock & Unknown State").
        is_explicit_lock = target_lock and self._pending.active

        if action == UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION or is_explicit_lock:
            _LOGGER.warning(
                "[%s] State=Unknown → double-command to %s (action=%s explicit=%s).",
                self._device.address,
                "LOCK" if target_lock else "UNLOCK",
                action,
                is_explicit_lock,
            )
            self._resolution_task = self._hass.async_create_task(
                self._double_command_to_state(target_lock),
                name="gimdow_double_on_action_resolution",
            )
        else:
            _LOGGER.debug(
                "[%s] %s — ignoring command in unknown state (reconnect resolution handles it).",
                self._device.address,
                action,
            )
            self._drop_auto_action_source()

    def _drop_auto_action_source(self) -> None:
        """Forget an AUTO source whose command was never dispatched.

        Otherwise it would leak onto the next real transition and mislabel a
        manual operation as "Auto Lock".
        """
        if self._pending_action_source == ACTION_SOURCE_AUTO:
            self._pending_action_source = None

    async def _double_command_to_state(self, target_lock: bool) -> None:
        """Drive the lock to target_lock by always running exactly two motor cycles.

        The Gimdow device can push a false-positive DP47 echo after the first cycle.
        Waiting for that echo confirms the first motor operation completed, then the
        second command is always sent regardless of reported state — eliminating any
        chance the first echo was a false positive.

        Flow:
          attempt 1: send → wait DP47 echo (confirms first motor cycle ran)
            → echo (any state) → proceed to attempt 2
            → no echo (timeout) → proceed to attempt 2
          attempt 2: send → wait DP47 echo
            → echo → done (success)
            → no echo → TIMEOUT_UNKNOWN
        """
        if target_lock and self._is_door_open:
            _LOGGER.warning(
                "[%s] double_command_to_state: door open + target=LOCK → setting pending.",
                self._device.address,
            )
            self._pending.set(LockBlockedReason.DOOR_OPEN_PENDING)
            return

        self.stop_auto_lock_timer()

        dp_id = self._config.lock_dp_id if target_lock else self._config.unlock_dp_id
        value = self._config.lock_value if target_lock else self._config.unlock_value
        timeout = (
            float(self._config.transition_timeout)
            if self._config.transition_timeout
            else 60.0
        )
        max_total_time = timeout * 2.0 + (min(timeout, 10.0) if timeout > 0 else 30.0)

        self._transition_state = (
            LockTransitionState.LOCKING
            if target_lock
            else LockTransitionState.UNLOCKING
        )
        self._on_state_change()

        try:
            async with asyncio.timeout(max_total_time):
                for attempt in range(1, 3):
                    _LOGGER.debug(
                        "[%s] double_command: attempt %d of 2 (target=%s).",
                        self._device.address,
                        attempt,
                        "LOCK" if target_lock else "UNLOCK",
                    )
                    echo = await self._device.send_command_wait_state_echo(
                        dp_id, value, self._config.state_dp_id, timeout=timeout
                    )
                    if echo:
                        current = self._device.get_lock_state(self._config.state_dp_id)
                        _LOGGER.debug(
                            "[%s] double_command: attempt %d echo received, state=%s (want %s).",
                            self._device.address,
                            attempt,
                            current,
                            target_lock,
                        )
                        if attempt == 2:
                            if not target_lock:
                                self.start_auto_lock_timer()
                            return
                        # Attempt 1 echo received — first motor cycle confirmed.
                        # Always proceed to attempt 2 regardless of reported state.
                    else:
                        _LOGGER.debug(
                            "[%s] double_command: attempt %d — no DP47 echo within %ss.",
                            self._device.address,
                            attempt,
                            timeout,
                        )

                _LOGGER.warning(
                    "[%s] double_command: no DP47 echo after 2 attempts — marking timeout unknown.",
                    self._device.address,
                )
                self._transition_state = LockTransitionState.TIMEOUT_UNKNOWN

        except TimeoutError:
            _LOGGER.warning(
                "[%s] double_command overall timeout after %.1fs — marking timeout unknown.",
                self._device.address,
                max_total_time,
            )
            self._transition_state = LockTransitionState.TIMEOUT_UNKNOWN
        except asyncio.CancelledError:
            _LOGGER.debug("[%s] double_command task cancelled.", self._device.address)
            raise
        except Exception as e:
            _LOGGER.error("[%s] double_command failed: %s", self._device.address, e)
        finally:
            # Preserve TIMEOUT_UNKNOWN so the HA entity can report it;
            # clear any other in-progress transition state.
            if self._transition_state != LockTransitionState.TIMEOUT_UNKNOWN:
                self._transition_state = LockTransitionState.IDLE
            self._on_state_change()

    # ------------------------------------------------------------------
    # Auto-lock timer
    # ------------------------------------------------------------------

    def start_auto_lock_timer(self) -> None:
        """Start or restart the auto-lock countdown if conditions are met."""
        self.stop_auto_lock_timer()

        if not self._door_state_known:
            if self._config.get_auto_lock():
                _LOGGER.warning(
                    "[%s] Auto-lock is enabled but no door sensor is configured — "
                    "the auto-lock timer will not start. Add a door sensor in the "
                    "integration options to enable this feature.",
                    self._device.address,
                )
                pn_async_create(
                    self._hass,
                    message=(
                        f"Auto-lock is enabled for the Gimdow lock at "
                        f"{self._device.address} but no door sensor is configured. "
                        "The auto-lock timer will not start until a door sensor is "
                        "added in the integration options (Settings → Devices & "
                        "Services → Gimdow BLE → Configure)."
                    ),
                    title="Gimdow Auto-Lock Misconfigured",
                    notification_id=f"gimdow_ble_autolock_no_sensor_{self._device.address}",
                )
            else:
                _LOGGER.debug(
                    "[%s] Auto-lock: door state unknown — timer not started.",
                    self._device.address,
                )
            return

        is_locked = self._lock_state()
        _LOGGER.debug(
            "[%s] Auto-lock eval: enabled=%s door_open=%s is_locked=%s",
            self._device.address,
            self._config.get_auto_lock(),
            self._is_door_open,
            is_locked,
        )

        if not self._config.get_auto_lock():
            return
        # Unknown state (is_locked is None) is deliberately not a barrier: when the
        # timer fires, the configured unknown-state strategy decides what happens.
        if is_locked:
            _LOGGER.debug(
                "[%s] Auto-lock: already locked — timer not started.",
                self._device.address,
            )
            return
        if self._transition_state == LockTransitionState.LOCKING:
            _LOGGER.debug(
                "[%s] Auto-lock: transition in progress (%s) — timer not started.",
                self._device.address,
                self._transition_state.value,
            )
            return

        delay = self._config.auto_lock_delay_fallback
        dp_auto_lock_time = self._device.datapoints[DP_AUTO_LOCK_TIME]
        if dp_auto_lock_time and dp_auto_lock_time.value:
            delay = int(dp_auto_lock_time.value)
        else:
            _LOGGER.debug(
                "[%s] Auto-lock: DP%s absent or zero — using fallback delay of %ss.",
                self._device.address,
                DP_AUTO_LOCK_TIME,
                delay,
            )

        _LOGGER.debug(
            "[%s] Auto-lock: starting timer for %ss.", self._device.address, delay
        )
        self._auto_lock_timer = async_call_later(
            self._hass, delay, self._auto_lock_callback
        )

    def stop_auto_lock_timer(self) -> None:
        """Cancel any running auto-lock timer."""
        if self._auto_lock_timer:
            self._auto_lock_timer()
            self._auto_lock_timer = None
            _LOGGER.debug("[%s] Auto-lock: timer cancelled.", self._device.address)

    async def _auto_lock_callback(self, _now) -> None:
        """Fired when the auto-lock timer expires."""
        self._auto_lock_timer = None
        is_locked = self._lock_state()
        if is_locked:
            _LOGGER.debug(
                "[%s] Auto-lock: already locked — skipping.", self._device.address
            )
            return
        _LOGGER.debug("[%s] Auto-lock: timer expired → locking.", self._device.address)
        self._pending_action_source = ACTION_SOURCE_AUTO
        if is_locked is None:
            # Unknown (reconnect or timed-out transition): hand straight to the
            # configured strategy. lock() is bypassed because it reads the raw,
            # possibly stale DP47 and would skip or mis-route a TIMEOUT_UNKNOWN.
            await self._handle_unknown_state(target_lock=True, user_initiated=False)
            return
        await self.lock()

    def arm_auto_lock_if_idle(self) -> None:
        """Arm the auto-lock timer unless one is already running.

        Called by the HA entity on the coordinator's disconnected→connected flip
        (startup / reconnect after DP47 was cleared). Deliberately not part of
        ``on_connected()``: that also runs on every BLE handshake and would re-arm
        a failed double-command each time. Skipped while the door state is unknown
        so startup doesn't raise the "no door sensor" notification.
        """
        if self._auto_lock_timer is None and self._door_state_known:
            self.start_auto_lock_timer()

    # ------------------------------------------------------------------
    # Transition Timeout Timer
    # ------------------------------------------------------------------

    def _start_transition_timeout(
        self, *, mark_unknown_on_timeout: bool = True
    ) -> None:
        self._cancel_transition_timeout()
        timeout = self._config.transition_timeout
        if not mark_unknown_on_timeout:
            timeout = timeout if timeout > 0 else 20
        elif timeout <= 0:
            return

        async def _timeout_task():
            await asyncio.sleep(timeout)
            if mark_unknown_on_timeout:
                _LOGGER.warning(
                    "[%s] Transition timeout reached. Marking state as Unknown.",
                    self._device.address,
                )
                self._transition_state = LockTransitionState.TIMEOUT_UNKNOWN
                self._on_state_change()
                self._attempt_timeout_recovery()
            else:
                _LOGGER.debug(
                    "[%s] Redundant transition timeout reached; returning to idle.",
                    self._device.address,
                )
                self._transition_state = LockTransitionState.IDLE
                self._awaiting_fresh_state_echo = False
                self._on_state_change()

        self._transition_timeout_task = self._hass.async_create_task(
            _timeout_task(), name="gimdow_transition_timeout"
        )

    def _attempt_timeout_recovery(self) -> None:
        """Attempt in-session recovery after entering TIMEOUT_UNKNOWN.

        DP47 is push-only and won't arrive from a status poll, so a scheduled
        status update cannot resolve the unknown state.  Instead, re-run the
        same strategy logic used in on_connected so the lock can self-heal
        while still connected.  double_on_action intentionally stays unknown.
        """
        action = self._config.unknown_state_action
        if action == UNKNOWN_STATE_ACTION_DOUBLE_ON_ACTION:
            return
        if self._last_known_state is None:
            return
        if self._resolution_active:
            return
        target = (
            self._last_known_state
            if action == UNKNOWN_STATE_ACTION_CONFIRM_LAST
            else True  # force_lock_twice
        )
        _LOGGER.warning(
            "[%s] TIMEOUT_UNKNOWN recovery: running %s → %s.",
            self._device.address,
            action,
            "LOCK" if target else "UNLOCK",
        )
        self._resolution_task = self._hass.async_create_task(
            self._double_command_to_state(target),
            name="gimdow_timeout_recovery_resolution",
        )

    def _cancel_transition_timeout(self) -> None:
        if self._transition_timeout_task:
            self._transition_timeout_task.cancel()
            self._transition_timeout_task = None

    def _maybe_schedule_door_open_unlock(self) -> None:
        """Schedule an unlock when the door opens while locked or unknown."""
        if (
            not self._config.has_door_sensor
            or self._config.door_open_action == DOOR_OPEN_ACTION_NONE
        ):
            return
        if (
            self._transition_state != LockTransitionState.IDLE
            or self._resolution_active
        ):
            return
        if self._lock_state() is False:
            return

        self._cancel_door_open_unlock()
        delay = (
            DOOR_OPEN_UNLOCK_DELAY_SECONDS
            if self._config.door_open_action == DOOR_OPEN_ACTION_UNLOCK_DELAYED
            else 0
        )
        self._door_open_unlock_task = self._hass.async_create_task(
            self._run_door_open_unlock(delay),
            name="gimdow_door_open_unlock",
        )

    async def _run_door_open_unlock(self, delay: float) -> None:
        """Execute door-open unlock after optional delay if conditions still hold."""
        current_task = asyncio.current_task()
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            if (
                not self._is_door_open
                or self._transition_state != LockTransitionState.IDLE
                or self._resolution_active
            ):
                return
            raw_locked = self._lock_state()
            if raw_locked is False:
                return
            if raw_locked is True:
                _LOGGER.debug(
                    "[%s] Door open while locked → issuing unlock.",
                    self._device.address,
                )
                await self.unlock()
            else:
                _LOGGER.debug(
                    "[%s] Door open while state unknown → sending single unlock command.",
                    self._device.address,
                )
                await self._device.send_control_datapoint(
                    self._config.unlock_dp_id, self._config.unlock_value
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _LOGGER.warning(
                "[%s] Door-open unlock failed: %s", self._device.address, e
            )
        finally:
            if self._door_open_unlock_task is current_task:
                self._door_open_unlock_task = None

    def _cancel_door_open_unlock(self) -> None:
        """Cancel any pending door-open unlock task."""
        if (
            self._door_open_unlock_task
            and not self._door_open_unlock_task.done()
        ):
            self._door_open_unlock_task.cancel()
        self._door_open_unlock_task = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def cleanup(self) -> None:
        """Cancel all background tasks. Call from async_will_remove_from_hass."""
        self.stop_auto_lock_timer()
        self._cancel_transition_timeout()
        self._cancel_door_open_unlock()
        if self._resolution_active:
            self._resolution_task.cancel()
            self._resolution_task = None
        if self._door_close_lock_task and not self._door_close_lock_task.done():
            self._door_close_lock_task.cancel()
            self._door_close_lock_task = None
