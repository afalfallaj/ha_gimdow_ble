
# <img src="https://raw.githubusercontent.com/afalfallaj/ha_gimdow_ble/main/custom_components/gimdow_ble/brand/icon.png" alt="logo" width="64"/> Gimdow A1 Pro Max BLE

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]](LICENSE)

**The definitive, standalone Home Assistant integration for the Gimdow A1 Pro Max smart lock.**

Designed from the ground up for stability and speed, this custom component uses a lightweight, native asynchronous client. **100% Local Execution:** The Tuya cloud is ONLY used once during setup to extract your device keys (or completely bypassed using the manual method).

---

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Why choose this over generic Tuya integrations?](#why-choose-this-over-generic-tuya-integrations)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Setup](#setup)
- [Configuration](#configuration)
- [Entities](#entities)
- [Gimdow A1 Known Limitations](#gimdow-a1-known-limitations)
- [Contributing](#contributing)
- [Disclaimer](#disclaimer)

---

## Features

- **No Tuya Developer Account Required** — Extract your `local_key` manually and use the manual setup flow to bypass the Tuya Cloud developer portal completely.
- **Zero Dependency Bloat** — Uses a lightweight, native, async Tuya OpenAPI client with no heavy external SDKs.
- **Lock / Unlock** — full control from Home Assistant, automations, and voice assistants.
- **Real-time state** — lock position pushed over BLE; no polling.
- **Battery state** — enum sensor reporting `high`, `normal`, `low`, or `poweroff`.
- **Door sensor integration** — pair any `binary_sensor` for door-aware safety logic.
  - **Safety interlock**: prevents the bolt from extending while the door is open ("Jammed" state).
  - **Auto-lock on close**: if a lock command was blocked by an open door, the lock engages the moment the door shuts.
- **Virtual auto-lock** — configurable countdown timer that re-locks after unlock, with door-sensor awareness.
- **Unknown-state recovery** — three selectable strategies for recovering lock position after a BLE reconnect.
- **Battery-saver connection mode** — optional on-demand BLE connection instead of a permanently held link.
- **Bluetooth adapter pinning** — optionally pin connections, discovery callbacks, and reconnects to a specific adapter or ESPHome proxy.
- **Self-latching door & door-open unlock** — optional closed-door lock state mode for doors without exterior handles, plus automatic unlock when a door opens while locked or unknown.
- **Redundant command control** — prevents unnecessary duplicate motor commands by default, or allows repeat commands when lock state is out of sync.
- **Calibration buttons** — Sync Clock, Recalibrate, Unlock More, Keep Retracted, Add Force.
- **ESPHome Bluetooth proxy** compatible.

## Screenshots

| Device Overview | Configuration Options |
| :---: | :---: |
| ![Gimdow Lock Device Overview](docs/screenshots/device_overview.png) | ![Gimdow Lock Configuration Options](docs/screenshots/configuration_options.png) |

## Why choose this over generic Tuya integrations?

Unlike generic Tuya BLE integrations, this custom component is a specialized rewrite engineered specifically for the hardware quirks of the Gimdow A1 Pro Max:

- **Custom State Recovery:** Implements unique strategies (*Confirm Last*, *Force Lock Twice*) to bypass the Gimdow lock's failure to report its state upon reconnection.
- **Double-Command Handling:** Safely queues commands to prevent the lock from silently dropping concurrent Bluetooth packets.
- **Virtual Auto-Lock:** Adds logic that the physical hardware lacks, complete with door-sensor safety interlocks to prevent jamming.
- **Rock-Solid Stability:** Achieves incredible range and reliability when paired with an ESPHome Bluetooth Proxy placed near the door.

**Supported Devices:** Currently fully supports the **Gimdow A1 Pro Max** (Product ID: `rlyxv7pe`). Other Gimdow models that use the Tuya BLE protocol may work but are untested.

---

## Prerequisites

- Home Assistant **2025.8.0** or later.
- A Bluetooth adapter or [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) within range of the lock.
  - **Important for ESPHome users**: If you are using ESP supports BLE 5.you must force the Bluetooth stack to use BLE 4.2, as the lock hardware may reject BLE 5.0 connections (status 133 / Cmd Disallowed). Add this to your ESPHome YAML:
    ```yaml
        sdkconfig_options:
          # Explicitly enable BLE 4.2 support
          CONFIG_BT_BLE_42_FEATURES_SUPPORTED: "y"
          # Disable BLE 5.0 features (forces fallback to BLE 4.2 mode)
          CONFIG_BT_BLE_50_FEATURES_SUPPORTED: "n"
    ```
- **To get your device keys**, you can either use the official [Tuya IoT Platform](https://iot.tuya.com/) for automatic setup, OR extract them manually (see the Tuya Developer Account Bypass guide below).

---

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=afalfallaj&repository=ha_gimdow_ble&category=integration)

1. Click the button above, or add `https://github.com/afalfallaj/ha_gimdow_ble` as a custom HACS repository (type: Integration).
2. Search for **Gimdow A1 Pro Max BLE** and install it.
3. Restart Home Assistant.

### Manual

1. Download the [latest release](https://github.com/afalfallaj/ha_gimdow_ble/releases/latest).
2. Copy the `custom_components/gimdow_ble` folder into your `config/custom_components/` directory.
3. Restart Home Assistant.

---

## Setup

### 🚀 How to Bypass the Tuya IoT Developer Account (Get local_key easily)

> **Note:** This bypass method is **only used to extract your `local_key` and `UUID`**. It does not change how the integration works locally.

If you do not want to create a Tuya IoT Developer account to get your `local_key`, you can extract it using a third-party community tool:

1. Use a tool like the [`tinytuya` wizard](https://github.com/jasonacox/tinytuya) or [`tuya-uncover`](https://github.com/blakadder/tuya-uncover) to scan your devices using your standard Smart Life / Tuya App email and password.
2. Locate the `local_key`, `UUID`, and `device_id` for your Gimdow lock in the tool's output.
3. In Home Assistant, select **Manual Entry (Advanced)** during setup and paste your extracted keys.

### Adding the Integration

Go to **Settings → Devices & Services → Add Integration** and search for **Gimdow A1 Pro Max BLE**.

Two setup methods are available:

### Automatic (Tuya Cloud)

Recommended if you do not have your device keys.

1. Select **Login via Tuya Cloud**.
2. Fill in your Tuya IoT credentials (country, Access ID, Access Secret, username, password).
3. *(Optional)* Select a `binary_sensor` as the door contact for the lock.
4. Choose your device from the discovered list.

### Manual

Use this if you already have your UUID, local key, and device ID.

1. Select **Manual Entry (Advanced)**.
2. Choose the device MAC address from the discovered list.
3. Enter:
   - **UUID**
   - **Local Key**
   - **Device ID**
   - **Device Name** (optional label)

---

## Configuration

After setup, go to **Settings → Devices & Services → Gimdow A1 Pro Max BLE → Configure** to adjust options. Settings are grouped into three sections matching the Home Assistant UI:

### Configuration Summary

| Section | Option | Default | Requires Door Sensor | Summary |
|---------|--------|---------|----------------------|---------|
| **Connection** | **Connection mode** | Persistent | No | Keep Bluetooth open for instant manual updates, or use **On demand** to save battery. |
| **Connection** | **Bluetooth adapter** | Unset (auto) | No | Pin connections, discovery callbacks, and reconnects to a specific adapter or ESPHome proxy. |
| **Door & lock behavior** | **Door sensor** | Unset | — | `binary_sensor` contact entity used for open-door jam protection, virtual auto-lock, and door-open actions. |
| **Door & lock behavior** | **Action when door opens** | Do nothing (`none`) | **Yes** | Sends unlock immediately or after a `10` s delay when the door opens while `Locked` or `Unknown`. |
| **Door & lock behavior** | **Self-latching door** | Disabled | No *(recommended)* | Displays `Locked` when closed (or without a door sensor), `Unlocked` when open, and keeps `Unknown` unchanged. |
| **Door & lock behavior** | **Prevent redundant lock/unlock commands** | Enabled | No | Skips commands when already in the target state; ignored in **On demand** mode. |
| **State recovery & timing** | **Action when lock state is unknown** | Keep unknown (`double_on_action`) | No | How lock position is resolved after a reconnect or restart. |
| **State recovery & timing** | **State transition timeout** | `60` s (`0–300` s) | No | Seconds to wait for motor confirmation before marking state `Unknown` (`0` disables normal timeouts; unknown-state strategies keep a `60` s minimum). |
| **State recovery & timing** | **Auto-lock fallback delay** | `30` s (`5–300` s) | No | Fallback delay used by virtual auto-lock until the **Auto lock time** entity value is loaded. |

---

### 1. Connection

#### Connection Mode

How the integration uses the Bluetooth link to the lock.

| Mode | Behavior | Trade-off |
|------|----------|-----------|
| **Persistent** *(default)* | Keeps the link open, renewing the lock's 60 s session every 45 s, and reconnects after any drop. | Manual operations (key, knob, keypad) show up in HA immediately. The lock's radio stays active all the time, which uses more battery. |
| **On demand** | Connects only to send a command or for an hourly status refresh (battery, etc.), then closes the link after 30 s without traffic. Availability follows the lock's Bluetooth adverts instead of the link. | Saves battery. Each command takes ~1–3 s longer (connect + handshake first). Manual operations done while no link is up are never reported by the lock (not in adverts and not on the next connection), so lock/unlock commands are always sent even when the lock already appears to be in the target state (using a soft timeout so no-op echoes never trigger `Unknown`). |

Notes for **On demand** mode:
- **Double on Action** *(default)* is recommended as the Unknown State Strategy when using On demand mode.
- When a **Bluetooth adapter** is pinned, Home Assistant's underlying `async_track_unavailable` advert tracking is still global across scanners (if another scanner still hears the lock while the pinned adapter cannot, the lock can stay `available`).

#### Bluetooth Adapter

Select a specific Bluetooth adapter or ESPHome Bluetooth proxy to pin to this device. When configured, initial setup, live advertisement callbacks, and `bleak-retry-connector` reconnects stay restricted to the chosen scanner even if another adapter sees a stronger signal.

---

### 2. Door & Lock Behavior

#### Door Sensor

Attach or change the optional `binary_sensor` that represents the door contact. When set:

- The lock will refuse to bolt while the door is open (Jammed state).
- A pending lock intent is fulfilled automatically when the door closes.

#### Action When Door Opens

Default: **Do nothing** (requires a **Door sensor**). Automatically sends a BLE unlock command when the door opens while the lock reports **Locked** or **Unknown** — useful as a workaround for calibration edge cases or unknown state after reconnect:

- **Do nothing**: No automatic unlock on door open.
- **Unlock after 10 s delay**: Waits `10` seconds after the door opens while `Locked` or `Unknown` before sending unlock, automatically cancelling if the door closes or a manual-exit DP47 echo arrives first.
- **Unlock immediately**: Sends the BLE unlock command as soon as the door opens while `Locked` or `Unknown`.

#### Self-Latching Door (Locked When Closed)

Disabled by default. Designed for doors with a self-latching lock and no exterior handle:

- Reports **Locked** whenever the door is closed (or when no Door sensor is configured).
- Reports **Unlocked** while the door is open.
- Leaves **Unknown** unchanged until a live state is known.
- Ensures pressing **Unlock** always pulls the latch even when **Prevent redundant lock/unlock commands** is enabled, and clears the `Unlocking` transition immediately if the door opens.

#### Prevent Redundant Lock/Unlock Commands

Enabled by default. Skips sending a lock or unlock command when Home Assistant already believes the lock is in the requested state. *(On demand connection mode always sends lock/unlock commands regardless of this setting.)*

Disable this option if the lock position occasionally goes out of sync and you want repeat **Lock** / **Unlock** button presses to dispatch to the motor anyway. Repeat commands display `Locking` / `Unlocking` feedback while awaiting a fresh DP47 echo and use a soft timeout that returns cleanly without forcing `Unknown` or leaking attribution.

#### Virtual Auto-Lock

Automatically re-locks the door after a configurable delay following an unlock. **A door sensor must be configured** (Options → Door & lock behavior → Door sensor) for the auto-lock timer to function. Without a door sensor, the countdown will not start and a warning will appear in the HA notification panel.

| Door Sensor | Scenario | Behaviour |
|-------------|----------|-----------|
| **Required** | Not configured | Auto-lock timer is disabled. A persistent notification will alert you. |
| Enabled | Unlocked, door closed | Countdown starts; re-locks after the configured delay. |
| Enabled | Unlocked, door left open | Countdown runs. If the timer fires while the door is still open, lock enters **Jammed** state (open-door alert). Re-locks instantly when the door closes. |
| Enabled | Manually locked while open | Lock enters **Jammed** state. Re-locks instantly when the door closes. |
| Enabled | Lock state Unknown | Countdown still runs (Unknown is never a reason to skip it). When it expires, the lock acts per the [Unknown State Strategy](#unknown-state-strategy). |

The auto-lock delay is set via the **Auto lock time** number entity (`1–1800` s). If that value is not yet available at startup, **Auto-lock fallback delay** (`5–300` s, default `30` s) is used.

---

### 3. State Recovery & Timing

#### Unknown State Strategy

Determines how the integration recovers lock position after a BLE reconnect or restart, before the device reports its current state.

> **Why does state show Unknown after reconnect?**
> The lock's state datapoint (DP47) is only pushed when the motor physically moves. On every BLE
> reconnect the integration clears the stale pre-disconnect value and waits for a fresh reading.
> Manual physical operation of the lock while BLE is connected pushes DP47 immediately (~5–9 s)
> and is tracked correctly. The limitation is reconnect-only.

| Strategy | Trigger | Behaviour |
|----------|---------|-----------|
| **Double on Action** *(default)* | When a lock/unlock command is issued (or the auto-lock timer expires) while state is Unknown | Sends the requested command twice with a single echo wait. Use when you prefer not to touch the lock automatically on reconnect. |
| **Confirm Last** | Every BLE reconnect | Re-sends the last known state (locked or unlocked) twice, then waits for a single device acknowledgement. Worst-case ~22 s. If no prior state is recorded, stays Unknown until the device reports. |
| **Force Lock Twice** | Every BLE reconnect | Sends the lock command twice unconditionally, then waits for echo. Use only when the lock is never in a position where extending the bolt is unsafe. |

> **Confirm Last** and **Force Lock Twice** fire automatically on every reconnect.
> **Double on Action** fires only when you issue a lock or unlock command from HA while state is Unknown,
> or when the [Virtual Auto-Lock](#virtual-auto-lock) timer expires while state is Unknown.
> With the other two strategies an auto-lock that expires while state is Unknown sends nothing extra; their reconnect logic owns the resolution.

#### State Transition Timeout

Maximum time (seconds) the integration waits for a lock or unlock transition to be confirmed by the device before falling back to an Unknown state. Range: **0–300 s** (default: **60 s**). Set to **0** to disable normal transition timeouts (unknown-state recovery strategies still enforce a 60-second minimum echo timeout).

#### Auto-Lock Fallback Delay

Fallback delay (seconds) used by virtual auto-lock until the **Auto lock time** entity value has been loaded from device or restore state. Range: **5–300 s** (default: **30 s**).

---

## Entities

| Entity | Type | Description |
|--------|------|-------------|
| Lock | `lock` | Main lock control and state. |
| Battery State | `sensor` | Battery state: `high`, `medium`, `normal`, `low`, or `poweroff`. |
| Signal strength | `sensor` | BLE RSSI in dBm. |
| Door Sensor | `binary_sensor` | Mirrored state of the configured door contact sensor *(only created when Door Sensor is set)*. |
| Auto lock | `switch` | Enable or disable virtual auto-lock. |
| Auto lock time | `number` | Countdown delay for virtual auto-lock (`1–1800` s). |
| Lock Volume | `select` | Motor beep volume (`Mute`, `Normal`). |
| Door Handle Position | `select` | Bolt/handle orientation (`Right hand`, `Left hand`). |
| Sync clock | `button` | Synchronise the lock's internal clock with HA *(disabled by default)*. |
| Calibration: Recalibrate | `button` | Run mechanical calibration. |
| Calibration: Unlock more | `button` | Extend unlock travel for better clearance. |
| Calibration: Keep retracted | `button` | Hold the bolt fully retracted *(disabled by default)*. |
| Calibration: Add force | `button` | Increase motor torque for stiff installations. |

---

## Gimdow A1 Known Limitations

Based on Gimdow A1 Pro Max hardware-level constraints concluded from direct BLE testing, the following behaviors have been worked around in the integration:

**Lock state is unknown after every reconnect.**
The device only reports its position (DP47) when the motor physically moves; it never pushes the current state upon reconnection. Every time the BLE session re-establishes, the lock state remains unknown until the motor runs. The integration's reconnect strategies (Confirm Last, Force Lock Twice) resolve this limitation.

**Concurrent commands are silently dropped.**
If a second command arrives while the motor is running, the device ignores it. The integration handles this gracefully by waiting for confirmation before sending the next command.

**Lock position cannot be polled.**
There is no way to read the current bolt position on demand. The device only sends a position report when the motor completes a movement. Battery, signal, and other sensors can be refreshed on demand, but the lock state cannot.

---

## Contributing

Bug reports and pull requests are welcome on [GitHub](https://github.com/afalfallaj/ha_gimdow_ble/issues). Please include Home Assistant logs (with debug logging enabled for `custom_components.gimdow_ble`) when reporting connectivity issues.

To enable debug logging add to `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.gimdow_ble: debug
```

---

## Disclaimer

This is an **unofficial** community integration and is not affiliated with or endorsed by Gimdow or Tuya. It is provided "as is" without warranty of any kind.

*Inspired by early Tuya BLE research by @airy10 and @redphx, completely re-engineered specifically for Gimdow hardware constraints.*

<!-- Badges -->
[hacs-badge]: https://img.shields.io/badge/HACS-Custom-orange.svg
[hacs-url]: https://github.com/hacs/integration
[release-badge]: https://img.shields.io/github/v/release/afalfallaj/ha_gimdow_ble
[release-url]: https://github.com/afalfallaj/ha_gimdow_ble/releases
[license-badge]: https://img.shields.io/github/license/afalfallaj/ha_gimdow_ble
