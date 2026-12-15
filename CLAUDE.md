# CLAUDE.md — keycon (piano → Nintendo Switch 2 controller)

> Context file for Claude Code. Read this fully before making changes.
> Owner: Anand. Background: experienced software engineer (web/backend, distributed
> systems), **new to embedded/hardware**. Prefers mechanism-level explanations.
> When explaining hardware/BLE concepts, map them to software analogies.

---

## 1. What this project is

Play a **Nintendo Switch 2** using a **Casio CGP-700 digital piano** as the controller.

An **ESP32-S3** board emulates a genuine **Nintendo Switch 2 Pro Controller** over
Bluetooth Low Energy, using the open-source `espp/switch2_pro` component. A Python
script on a **Mac** reads MIDI from the piano and forwards button/stick state to the
ESP32 over USB serial. The Switch believes it is talking to a real Pro Controller.

```
Casio CGP-700 ──USB-B→C (MIDI)──> MacBook (piano_bridge.py)
                                      │ USB-C→C, serial, 11-byte packets
                                      ▼
                                 ESP32-S3 (firmware, espp switch2_pro)
                                      ~ BLE (wireless, 5 ms interval) ~
                                      ▼
                                 Nintendo Switch 2
```

Why the ESP32 is required: macOS owns its Bluetooth **host** stack; apps (CoreBluetooth)
cannot set custom manufacturer advertising data, fixed GATT handles, skip SMP / inject an
LTK, or accept a 5 ms connection interval. On the ESP32 the BLE host (NimBLE) is compiled
into our firmware, so espp can do all of this.

## 2. Current status

- [x] Research done; approach chosen (Mac bridge + ESP32-S3 + espp).
- [x] Hardware ordered: Hosyond 3-pack ESP32-S3-DevKitC-1 clones (ESP32-S3-WROOM-1, **N16R8**, dual USB-C).
- [x] USB-C↔USB-C cable verified to carry data.
- [x] Casio connected to the Mac over USB; shows up as MIDI input `CASIO USB-MIDI`.
- [x] First drafts written: `bridge/piano_bridge.py`, `firmware/main/main.cpp`.
      **main.cpp has not been run on hardware yet.** It passed a syntax check against
      stub headers only; it has not been compiled against real espp/ESP-IDF.
- [x] Piano → Mac half verified with real key presses (`piano_bridge.py --dry-run`, 2026-12-15).
      Serial output to the ESP32, the damper pedal and the face-button keys (C5 and up) are still untested.
- [x] `ps5_bridge.py` written (DualSense over USB → same packets); tested with a simulated
      controller only, not yet with a real DualSense.
- [ ] Install ESP-IDF ≥ v6.1, flash espp's stock example, pair with Switch 2.
- [ ] Swap in our main.cpp, run bridge, play.

Update this section as milestones complete.

## 3. Hardware

| Item | Details |
|---|---|
| MCU board | ESP32-S3-DevKitC-1 clone, WROOM-1 module, N16R8 (16 MB flash, 8 MB PSRAM). Two USB-C ports: **"USB"** (native USB-Serial-JTAG) and **"UART"/"COM"** (USB-to-UART bridge → UART0). BOOT button = GPIO0. |
| Piano | Casio **CGP-700**. Rear USB-B port ("USB to Host"), class-compliant USB-MIDI (no driver on macOS). Sends `note_on`/`note_off`; damper pedal = **CC 64**. No pitch/mod wheel. 88 keys. |
| Host | MacBook (USB-C only; Belkin USB-C→USB-A adapter available). |
| Console | Nintendo Switch 2. |

**Why ESP32-S3 specifically:** the console drives the BLE link at a **5 ms** connection
interval (below the 7.5 ms Bluetooth spec minimum). ESP-IDF ≥ v6.1's
`CONFIG_BT_CTRL_BLE_MIN_CONN_INTERVAL_ENABLE` (default on) lets the S3 accept it.
ESP32-C6/C61/C2/H2 can pair but lose input once the console switches to 5 ms. Do not
suggest other chips.

**USB ports during development:**
- espp's `sdkconfig.defaults` sets `CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y` → **logs go to
  the native "USB" port** (use for `idf.py flash monitor`).
- Our firmware reads piano packets on **UART0 = the "UART"/"COM" port**.
- So during dev, two cables to the board (plus one for the Casio): a USB-C hub may be needed.
  The final setup only needs the UART/COM cable (logs optional).

