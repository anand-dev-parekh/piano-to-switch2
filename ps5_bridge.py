"""
ps5_bridge.py - runs on your Mac.

Reads a PS5 DualSense controller plugged in over USB and sends the same
controller-state packets to the ESP32-S3 as piano_bridge.py. Run one bridge at
a time: only one program can own the serial port.

Setup:
    pip install -r requirements.txt
    python3 ps5_bridge.py --dry-run    # no ESP32 needed: print buttons and packets
    python3 ps5_bridge.py              # set SERIAL_PORT in packet.py first
"""

import math
import os
import sys
import time

# SDL (the library under pygame) reads these once, when pygame is imported.
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")                  # no window
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1") # no window focus needed
os.environ.setdefault("SDL_JOYSTICK_HIDAPI_PS5_PLAYER_LED", "0")   # leave player lights off

import pygame
import serial
from pygame._sdl2 import controller as sdl_controller

from packet import BAUD, BIT, BUTTONS, HEARTBEAT_S, SERIAL_PORT, pack

# ---- Config -------------------------------------------------------------

POLL_S = 0.001             # pause between checks (about 700 checks per second)
STICK_DEADZONE = 0.04      # ignore tiny off-center readings from a resting stick
TRIGGER_THRESHOLD = 0.3    # L2/R2 are analog, ZL/ZR are on/off

# ---- PS5 mapping --------------------------------------------------------
# SDL names buttons by Xbox position (its A is the bottom button, PS5 Cross).
# Switch has B at the bottom, so this keeps positions the same, not letters.

BUTTON_MAP = {
    pygame.CONTROLLER_BUTTON_A: "B",                # Cross    (bottom)
    pygame.CONTROLLER_BUTTON_B: "A",                # Circle   (right)
    pygame.CONTROLLER_BUTTON_X: "Y",                # Square   (left)
    pygame.CONTROLLER_BUTTON_Y: "X",                # Triangle (top)
    pygame.CONTROLLER_BUTTON_LEFTSHOULDER: "L",     # L1
    pygame.CONTROLLER_BUTTON_RIGHTSHOULDER: "R",    # R1
    pygame.CONTROLLER_BUTTON_BACK: "MINUS",         # Create
    pygame.CONTROLLER_BUTTON_START: "PLUS",         # Options
    pygame.CONTROLLER_BUTTON_GUIDE: "HOME",         # PS button
    pygame.CONTROLLER_BUTTON_DPAD_UP: "UP",
    pygame.CONTROLLER_BUTTON_DPAD_DOWN: "DOWN",
    pygame.CONTROLLER_BUTTON_DPAD_LEFT: "LEFT",
    pygame.CONTROLLER_BUTTON_DPAD_RIGHT: "RIGHT",
    pygame.CONTROLLER_BUTTON_LEFTSTICK: "LSTICK",   # L3
    pygame.CONTROLLER_BUTTON_RIGHTSTICK: "RSTICK",  # R3
    20: "CAPTURE",  # touchpad click (SDL_CONTROLLER_BUTTON_TOUCHPAD, not named by pygame)
}

TRIGGER_MAP = {
    pygame.CONTROLLER_AXIS_TRIGGERLEFT: "ZL",       # L2
    pygame.CONTROLLER_AXIS_TRIGGERRIGHT: "ZR",      # R2
}

RELEASED = (0, 0.0, 0.0, 0.0, 0.0)


def read_stick(pad, x_axis, y_axis):
    x = pad.get_axis(x_axis) / 32767
    y = -pad.get_axis(y_axis) / 32767       # SDL: down is positive. Ours: up is positive.
    tilt = math.hypot(x, y)
    if tilt <= STICK_DEADZONE:
        return 0.0, 0.0
    # Rescale so tilt starts from 0 at the deadzone edge instead of jumping.
    scale = (tilt - STICK_DEADZONE) / (1 - STICK_DEADZONE) / tilt
    return x * scale, y * scale


def read_state(pad):
    """Controller -> (buttons, lx, ly, rx, ry), the arguments of pack()."""
    buttons = 0
    for sdl_button, name in BUTTON_MAP.items():
        if pad.get_button(sdl_button):
            buttons |= 1 << BIT[name]
    for sdl_axis, name in TRIGGER_MAP.items():
        if pad.get_axis(sdl_axis) / 32767 >= TRIGGER_THRESHOLD:
            buttons |= 1 << BIT[name]
    left = read_stick(pad, pygame.CONTROLLER_AXIS_LEFTX, pygame.CONTROLLER_AXIS_LEFTY)
    right = read_stick(pad, pygame.CONTROLLER_AXIS_RIGHTX, pygame.CONTROLLER_AXIS_RIGHTY)
    return (buttons, *left, *right)


def find_controller():
    for i in range(sdl_controller.get_count()):
        if sdl_controller.is_controller(i):
            return sdl_controller.Controller(i)
    return None


def main():
    dry_run = "--dry-run" in sys.argv[1:]
    ser = None if dry_run else serial.Serial(SERIAL_PORT, BAUD, timeout=0)

    pygame.display.init()       # SDL's event pump needs this, even with no window
    sdl_controller.init()

    target = "dry run (Ctrl+C to stop)" if dry_run else f"serial: {SERIAL_PORT}"
    print(f"PS5 bridge  ->  {target}", flush=True)
    print("Waiting for a controller...", flush=True)

    pad = None
    last_packet = None
    last_sent = 0.0

    def send(state):
        nonlocal last_packet, last_sent
        packet = pack(*state)
        now = time.monotonic()
        changed = packet != last_packet
        if not changed and now - last_sent < HEARTBEAT_S:
            return
        if ser:
            ser.write(packet)
        if dry_run and changed:
            held = [name for name in BUTTONS if state[0] >> BIT[name] & 1]
            lx, ly, rx, ry = state[1:]
            print(f"L=({lx:+.2f},{ly:+.2f}) R=({rx:+.2f},{ry:+.2f})  "
                  f"packet={packet.hex(' ')}  held={held}", flush=True)
        last_packet, last_sent = packet, now

    try:
        while True:
            pygame.event.pump()
            if pad and not pad.attached():
                print("Controller disconnected, everything released. Waiting...", flush=True)
                pad.quit()
                pad = None
            if pad is None:
                pad = find_controller()
                if pad:
                    print(f"Connected: {pad.name}", flush=True)
            send(read_state(pad) if pad else RELEASED)
            time.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    finally:
        send(RELEASED)          # don't leave a button stuck down on the Switch
        if ser:
            ser.close()


if __name__ == "__main__":
    main()
