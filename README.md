# rudat-http-api

A small HTTP API for **Mini-Circuits RUDAT USB programmable attenuators**, so that any application on the network can set and read the attenuation. It runs on the Linux machine the attenuator is plugged into, for example a Raspberry Pi or an OpenWrt-based LoRaWAN gateway.

- One Python file, standard library only, no Mini-Circuits DLL
- Talks to the attenuator directly through Linux `hidraw`
- Set and read attenuation, verified by reading it back
- Start-up attenuation mode, hop sequences and sweeps run by the attenuator itself
- Raw SCPI passthrough for anything else in the manual
- Bearer-token authentication

It was written to change the RF path loss between a LoRaWAN end device and a gateway while testing ADR (adaptive data rate).

## Tested with

| | |
|---|---|
| Attenuator | RUDAT-6000-90 (0–90 dB, 0.25 dB steps), firmware `F6` |
| Host | Raspberry Pi 2 Model B, ChirpStack Gateway OS 4.12 (OpenWrt 24.10), Python 3.11 |

Other single-channel RUDAT, RCDAT and ZVVA models use the same commands, but have not been tried. Check the range and the firmware requirements in the programming manual. Multi-channel models (RC4DAT, RC8DAT) are not supported.

## Quick start

```sh
# on the machine with the attenuator
python3 rudat_api.py            # needs /etc/rudat-api.token, see Installation

# from anywhere on the network
TOKEN=$(cat /etc/rudat-api.token)
curl -H "Authorization: Bearer $TOKEN" http://HOST:8090/api/attenuation
curl -H "Authorization: Bearer $TOKEN" -X PUT -d '{"db": 30.25}' http://HOST:8090/api/attenuation
```

```json
{"db": 90.0}
{"requested_db": 30.25, "db": 30.25}
```

The `db` value returned by `PUT` is read back from the attenuator, not just echoed.

## API

All requests need `Authorization: Bearer <token>`. Bodies and replies are JSON.

### Attenuation

| Method and path | Body | Reply |
|---|---|---|
| `GET /api/info` | – | Model, serial number, firmware, range |
| `GET /api/status` | – | `{"running": null}`, `"hop"` or `"sweep"`, without touching the device |
| `GET /api/attenuation` | – | `{"db": 90.0}` |
| `PUT /api/attenuation` | `{"db": 30.25}` | `{"requested_db": 30.25, "db": 30.25}` |

### Start-up attenuation

What the attenuator does when DC power is applied.

| Method and path | Body | Reply |
|---|---|---|
| `GET /api/startup` | – | `{"mode": "N", "db": 0.0}` |
| `PUT /api/startup` | `{"mode": "F", "db": 30}` | The new setting, read back |
| `POST /api/startup/store` | – | Stores the current attenuation for mode `L` |

| Mode | Meaning |
|---|---|
| `N` | Factory default, maximum attenuation |
| `F` | Fixed value given in `db` |
| `L` | Last value. Call `/api/startup/store` before power-off, or the attenuator starts at maximum |

### Hop sequences and sweeps

The attenuator runs these on its own, with dwell times down to about 600 µs. The API takes dwell times in milliseconds.

| Method and path | Body |
|---|---|
| `PUT /api/hop` | `{"direction": 0, "points": [{"db": 30, "dwell_ms": 500}, {"db": 40, "dwell_ms": 500}]}` |
| `PUT /api/sweep` | `{"direction": 0, "start_db": 0, "stop_db": 30, "step_db": 0.25, "dwell_ms": 100}` |
| `POST /api/hop/start`, `POST /api/sweep/start` | – |
| `POST /api/stop` | – returns the attenuation the sequence stopped at |

- `direction`: `0` forward, `1` backward, `2` forward and back.
- A hop sequence has 1 to 1000 points.
- **Any command sent to the attenuator stops a running sequence**, even a read. While a sequence runs, the API therefore refuses device reads with `409`. Only `GET /api/status`, `POST /api/stop`, setting the attenuation and raw SCPI are accepted, and the last two end the sequence.