## 4. Repository layout (target)

```
keycon/
├── CLAUDE.md                 ← this file
├── README.md
├── bridge/
│   ├── piano_bridge.py       ← Mac: MIDI → serial packets
│   └── requirements.txt      ← mido, python-rtmidi, pyserial
├── firmware/                 ← standalone ESP-IDF project
│   ├── CMakeLists.txt
│   ├── sdkconfig.defaults            ← copied from espp example (see §6)
│   ├── sdkconfig.defaults.esp32s3    ← copied from espp example
│   ├── partitions.csv                ← copied from espp example
│   └── main/
│       ├── CMakeLists.txt
│       ├── idf_component.yml         ← depends on espp/switch2_pro
│       └── main.cpp
└── docs/                     ← notes, protocol learnings
```

## 5. Serial protocol: Mac → ESP32 (ours)

The Python side is `packet.py`, shared by all bridges.
**Both sides must stay in sync.** If you change one, change the other in the same commit.

- Transport: UART0 @ **921600** baud, 8N1.
- Packet: **11 bytes**, sent on every state change + every 100 ms heartbeat.

| Byte(s) | Field | Notes |
|---|---|---|
| 0 | `0xAA` | sync |
| 1 | `0x55` | sync |
| 2–5 | buttons | uint32 **little-endian**, bit i = button i (table below) |
| 6 | lx | int8, −127..127 |
| 7 | ly | int8 |
| 8 | rx | int8 |
| 9 | ry | int8 |
| 10 | checksum | XOR of bytes 2..9 |

Button bit order (`BUTTONS` in Python == `enum Btn` in C++):
`0 A, 1 B, 2 X, 3 Y, 4 L, 5 R, 6 ZL, 7 ZR, 8 PLUS, 9 MINUS, 10 HOME, 11 CAPTURE,
12 UP, 13 DOWN, 14 LEFT, 15 RIGHT, 16 LSTICK, 17 RSTICK`
(Free for future use: GL, GR, C — espp supports `set_gl/set_gr/set_c`.)

Firmware resyncs on `AA 55` and drops packets with bad checksums.

## 6. Firmware

### Toolchain
- **ESP-IDF ≥ v6.1** (required on S3 for 5 ms support and to avoid a ~3 s tx-stall bug in v6.0.x).
- C++23 (`set(CMAKE_CXX_STANDARD 23)` in the project CMakeLists, as espp's example does).
- Commands: `idf.py set-target esp32s3`, `idf.py build`, `idf.py -p <USB port> flash monitor`.

### Dependency
`firmware/main/idf_component.yml`:
```yaml
dependencies:
  idf: ">=6.1"
  espp/switch2_pro: ">=1.5.1"
```
(espp's own example builds in-tree with the component manager disabled; we use the
registry instead. Studied source commit: `esp-cpp/espp@57d2e5a5b629486285785d77635abe5101f6b4f8`.)

### sdkconfig — copy from espp's example, don't hand-roll
Copy `sdkconfig.defaults`, `sdkconfig.defaults.esp32s3`, `partitions.csv` from
`espp/components/switch2_pro/example/`. Critical settings and why:

| Setting | Why |
|---|---|
| `CONFIG_BT_NIMBLE_ENABLED=y`, Bluedroid off | NimBLE host only |
| `CONFIG_BT_CTRL_PINNED_TO_CORE_1=y`, `CONFIG_BT_NIMBLE_PINNED_TO_CORE_1=y` | Otherwise app loop starves NimBLE → ENOMEM → supervision timeout |
| `CONFIG_BT_NIMBLE_MSYS_1_BLOCK_COUNT=100` etc. | Buffer headroom for continuous streaming |
| `CONFIG_BT_NIMBLE_ATT_PREFERRED_MTU=512` | Console stalls after MTU exchange if less |
| `CONFIG_ESP_COEX_SW_COEXIST_ENABLE=n` | No Wi-Fi; avoids radio scheduling latency |
| `CONFIG_BT_NIMBLE_NVS_PERSIST=y` | Bonds survive reboot |
| `CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y` | Logs on native USB port (keeps UART0 free for piano data) |
| `CONFIG_BT_CTRL_BLE_MIN_CONN_INTERVAL_ENABLE=y` (default on ≥ v6.1) | Accept 5 ms interval |

### main.cpp responsibilities
1. `espp::Nvs::init()` **before** the controller (bond stored in NVS).
2. Construct `espp::Switch2Pro({.device_name = "Pro Controller"})`, call `init()`.
3. Install UART0 driver @ 921600; parse packets.
4. Keep **one** `espp::switch2::Pro2InputReport`; call `set_power(9,false,false)` once.
   **Do not call `reset()` per packet** (it also clears the battery field).
5. On streaming start (`is_input_streaming()` rising edge) auto-hold **L+R ~1 s** to pass
   the console's "press L + R" controller-selection prompt (mirrors espp's example).
