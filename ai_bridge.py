"""
ai_bridge.py - runs on your Mac.

Serves a page with the game video and the controller's buttons, so you, or an AI
agent that can see and click your screen, can play. Sends the same packets to the
ESP32-S3 as the other bridges. Run one bridge at a time.

    python3 ai_bridge.py              # finds the board, then open http://localhost:8000
    python3 ai_bridge.py --dry-run    # no board needed: prints the packets
    python3 ai_bridge.py --port /dev/cu.usbmodemXXXX --http-port 8000

Only needs pyserial (pip install pyserial).

Commands (the page's buttons send these too). Names are not case sensitive:
    A                    tap A (0.1 s)
    A 500                hold A for 500 ms
    A+ls-up 800          hold A and the left stick up together
    rs-down-left-half    right stick down-left, half way
    A, wait 500, down, A one step after another
Buttons: A B X Y L R ZL ZR PLUS MINUS HOME CAPTURE UP DOWN LEFT RIGHT (d-pad)
LSTICK RSTICK (stick clicks). Sticks: ls-/rs- + up, down, left, right, up-left,
up-right, down-left, down-right, optionally + -half.

Holds last at most 5 s. A new command replaces one that is still running.
A latched input stays held until it is toggled off, STOP, or 30 s pass.
"""

import argparse
import glob
import json
import os
import re
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from packet import BAUD, BIT, BUTTONS, HEARTBEAT_S, SERIAL_PORT, pack

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_bridge.html")

TAP_MS = 100          # a command without a time is a tap
MAX_HOLD_MS = 5000    # longest single hold or wait
GAP_MS = 60           # released between steps, so "A, A" is two presses (a game frame is ~17 ms)
MAX_STEPS = 20
LATCH_S = 30          # a forgotten latch lets go by itself
TICK_S = 0.005        # how often the state is recomputed

D = 0.7071            # diagonals: same tilt as straight directions
DIRECTIONS = {
    "up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0),
    "up-left": (-D, D), "up-right": (D, D), "down-left": (-D, -D), "down-right": (D, -D),
}


class Step:
    """One step of a command: inputs held together for ms, or a wait."""

    def __init__(self, ms, buttons=0, left=None, right=None, wait=False):
        self.ms, self.buttons, self.left, self.right, self.wait = ms, buttons, left, right, wait


def parse_input(token):
    """'A', 'down', 'ls-up-left-half' -> (buttons, left stick, right stick)."""
    name = token.strip()
    if name.upper() in BIT:
        return 1 << BIT[name.upper()], None, None
    m = re.fullmatch(r"(ls|rs)-([a-z-]+?)(-half)?", name.lower())
    if not m or m[2] not in DIRECTIONS:
        raise ValueError(f"unknown input '{token}'")
    scale = 0.5 if m[3] else 1.0
    x, y = DIRECTIONS[m[2]]
    stick = (x * scale, y * scale)
    return (0, stick, None) if m[1] == "ls" else (0, None, stick)


def parse_ms(text):
    m = re.fullmatch(r"(\d+)\s*(ms)?", text.lower())
    if not m:
        raise ValueError(f"'{text}' is not a time in ms")
    ms = int(m[1])
    if not 1 <= ms <= MAX_HOLD_MS:
        raise ValueError(f"{ms} ms is out of range (1 to {MAX_HOLD_MS})")
    return ms


def parse_step(text):
    text = re.sub(r"\s*\+\s*", "+", text.strip())
    m = re.fullmatch(r"wait\s+(.+)", text, re.IGNORECASE)
    if m:
        return Step(parse_ms(m[1]), wait=True)
    parts = text.split(None, 1)
    step = Step(parse_ms(parts[1]) if len(parts) == 2 else TAP_MS)
    for token in parts[0].split("+"):
        buttons, left, right = parse_input(token)
        step.buttons |= buttons
        step.left = left or step.left
        step.right = right or step.right
    return step


def parse_command(text):
    """'A, wait 500, down 300' -> [Step]. Raises ValueError with a readable message."""
    steps = [parse_step(s) for s in re.split(r"[,;\n]", text) if s.strip()]
    if not steps:
        raise ValueError("empty command")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"too many steps ({len(steps)}, max {MAX_STEPS})")
    return steps


