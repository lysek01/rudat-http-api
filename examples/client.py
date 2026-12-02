#!/usr/bin/env python3
"""Command-line client for rudat-http-api. Standard library only.

    export RUDAT_URL=http://192.0.2.10:8090
    export RUDAT_TOKEN=...            # contents of /etc/rudat-api.token
    python client.py info
    python client.py get
    python client.py set 30.25
    python client.py steps 90 60 5 10 # 90, 85, ... 60 dB, 10 s each, from this program
    python client.py status
    python client.py stop
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request


def call(method, path, body=None):
    url = os.environ.get("RUDAT_URL", "http://127.0.0.1:8090").rstrip("/") + "/api" + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + os.environ["RUDAT_TOKEN"],
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit("HTTP %d: %s" % (e.code, e.read().decode()))


def set_db(db):
    reply = call("PUT", "/attenuation", {"db": db})
    if reply["db"] != db:
        raise SystemExit("asked for %g dB, attenuator reports %g dB" % (db, reply["db"]))
    return reply


def main(argv):
    if not argv:
        raise SystemExit(__doc__)
    cmd, args = argv[0], argv[1:]
    if cmd == "info":
        print(json.dumps(call("GET", "/info"), indent=2))
    elif cmd == "get":
        print(call("GET", "/attenuation")["db"])
    elif cmd == "set":
        print(set_db(float(args[0]))["db"])
    elif cmd == "status":
        print(call("GET", "/status"))
    elif cmd == "stop":
        print(call("POST", "/stop"))
    elif cmd == "steps":
        start, stop, step, dwell = float(args[0]), float(args[1]), float(args[2]), float(args[3])
        sign = -1 if stop < start else 1
        db = start
        while (db - stop) * sign <= 0:
            set_db(db)
            print("%s  %g dB" % (time.strftime("%H:%M:%S"), db), flush=True)
            time.sleep(dwell)
            db += sign * abs(step)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