6. On any new key press while `!is_connected()`, call `wake_console()`.
7. Call `set_input_report(report)`; espp's own task streams it each connection interval.

## 7. espp `switch2_pro` API (verified from source at commit 57d2e5a)

Namespace: `espp` (class) and `espp::switch2` (report/protocol types).

**`espp::Switch2Pro::Config`**
- `std::string device_name{"Pro Controller"}`
- `bool wake_console_on_boot_enabled{true}` (example sets `false` → user-initiated wake)
- `std::chrono::duration<float> wake_interval{5s}`
- `bool imu_motion_enabled{false}` (true = replay captured IMU frames; default sends zeros)
- `bool continuous_streaming_enabled{true}` (false = on-change only)
- `uint32_t continuous_stream_divisor{1}`
- `bool start_fresh{false}`
- `Callbacks callbacks{}`: `on_connected()`, `on_disconnected(DisconnectReason)`, `on_paired()`, `on_input_streaming(bool)`
- `Logger::Verbosity log_level{INFO}`

**Methods:** `init()`, `set_input_report(const switch2::Pro2InputReport&)`,
`is_connected()`, `is_input_streaming()`, `wake_console()`, `start_pairing()`,
`cancel_pairing()`, `clear_bond()`, `is_advertising()`, `stop_advertising()`,
`disconnect()`, `bonded_console_address()`.

**`espp::switch2::Pro2InputReport`** (63 bytes, `SIZE = 63`; ctor calls `reset()`)
- Buttons (each `void set_x(bool)`): `a b x y r zr plus rstick down right left up l zl minus lstick home capture gr gl c`
- Sticks: `set_left_stick(float x, float y)`, `set_right_stick(float x, float y)` — each axis **[-1, 1]**, packed 12-bit, center 0x800. Y sign convention unverified: if up/down is inverted in-game, negate Y.
- Power: `set_power(uint8_t level 0..9, bool charging, bool external_power)`, `set_battery_percent(...)`
- `reset()`, `data()`

Report byte layout (from ndeadly `hid_reports.md`, Input Report 0x09):

| Offset | Size | Field |
|---|---|---|
| 0x0 | 1 | counter (espp manages) |
| 0x1 | 1 | power info |
| 0x2 | 3 | buttons (bitfield below) |
| 0x5 | 3 | left stick (2×12-bit) |
| 0x8 | 3 | right stick |
| 0xB | 1 | feature flags (0x30/0x38) |
| 0xE | 1 | motion length |
| 0xF | 0x28 | motion data |

| Byte | 0x80 | 0x40 | 0x20 | 0x10 | 0x08 | 0x04 | 0x02 | 0x01 |
|---|---|---|---|---|---|---|---|---|
| 2 | RStick | Plus | ZR | R | X | Y | A | B |
| 3 | LStick | Minus | ZL | L | Up | Left | Right | Down |
| 4 | – | – | – | C | GL | GR | Capture | Home |

## 8. Bridge (Mac)

- Python 3; `.venv/bin/pip install -r requirements.txt`.
- `piano_bridge.py` and `ps5_bridge.py` both take `--dry-run` (print packets, no ESP32). Run one at a time.
- Use mido **callback** input (lowest latency), not polling.
- `note_on` with velocity 0 == `note_off`.
- Set `SERIAL_PORT` (in `packet.py`) from `ls /dev/cu.*` (the UART/COM port: `cu.usbserial-*` or `cu.wchusbserial-*`).
- Verify piano visibility: Audio MIDI Setup → Window → Show MIDI Studio.

**Default key map** (MIDI note numbers; middle C = 60). Both hands use an inverted-T:
C=left, D=down, E=right, black key between D and E = up.