class Controller:
    """What should be held right now. Shared by the web server and the sender thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.schedule = []      # [(start, end, Step)], monotonic seconds
        self.schedule_end = 0.0
        self.running = None     # text of the command being run
        self.latched = {}       # input name -> expiry time
        self.log = deque(maxlen=40)

    def _log(self, message):
        self.log.appendleft(f"{time.strftime('%H:%M:%S')}  {message}")

    def run(self, text):
        steps = parse_command(text)
        with self.lock:
            if self.running:
                self._log(f"replaced: {self.running}")
            t = time.monotonic()
            self.schedule = []
            for step in steps:
                if not step.wait:
                    self.schedule.append((t, t + step.ms / 1000, step))
                    t += GAP_MS / 1000
                t += step.ms / 1000
            self.schedule_end = t
            self.running = text.strip()
            self._log(f"running: {self.running}")

    def toggle_latch(self, name):
        name = name.strip().lower()
        parse_input(name)       # raises if unknown
        with self.lock:
            if self.latched.pop(name, None) is not None:
                self._log(f"latch off: {name}")
            else:
                self.latched[name] = time.monotonic() + LATCH_S
                self._log(f"latch on: {name} (lets go after {LATCH_S} s)")

    def stop(self):
        with self.lock:
            self.schedule, self.latched, self.running = [], {}, None
            self._log("STOP: everything released")

    def error(self, message):
        with self.lock:
            self._log(f"error: {message}")

    def current(self):
        """-> (buttons, lx, ly, rx, ry), and expires finished commands and latches."""
        now = time.monotonic()
        with self.lock:
            for name, expiry in list(self.latched.items()):
                if now >= expiry:
                    del self.latched[name]
                    self._log(f"latch timed out: {name}")
            if self.running and now >= self.schedule_end:
                self._log(f"done: {self.running}")
                self.schedule, self.running = [], None
            buttons, left, right = 0, (0.0, 0.0), (0.0, 0.0)
            for name in self.latched:
                b, l, r = parse_input(name)
                buttons |= b
                left, right = l or left, r or right
            for start, end, step in self.schedule:
                if start <= now < end:
                    buttons |= step.buttons
                    left, right = step.left or left, step.right or right
            return (buttons, *left, *right)

    def status(self):
        buttons, lx, ly, rx, ry = self.current()
        with self.lock:
            now = time.monotonic()
            return {
                "held": [name for name in BUTTONS if buttons >> BIT[name] & 1],
                "left": [round(lx, 2), round(ly, 2)],
                "right": [round(rx, 2), round(ry, 2)],
                "latched": {name: round(expiry - now) for name, expiry in self.latched.items()},
                "running": self.running,
                "log": list(self.log),
            }


def find_port(requested):
    if requested:
        return requested
    if os.path.exists(SERIAL_PORT):
        return SERIAL_PORT
    ports = sorted(set(glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.usbserial*")
                       + glob.glob("/dev/cu.wchusbserial*")))
    if len(ports) == 1:
        return ports[0]
    found = "\n  ".join(ports) or "(none)"
    sys.exit(f"Can't tell which port is the board. Found:\n  {found}\n"
             "Plug the board's COM port in, or pass --port /dev/cu.XXXX")


def send_loop(controller, ser, dry_run, stopping):
    last_packet, last_sent = None, 0.0
    while not stopping.is_set():
        state = controller.current()
        packet = pack(*state)
        now = time.monotonic()
        if packet != last_packet or now - last_sent >= HEARTBEAT_S:
            if ser:
                ser.write(packet)
                ser.reset_input_buffer()    # the board's logs and rumble aren't needed here
            elif packet != last_packet:
                held = [name for name in BUTTONS if state[0] >> BIT[name] & 1]
                lx, ly, rx, ry = state[1:]
                print(f"L=({lx:+.2f},{ly:+.2f}) R=({rx:+.2f},{ry:+.2f})  "
                      f"packet={packet.hex(' ')}  held={held}", flush=True)
            last_packet, last_sent = packet, now
        time.sleep(TICK_S)


def make_handler(controller, http_port):
    allowed_hosts = {f"localhost:{http_port}", f"127.0.0.1:{http_port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):   # keep the terminal quiet
            pass

        def _reply(self, code, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _from_this_mac(self):
            # Only this page may control the Switch: other sites can't name this host,
            # and a cross-site JSON POST is blocked by the browser.
            return self.headers.get("Host") in allowed_hosts

        def do_GET(self):
            if not self._from_this_mac():
                return self._reply(403, {"error": "forbidden"})
            if self.path == "/":
                with open(PAGE, "rb") as f:
                    return self._reply(200, f.read(), "text/html; charset=utf-8")
            if self.path == "/state":
                return self._reply(200, controller.status())
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            if not self._from_this_mac() or \
                    not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._reply(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    raise ValueError("the request body isn't JSON")
                if self.path == "/command":
                    controller.run(str(body.get("text", "")))
                elif self.path == "/latch":
                    controller.toggle_latch(str(body.get("input", "")))
                elif self.path == "/stop":
                    controller.stop()
                else:
                    return self._reply(404, {"error": "not found"})
            except ValueError as e:
                controller.error(str(e))
                return self._reply(400, {"error": str(e)})
            self._reply(200, {"ok": True})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Play the Switch from a web page.")
    parser.add_argument("--dry-run", action="store_true", help="no board: print the packets")
    parser.add_argument("--port", help="the board's serial port (found automatically if left out)")
    parser.add_argument("--http-port", type=int, default=8000, help="web page port (default 8000)")
    args = parser.parse_args()

    ser = None
    if not args.dry_run:
        import serial
        port = find_port(args.port)
        ser = serial.Serial(port, BAUD, timeout=0)
    target = "dry run" if args.dry_run else f"serial: {port}"

    controller = Controller()
    stopping = threading.Event()
    sender = threading.Thread(target=send_loop, args=(controller, ser, args.dry_run, stopping),
                              daemon=True)
    sender.start()
    server = ThreadingHTTPServer(("127.0.0.1", args.http_port),
                                 make_handler(controller, args.http_port))
    print(f"AI bridge  ->  {target}", flush=True)
    print(f"Open http://localhost:{args.http_port}   (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        controller.stop()
        time.sleep(0.05)        # let the sender send the release
        stopping.set()
        sender.join()
        if ser:
            ser.write(pack())   # don't leave a button stuck down on the Switch
            ser.close()


if __name__ == "__main__":
    main()
