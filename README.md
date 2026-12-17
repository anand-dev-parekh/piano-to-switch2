# switch2-controller-bridge

Play a Nintendo Switch 2 with things that aren't Switch controllers. So far: a digital piano and a
PS5 controller.

An ESP32-S3 board connects to the Switch over Bluetooth as a Pro Controller. Your Mac reads the piano
or PS5 controller and tells the board which buttons are pressed.

```
Piano (USB MIDI) ──┐
                   ├──> Mac (Python) ──USB──> ESP32-S3 ──Bluetooth──> Switch 2
PS5 controller ────┘
```

Rumble works too: the Switch's vibration is sent back the other way and played on the PS5 controller.

The Bluetooth side is done by [espp](https://github.com/esp-cpp/espp)'s `switch2_pro` component. This
project uses [a fork](https://github.com/anand-dev-parekh/espp/tree/feat/switch2-pro-rumble) that adds
a rumble callback ([pull request](https://github.com/esp-cpp/espp/pull/1005)).

## What you need

- A Switch 2
- An **ESP32-S3** board. I use an ESP32-S3-DevKitC-1 clone (N16R8). Other ESP32 chips won't work
  properly, because the Switch 2 needs a faster Bluetooth connection than they support.
- A USB cable that carries data, not just power
- A Mac. I've only tested this on macOS.
- A PS5 DualSense controller with a USB cable, or a USB MIDI piano. I use a Casio CGP-700.

## Setup

### 1. Flash the board

Install [ESP-IDF](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/get-started/) v6.1 or
newer (I use v6.1.1). Plug the board in using the port labeled **UART** or **COM**, then:

```sh
. /path/to/esp-idf/export.sh      # once per terminal
cd firmware
idf.py set-target esp32s3         # first time only
ls /dev/cu.*                      # find the board's port
idf.py -p /dev/cu.YOUR_PORT flash
```

If flashing can't connect, hold **BOOT**, tap **RST**, release **BOOT**, and try again. Tap **RST** when
it's done.

### 2. Pair it with the Switch

On the Switch, go to **HOME Menu → Controllers → Change Grip/Order** and wait for the board to show up.
You only need to do this once; after that it reconnects by itself.

### 3. Set up the Mac

From the top folder of the repo:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Set `SERIAL_PORT` in `packet.py` to your board's port.

## Play

Plug in the board and your controller or piano, then run one of these. Press Ctrl+C to stop.

```sh
.venv/bin/python ps5_bridge.py      # PS5 controller
.venv/bin/python piano_bridge.py    # piano
```

Only one can run at a time. To check your buttons on the Switch, use **System Settings → Controllers →
Test Input Devices**.

| Option | Works with | What it does |
|---|---|---|
| `--dry-run` | both | Prints what you press. No board needed. |
| `--no-rumble` | PS5 | Turns rumble off |
| `--test-rumble` | PS5 | Buzzes the controller. No board needed. |

### From a web page (for you or an AI agent)

```sh
.venv/bin/python ai_bridge.py       # then open http://localhost:8000
```

The page shows the game and a controller you can click, so an AI agent that can see and click your
screen can play too. It only needs `pyserial` (`pip install pyserial`), and it finds the board's port by
itself (`--port` to pick one, `--dry-run` to try it without the board).

- **Video:** click **Find cameras** and pick your HDMI capture card. A nearby iPhone also shows up as a
  camera (Continuity Camera), which is enough for a first test.
- **Buttons:** pick a hold time, then click a button. **Latch** keeps the next button you click held
  until you click it again, press **STOP**, or 30 seconds pass.
- **Commands:** type steps separated by commas, like `A, wait 500, down 300, A+ls-up 800`. A step
  without a time is a 0.1 s tap. Sticks are `ls-` or `rs-` plus a direction (`up`, `down-left`, ...),
  with `-half` for half tilt. Holds and waits are capped at 5 s, and a new command replaces one that is
  still running.
- **STOP** releases everything. So does quitting the bridge.

The page only accepts requests from this Mac.

## Controls

### PS5 controller

Buttons match by position, not by letter.

| PS5 | Switch |
|---|---|
| Cross / Circle / Square / Triangle | B / A / Y / X |
| L1 / R1 / L2 / R2 | L / R / ZL / ZR |
| Create / Options | Minus / Plus |
| PS button / touchpad click | Home / Capture |
| D-pad, sticks, L3 / R3 | Same |

### Piano

C4 is middle C. To change the keys, edit `NOTE_MAP` in `piano_bridge.py`. For a piano that isn't a
Casio, also change `MIDI_NAME_HINT`.

| Keys | Switch |
|---|---|
| C3 / D3 / E3 / D#3 | Left stick left / down / right / up |
| F3 / G3 / B2 | L / ZL / Minus |
| C4 / D4 / E4 / C#4 | D-pad left / down / right / up |
| C5 / D5 / E5 / D#5 | Y / B / A / X |
| F5 / G5 | R / ZR |
| C6 / C7 | Plus / Home |
| Damper pedal | A |

## What doesn't work

- Motion controls
- The right stick, on piano
- Separate left and right rumble: the PS5 controller gets the stronger of the two sides

## How it fits together

| File | What it does |
|---|---|
| `ps5_bridge.py`, `piano_bridge.py` | Read the controller or piano and map it to Switch buttons |
| `packet.py` | The messages sent between the Mac and the board, shared by both scripts |
| `firmware/main/main.cpp` | Runs on the board: passes button presses to the Switch, and rumble back to the Mac |

To add another input device, write a script that reads it and sends `pack(buttons, lx, ly, rx, ry)` from
`packet.py` to the board. The firmware doesn't need to change.

## Credits

- [espp](https://github.com/esp-cpp/espp) by William Emfinger, which does the Pro Controller emulation
- [ndeadly's Switch 2 controller research](https://github.com/ndeadly/switch2_controller_research)
- [SDL](https://github.com/libsdl-org/SDL), whose Switch 2 driver shows how the rumble data is packed

This is a hobby project and isn't affiliated with Nintendo or Sony. Use it at your own risk.