| Notes | Function |
|---|---|
| 48 C3 / 50 D3 / 52 E3 / 51 D#3 | Left stick left / down / right / up (full tilt) |
| 53 F3 / 55 G3 / 47 B2 | L / ZL / Minus |
| 60 C4 / 62 D4 / 64 E4 / 61 C#4 | D-pad left / down / right / up |
| 72 C5 / 74 D5 / 76 E5 / 75 D#5 | Y / B / A / X (controller diamond) |
| 77 F5 / 79 G5 / 84 C6 / 96 C7 | R / ZR / Plus / Home |
| Damper pedal (CC 64 ≥ 64) | A |

**PS5 DualSense map** (`ps5_bridge.py`, USB, read through pygame/SDL). Face buttons match by
position, not letter. No gyro or rumble.

| PS5 | Switch |
|---|---|
| Cross / Circle / Square / Triangle | B / A / Y / X |
| L1 / R1 / L2 / R2 | L / R / ZL / ZR (triggers on at 30% pull) |
| Create / Options / PS / touchpad click | Minus / Plus / Home / Capture |
| D-pad, sticks, L3 / R3 | same |

## 9. Protocol background (Switch 2 controller over BLE)

Source of truth: **ndeadly/switch2_controller_research** (`bluetooth_interface.md`,
`commands.md`, `hid_reports.md`, `memory_layout.md`, `captures/*.pcapng`). espp implements it.

- **Not standard BLE gamepad.** Proprietary GATT (not HID-over-GATT), custom pairing (not SMP;
  controller disconnects a peer that starts SMP), vendor-specific connection params.
- **GAP / advertising:** manufacturer data (AD 0xFF), company 0x0553, VID 0x057E, PID 0x2069
  (Pro Controller 2). Byte 0x0B = wake flag (`0x81` wake, `0x00` otherwise); bytes 0x0C–0x11 =
  bonded console address (byte-reversed), zeros when discoverable.
- **GATT (main service `ab7de9be-…-7fd0`):** input report 0x09 on `7492866c-…` (handle 0x000E,
  NOTIFY); commands written to 0x0014 or 0x0016 (vibration+command, 33-byte zero prefix);
  responses notified on 0x001A / 0x001E (14-byte zero prefix). Several "unknown" characteristics
  must exist or the console rejects the controller.
- **Command header (8 bytes):** `[cmd][dir 0x91 req / 0x01 resp][transport 0x00 USB / 0x01 BT][subcmd][?][len/ACK][00 00]` + data.
  Key cmds: 0x02 flash read, 0x09 player LEDs, 0x0A vibration, 0x0B battery, 0x0C feature select, 0x10 firmware info, **0x15 pairing**.
- **Pairing (cmd 0x15):** console sends A1; controller replies fixed **B1 = 5CF6EE792CDF05E1BA2B6325C41A5F10**;
  **LTK = A1 XOR B1**; console sends challenge A2; controller returns **B2 = AES-128-ECB(rev(LTK), rev(A2))**.
  Weak by design (possession check, not attestation). espp then **injects the LTK** into NimBLE for standard LL (AES-CCM) encryption.
- **Bond:** console address + LTK, persisted in NVS. Reconnect skips 0x15 entirely.
- **Connection interval:** fresh pairing at 15 ms; ~1.5 s after input subscription console sends
  `LL_CONNECTION_UPDATE` → **5 ms** for the rest of the session. Reconnect/wake start at 5 ms.
- **Init sequence:** see ndeadly `bluetooth_interface.md` → "Initialisation Sequence → Pro Controller 2".

## 10. Bring-up & test procedure

1. Install ESP-IDF ≥ v6.1. Build/flash **espp's unmodified example** first (BOOT = A).
2. `idf.py monitor` on the native USB port. Expect: `pairing crypto self-test passed`, GATT handle map, `advertising as 'Pro Controller'`.
3. Switch 2: **System Settings → Controllers → Pair New Controllers**.
4. Expected log: `connected … interval=15.00ms` → `pairing: … finalised — bonded` → `AUTH complete: encrypted=true` →
   `input-report streaming ENABLED` → `CONN PARAMS UPDATE: itvl=5.00ms`.
5. Controllers → Test Input Devices → press BOOT → **A** registers. ✅ baseline proven.
6. Flash our `main.cpp`. Run `bridge/piano_bridge.py`. Press keys → verify in Test Input Devices.
7. Test reconnect (power-cycle ESP32) and wake (console asleep, press a key).

## 11. Known pitfalls / gotchas

