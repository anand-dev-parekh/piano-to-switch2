"""
packet.py - the Mac -> ESP32 serial protocol, shared by every input bridge
(piano_bridge.py, ps5_bridge.py).

Packet format (11 bytes), must match main.cpp on the ESP32:
    [0xAA, 0x55, buttons(uint32 little-endian), lx, ly, rx, ry (int8 -127..127), checksum]
    checksum = XOR of bytes 2..9
"""

import struct

# The board's UART/COM port. If it changes, run `ls /dev/cu.*` and paste the new name here.
SERIAL_PORT = "/dev/cu.usbmodem5CE52138101"
BAUD = 921600                      # must match main.cpp
HEARTBEAT_S = 0.1                  # resend state periodically in case a byte is lost

# Bit positions, must match the enum in main.cpp.
BUTTONS = ["A", "B", "X", "Y", "L", "R", "ZL", "ZR",
           "PLUS", "MINUS", "HOME", "CAPTURE",
           "UP", "DOWN", "LEFT", "RIGHT", "LSTICK", "RSTICK"]
BIT = {name: i for i, name in enumerate(BUTTONS)}


def pack(buttons=0, lx=0.0, ly=0.0, rx=0.0, ry=0.0):
    """Buttons bitmask + stick axes in [-1, 1] (up/right positive) -> 11-byte packet."""
    def axis(v):
        return int(max(-1.0, min(1.0, v)) * 127)

    body = struct.pack("<Ibbbb", buttons, axis(lx), axis(ly), axis(rx), axis(ry))
    checksum = 0
    for b in body:
        checksum ^= b
    return bytes([0xAA, 0x55]) + body + bytes([checksum])
