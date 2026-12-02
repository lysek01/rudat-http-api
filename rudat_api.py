#!/usr/bin/env python3
"""Small HTTP API for a Mini-Circuits RUDAT USB programmable attenuator on Linux.

    GET  /api/info              model, serial number, firmware, range
    GET  /api/status            which sequence is running, if any (does not touch the device)
    GET  /api/attenuation       current attenuation in dB
    PUT  /api/attenuation       {"db": 30.25}; stops a running sequence
    GET  /api/startup           start-up mode and value
    PUT  /api/startup           {"mode": "L"|"F"|"N", "db": 30.25}
    POST /api/startup/store     store the current attenuation for mode "L"
    PUT  /api/hop               {"direction": 0|1|2, "points": [{"db": 30, "dwell_ms": 100}, ...]}
    PUT  /api/sweep             {"direction": 0|1|2, "start_db": 0, "stop_db": 30, "step_db": 0.25, "dwell_ms": 100}
    POST /api/hop/start, /api/sweep/start, /api/stop
    POST /api/scpi              {"cmd": ":HOP:POINTS?"}; raw SCPI for anything not covered above

Commands and values follow the Mini-Circuits Programming Manual 6 (Programmable
Attenuators): SCPI chapter 2, USB interrupt codes chapter 5. While a hop or sweep runs,
any command stops it (manual p. 33), so device reads are refused until /api/stop.

Every request needs the header "Authorization: Bearer <token>". The token is read
from /etc/rudat-api.token. Only the standard library is used.

Environment: RUDAT_DEVICE (default: first Mini-Circuits hidraw node), RUDAT_PORT
(default 8090), RUDAT_TOKEN_FILE (default /etc/rudat-api.token).
"""
import json
import os
import select
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MINI_CIRCUITS_HID_ID = "0003:000020CE:"


def find_device():
    """Return the first hidraw node that belongs to a Mini-Circuits device."""
    base = "/sys/class/hidraw"
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, name, "device", "uevent")) as f:
                if any(line.upper().startswith("HID_ID=" + MINI_CIRCUITS_HID_ID) for line in f):
                    return "/dev/" + name
        except OSError:
            continue
    return "/dev/hidraw0"


DEVICE = os.environ.get("RUDAT_DEVICE") or find_device()
PORT = int(os.environ.get("RUDAT_PORT", "8090"))
TOKEN_FILE = os.environ.get("RUDAT_TOKEN_FILE", "/etc/rudat-api.token")
MIN_DB, MAX_DB, STEP_DB = 0.0, 90.0, 0.25
MAX_POINTS = 1000

SCPI, GET_MODEL, GET_SERIAL, READ_ATT, SET_ATT = 1, 40, 41, 18, 19

lock = threading.Lock()
state = {"running": None}


class DeviceError(Exception):
    pass


class Busy(Exception):
    pass


def transact(tx):
    """Send one 64-byte HID report and return the 64-byte reply."""
    report = bytes(tx) + bytes(64 - len(tx))
    try:
        fd = os.open(DEVICE, os.O_RDWR)
    except OSError as e:
        raise DeviceError("cannot open %s: %s" % (DEVICE, e.strerror))
    try:
        os.write(fd, b"\0" + report)
        ready, _, _ = select.select([fd], [], [], 2)
        if not ready:
            raise DeviceError("no reply from attenuator")
        rx = os.read(fd, 64)
    finally:
        os.close(fd)
    if not rx or rx[0] != tx[0]:
        raise DeviceError("unexpected reply to command %d" % tx[0])
    return rx


def scpi(cmd):
    """Send an SCPI command and return its reply text."""
    if len(cmd) > 63:
        raise ValueError("SCPI command longer than 63 characters")
    rx = transact([SCPI] + list(cmd.encode("ascii")))
    reply = rx[1:].split(b"\0")[0].decode("ascii", errors="replace").strip()
    if reply.startswith("-99"):
        raise ValueError("device does not know %s" % cmd)
    return reply