### Raw SCPI

`POST /api/scpi` with `{"cmd": ":HOP:POINTS?"}` sends any command from the programming manual and returns `{"cmd": ":HOP:POINTS?", "reply": "3"}`.

### Status codes

| Code | Meaning |
|---|---|
| 200 | OK |
| 400 | Invalid value or JSON, or an SCPI command the attenuator does not know |
| 401 | Missing or wrong token |
| 409 | A sequence is running, `POST /api/stop` first |
| 503 | Attenuator not found, not answering, or it rejected the setting |

## Client

`examples/client.py` is a command-line client, also standard library only:

```sh
export RUDAT_URL=http://HOST:8090
export RUDAT_TOKEN=...
python examples/client.py info
python examples/client.py set 45.5
python examples/client.py steps 90 60 5 10    # 90, 85, ... 60 dB, 10 s each
```

Stepping from your own program keeps you aware of the attenuation at every moment. A hop sequence has more precise timing, but cannot be read while it runs.

## Installation

### OpenWrt

```sh
opkg update
opkg install python3-light python3-email python3-urllib python3-logging python3-codecs
mkdir -p /usr/lib/rudat-api
cp rudat_api.py /usr/lib/rudat-api/
cp openwrt/rudat-api /etc/init.d/rudat-api
chmod 755 /etc/init.d/rudat-api
/etc/init.d/rudat-api enable
/etc/init.d/rudat-api start
```

The service creates a random token in `/etc/rudat-api.token` on first start. To keep the files across `sysupgrade`, add them to `/etc/sysupgrade.conf`:

```text
/usr/lib/rudat-api/rudat_api.py
/etc/init.d/rudat-api
/etc/rudat-api.token
```

The port has to be reachable through the firewall, for example by being in the `lan` zone. Do not open it on `wan`.

### Other Linux with systemd

Not tested yet.

```sh
sudo mkdir -p /opt/rudat-http-api
sudo cp rudat_api.py /opt/rudat-http-api/
sudo cp systemd/rudat-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rudat-api
```

The service runs as root, which is the simplest way to reach `/dev/hidraw*`. To run it as another user, give that user access to the device with a udev rule matching vendor ID `20ce`.

### Configuration

| Variable | Default |
|---|---|
| `RUDAT_DEVICE` | First `hidraw` node with Mini-Circuits vendor ID `20CE`, otherwise `/dev/hidraw0` |
| `RUDAT_PORT` | `8090` |
| `RUDAT_TOKEN_FILE` | `/etc/rudat-api.token` |

New token: delete the token file and restart the service.

## Security

- The token is sent in clear text over HTTP. Use the API only on a trusted network or through a VPN.
- Raw SCPI can do anything the attenuator can, including persistent settings.
- One attenuator per server instance.

## How it talks to the attenuator

The attenuator is a USB HID device (vendor `20ce`). Every command is a 64-byte report; the first byte selects the command.

| Byte 0 | Command | Reply |
|---|---|---|
| `40` | Get model name | ASCII from byte 1, zero-terminated |
| `41` | Get serial number | ASCII from byte 1, zero-terminated |
| `18` | Read attenuation | byte 1 = whole dB, byte 2 = quarter steps |
| `19` | Set attenuation | byte 1 = whole dB, byte 2 = quarter steps |
| `1` | Send SCPI command | ASCII command from byte 1, reply from byte 1 |

Sources: Mini-Circuits *Programming Manual 6 – Programmable Attenuators*, chapter 2 (SCPI) and chapter 5 (USB interrupt codes). The manual is available on the product pages at minicircuits.com. Codes `18` and `19` are used as in existing open-source drivers.

## License

MIT, see [LICENSE](LICENSE).

Not affiliated with or endorsed by Mini-Circuits. Mini-Circuits, RUDAT, RCDAT and ZVVA are names of Mini-Circuits.
