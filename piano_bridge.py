"""
piano_bridge.py - runs on your Mac.

Reads MIDI from the Casio CGP-700 and sends a tiny controller-state
packet to the ESP32-S3 over USB serial whenever something changes.

Setup:
    pip install -r requirements.txt
    python3 piano_bridge.py            # lists ports on first run if needed
    python3 piano_bridge.py --dry-run  # no ESP32 needed: print notes and packets

The packet format and SERIAL_PORT setting live in packet.py.
"""

import sys
import threading
import time

import mido
import serial

from packet import BAUD, BIT, HEARTBEAT_S, SERIAL_PORT, pack

# ---- Config -------------------------------------------------------------

MIDI_NAME_HINT = "CASIO"           # picks the first MIDI input containing this

# ---- Piano mapping ------------------------------------------------------
# MIDI note numbers: middle C = 60. Each octave is 12 notes.
# Both hands use an "inverted T": C = left, D = down, E = right, D# (black key) = up.

NOTE_MAP = {
    # Left hand, octave below middle C -> left stick (full tilt)
    48: ("lstick", -1, 0),   # C3  left
    50: ("lstick", 0, -1),   # D3  down
    52: ("lstick", 1, 0),    # E3  right
    51: ("lstick", 0, 1),    # D#3 up
    53: ("btn", "L"),        # F3
    55: ("btn", "ZL"),       # G3
    47: ("btn", "MINUS"),    # B2

    # Middle C octave -> D-pad
    60: ("btn", "LEFT"),     # C4
    62: ("btn", "DOWN"),     # D4
    64: ("btn", "RIGHT"),    # E4
    61: ("btn", "UP"),       # C#4

    # Right hand, octave above middle C -> face buttons (same diamond as a controller)
    72: ("btn", "Y"),        # C5  left
    74: ("btn", "B"),        # D5  bottom
    76: ("btn", "A"),        # E5  right
    75: ("btn", "X"),        # D#5 top
    77: ("btn", "R"),        # F5
    79: ("btn", "ZR"),       # G5
    84: ("btn", "PLUS"),     # C6
    96: ("btn", "HOME"),     # C7
}

SUSTAIN_PEDAL_BUTTON = "A"   # damper pedal (CC 64) -> A, e.g. jump in Mario

# ---- State --------------------------------------------------------------

held_notes = set()
pedal_down = False
lock = threading.Lock()


def build_packet():
    buttons = 0
    lx = ly = 0.0
    for note in held_notes:
        m = NOTE_MAP.get(note)
        if not m:
            continue
        if m[0] == "btn":
            buttons |= 1 << BIT[m[1]]
        elif m[0] == "lstick":
            lx += m[1]
            ly += m[2]
    if pedal_down:
        buttons |= 1 << BIT[SUSTAIN_PEDAL_BUTTON]

    return pack(buttons, lx, ly)


def main():
    dry_run = "--dry-run" in sys.argv[1:]
    ser = None if dry_run else serial.Serial(SERIAL_PORT, BAUD, timeout=0)

    names = mido.get_input_names()
    port_name = next((n for n in names if MIDI_NAME_HINT.lower() in n.lower()), None)
    if port_name is None:
        raise SystemExit(f"No MIDI input matching {MIDI_NAME_HINT!r}. Found: {names}")
    print(f"MIDI: {port_name}  ->  {'dry run (Ctrl+C to stop)' if dry_run else f'serial: {SERIAL_PORT}'}")

    def send():
        if ser:
            ser.write(build_packet())

    def on_midi(msg):
        global pedal_down
        with lock:
            if msg.type == "note_on" and msg.velocity > 0:
                held_notes.add(msg.note)
            elif msg.type in ("note_off", "note_on"):      # note_on vel 0 == note_off
                held_notes.discard(msg.note)
            elif msg.type == "control_change" and msg.control == 64:
                pedal_down = msg.value >= 64
            else:
                return
            send()
            if dry_run:
                mapped = [" ".join(map(str, NOTE_MAP.get(n, ("unmapped",)))) for n in sorted(held_notes)]
                if pedal_down:
                    mapped.append(f"pedal {SUSTAIN_PEDAL_BUTTON}")
                print(f"{str(msg):60} held={mapped}  packet={build_packet().hex(' ')}", flush=True)

    # Callback fires as soon as the Casio sends a message (lowest latency).
    with mido.open_input(port_name, callback=on_midi):
        try:
            while True:
                time.sleep(HEARTBEAT_S)
                with lock:
                    send()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