def scpi_set(cmd):
    """Send an SCPI setting that must answer "1"."""
    reply = scpi(cmd)
    if reply != "1":
        raise DeviceError("%s returned %r" % (cmd, reply))


def read_text(code):
    return transact([code])[1:].split(b"\0")[0].decode(errors="replace")


def read_db():
    rx = transact([READ_ATT])
    return rx[1] + rx[2] / 4.0


def set_db(db):
    whole = int(db)
    transact([SET_ATT, whole, int(round((db - whole) * 4))])
    return read_db()


def check_db(value, name="db"):
    try:
        db = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % name)
    if not MIN_DB <= db <= MAX_DB:
        raise ValueError("%s must be between %g and %g" % (name, MIN_DB, MAX_DB))
    if abs(db / STEP_DB - round(db / STEP_DB)) > 1e-9:
        raise ValueError("%s must be a multiple of %g" % (name, STEP_DB))
    return db


def check_int(value, name, low, high):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError("%s must be an integer from %d to %d" % (name, low, high))
    return value


def program_hop(body):
    points = body.get("points")
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_POINTS:
        raise ValueError("points must be a list of 1 to %d items" % MAX_POINTS)
    direction = check_int(body.get("direction", 0), "direction", 0, 2)
    checked = [(check_db(p.get("db"), "points[%d].db" % i),
                check_int(p.get("dwell_ms"), "points[%d].dwell_ms" % i, 1, 3600000))
               for i, p in enumerate(points) if isinstance(p, dict)]
    if len(checked) != len(points):
        raise ValueError("every point must be an object with db and dwell_ms")

    def action():
        scpi_set(":HOP:POINTS:%d" % len(checked))
        scpi_set(":HOP:DIRECTION:%d" % direction)
        for i, (db, dwell) in enumerate(checked):
            scpi_set(":HOP:POINT:%d" % i)
            scpi_set(":HOP:DWELL_UNIT:M")
            scpi_set(":HOP:DWELL:%d" % dwell)
            scpi_set(":HOP:ATT:%g" % db)
        return {"programmed": "hop", "points": len(checked), "direction": direction}
    return action


def program_sweep(body):
    direction = check_int(body.get("direction", 0), "direction", 0, 2)
    start = check_db(body.get("start_db"), "start_db")
    stop = check_db(body.get("stop_db"), "stop_db")
    step = check_db(body.get("step_db"), "step_db")
    dwell = check_int(body.get("dwell_ms"), "dwell_ms", 1, 3600000)
    if step == 0:
        raise ValueError("step_db must be at least %g" % STEP_DB)

    def action():
        scpi_set(":SWEEP:DIRECTION:%d" % direction)
        scpi_set(":SWEEP:DWELL_UNIT:M")
        scpi_set(":SWEEP:DWELL:%d" % dwell)
        scpi_set(":SWEEP:START:%g" % start)
        scpi_set(":SWEEP:STOP:%g" % stop)
        scpi_set(":SWEEP:STEPSIZE:%g" % step)
        return {"programmed": "sweep", "start_db": start, "stop_db": stop,
                "step_db": step, "dwell_ms": dwell, "direction": direction}
    return action


def program_startup(body):
    mode = body.get("mode")
    if mode not in ("L", "F", "N"):
        raise ValueError('mode must be "L" (last), "F" (fixed) or "N" (default, maximum)')
    db = check_db(body["db"]) if "db" in body else None
    if mode == "F" and db is None:
        raise ValueError('mode "F" needs db')

    def action():
        if db is not None:
            scpi_set(":STARTUPATT:VALUE:%g" % db)
        scpi_set(":STARTUPATT:INDICATOR:%s" % mode)
        return read_startup()
    return action


def read_startup():
    return {"mode": scpi(":STARTUPATT:INDICATOR?"), "db": float(scpi(":STARTUPATT:VALUE?"))}