- **Switch can wedge** and refuse all pairing (even real controllers). **Power-cycle the console before debugging code.**
- Bond mismatch (cleared on one side only) → reconnect fails → re-pair from Pair New Controllers. Normal.
- Charge-only USB cables: board won't enumerate. Test with an iPhone "Trust this computer" prompt.
- USB 3.0 Type-B plugs don't fit the Casio's USB 2.0 Type-B port.
- Don't put HCI calls (e.g. `ble_gap_read_le_phy`) in per-interval loops — floods HCI, stalls tx.
- Keep BLE on core 1 (sdkconfig). Don't do heavy work on the BLE core.
- IMU block is zeros by default → motion-control games won't work without a real IMU.
- Not supported by espp (assume absent): rumble output handling to our app, NFC/amiibo, GameChat audio.
- Latency budget: ~5–15 ms added end-to-end; fine for 60 fps games. Physical key travel dominates.

## 12. Rules for Claude Code in this repo

- **Never modify espp or ESP-IDF sources.** Consume espp via the component manager.
- **Verify, don't guess**, espp API details: read the installed component headers
  (`managed_components/espp__switch2_pro/include/*.hpp`) before using a function. Flag anything unverified.
- Keep the serial packet format (§5) identical in Python and C++. Update §5 if it changes.
- Prefer small, testable steps. Tell the user exactly what to flash/run and what log lines to expect.
- Don't run `idf.py erase-flash` or `clear_bond()` without saying so — it drops the pairing.
- Explain hardware/BLE concepts in plain terms with software analogies (owner is new to embedded).
- Update §2 (status) when milestones land.

## 13. Roadmap / ideas

- Velocity-sensitive stick tilt; hold-to-toggle; per-game key maps loaded from JSON/YAML.
- Map GL/GR/C buttons; chords as macros.
- Cut the Mac: Casio USB → ESP32-S3 USB host (USB-MIDI class parsing; must supply 5 V VBUS).
- Piano + DualSense at the same time (one script reads both and merges the state).
  (DualSense must go through the Mac: it is Bluetooth Classic, the ESP32-S3 is BLE-only.)
- Real IMU (e.g. ICM-42670-P, as in the real controller) for motion.

## 14. References

- espp switch2_pro: https://github.com/esp-cpp/espp/tree/main/components/switch2_pro (README.md, DESIGN.md, example/)
- espp docs: https://esp-cpp.github.io/espp/ble/switch2_pro.html
- Protocol research: https://github.com/ndeadly/switch2_controller_research
- Reference emulator (raw NimBLE, MIT): https://github.com/zhantss/ESP32-BLE5-NSController-Emulator
- ESP-IDF fix for sub-spec interval: espressif/esp-idf#18467
- esp-nimble-cpp (C++ NimBLE wrapper espp uses): https://github.com/h2zero/esp-nimble-cpp
- ESP-IDF NimBLE examples: `$IDF_PATH/examples/bluetooth/nimble/` (`bleprph`, `blehr`)
- Linux Switch 2 driver (host-side reference): `drivers/hid/hid-nintendo*` in Linux ≥ 7.4
- SDL host-side reference: `src/joystick/hidapi/SDL_hidapi_switch2.c`

## 15. Glossary

- **BLE** — Bluetooth Low Energy; separate from Bluetooth Classic (Switch 1 / DualSense use Classic).
- **Host / Controller (BLE)** — host = software stack (NimBLE: GAP, GATT, SMP); controller = radio firmware (S3: Espressif's closed BTDM). Talk via **HCI**.
- **GAP** — discovery & connection: advertising, scanning, connecting, connection parameters. Controller = peripheral, Switch = central.
- **GATT** — the data table on the controller (services → characteristics, by UUID/handle); read / write / notify. "The controller's API."
- **Notify / CCCD (0x2902)** — server-push; client enables by writing 0x0001 to the CCCD.
- **Connection interval** — how often the radios meet; one input report per interval.
- **SMP** — standard BLE pairing (unused here). **LTK** — long-term encryption key. **Bond** — saved pairing (peer address + LTK).
- **NVS** — key-value storage in ESP32 flash that survives power-off.
- **ESP-IDF** — Espressif's SDK (compiler, FreeRTOS, drivers, NimBLE, `idf.py`). Everything compiles into one firmware image.
- **NimBLE** — Apache's lightweight open-source BLE host stack, bundled in ESP-IDF.
- **espp** — William Emfinger's MIT C++ component library for ESP-IDF; `switch2_pro` is one component.
- **MIDI** — music protocol; key = `note_on`/`note_off` (note number, velocity); pedal = CC 64.