def start(kind):
    def action():
        scpi_set(":%s:MODE:ON" % kind.upper())
        state["running"] = kind
        return {"running": kind}
    return action


def stop():
    kind = state["running"]
    if kind:
        # Any command stops a running sequence; this one also confirms it.
        scpi_set(":%s:MODE:OFF" % kind.upper())
    state["running"] = None
    return {"running": None, "db": read_db()}


def idle(action):
    """Refuse device access while a sequence runs, so a read does not stop it."""
    def wrapped():
        if state["running"]:
            raise Busy("%s sequence is running; POST /api/stop first" % state["running"])
        return action()
    return wrapped


def set_attenuation(db):
    def action():
        state["running"] = None
        return {"requested_db": db, "db": set_db(db)}
    return action


def raw_scpi(body):
    cmd = body.get("cmd")
    if not isinstance(cmd, str) or not cmd.startswith(":"):
        raise ValueError('cmd must be an SCPI string starting with ":"')

    def action():
        state["running"] = None
        return {"cmd": cmd, "reply": scpi(cmd)}
    return action


class Handler(BaseHTTPRequestHandler):
    server_version = "rudat-api/2"

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if self.headers.get("Authorization", "") == "Bearer " + self.server.token:
            return True
        self.reply(401, {"error": "missing or wrong token"})
        return False

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("body must be a JSON object")
        return data

    def run(self, make_action):
        try:
            action = make_action()
        except (ValueError, KeyError, TypeError) as e:
            self.reply(400, {"error": str(e)})
            return
        try:
            with lock:
                self.reply(200, action())
        except Busy as e:
            self.reply(409, {"error": str(e)})
        except ValueError as e:
            self.reply(400, {"error": str(e)})
        except DeviceError as e:
            self.reply(503, {"error": str(e)})

    def do_GET(self):
        if not self.authorized():
            return
        routes = {
            "/api/status": lambda: lambda: {"running": state["running"]},
            "/api/attenuation": lambda: idle(lambda: {"db": read_db()}),
            "/api/startup": lambda: idle(read_startup),
            "/api/info": lambda: idle(lambda: {
                "model": read_text(GET_MODEL), "serial": read_text(GET_SERIAL),
                "firmware": scpi(":FIRMWARE?"),
                "min_db": MIN_DB, "max_db": MAX_DB, "step_db": STEP_DB}),
        }
        if self.path in routes:
            self.run(routes[self.path])
        else:
            self.reply(404, {"error": "not found"})

    def do_PUT(self):
        if not self.authorized():
            return
        routes = {
            "/api/attenuation": lambda: set_attenuation(check_db(self.body().get("db"))),
            "/api/startup": lambda: idle(program_startup(self.body())),
            "/api/hop": lambda: idle(program_hop(self.body())),
            "/api/sweep": lambda: idle(program_sweep(self.body())),
        }
        if self.path in routes:
            self.run(routes[self.path])
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.authorized():
            return
        routes = {
            "/api/attenuation": lambda: set_attenuation(check_db(self.body().get("db"))),
            "/api/startup/store": lambda: idle(lambda: (scpi_set(":LASTATT:STORE:INITIATE"),
                                                         {"stored_db": read_db()})[1]),
            "/api/hop/start": lambda: idle(start("hop")),
            "/api/sweep/start": lambda: idle(start("sweep")),
            "/api/stop": lambda: stop,
            "/api/scpi": lambda: raw_scpi(self.body()),
        }
        if self.path in routes:
            self.run(routes[self.path])
        else:
            self.reply(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)


def main():
    with open(TOKEN_FILE) as f:
        token = f.read().strip()
    if len(token) < 16:
        raise SystemExit("token in %s is missing or too short" % TOKEN_FILE)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.token = token
    print("rudat-api listening on port %d, device %s" % (PORT, DEVICE), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
