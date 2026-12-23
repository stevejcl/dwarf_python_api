"""Information collection for a Dwarf model the library doesn't know yet.

Run it from the root of the dwarf_python_api repo.

    python draco_probe.py ble                    # Bluetooth: name, services, characteristics
    python draco_probe.py ble --list             # print every device seen (nothing saved)
    python draco_probe.py ble --name "XXXX"      # force a device, by its exact name
    python draco_probe.py net --ip 192.168.1.42  # ports, HTTP API, WebSocket state, FTP folders
    python draco_probe.py modes --ip 192.168.1.42            # every possible value, mode by mode
    python draco_probe.py modes --ip 192.168.1.42 --modes 1,2,11

`ble` and `net` are read-only: nothing moves, no photo is taken and no setting
is changed (the only WebSocket commands sent are 16405, device state, and
14011, motor position). `modes` switches the shooting mode, because the HTTP
API gives a mode's values reliably only once it is active; the telescope may
move, no photo is taken.
Each run writes probe_<ble|net|modes>_<date>.json. Passwords, Wi-Fi names, serial
number, MAC addresses and coordinates are masked in the HTTP part; the raw
WebSocket messages can't be fully checked, so send the file privately.
"""
import argparse
import asyncio
import json
import re
import socket
import time
from datetime import datetime
from ftplib import FTP

from decode_pcap import _name, decode_raw, ws_packet

PORTS = {21: "FTP", 22: "SSH", 80: "HTTP files", 554: "RTSP", 8082: "HTTP API",
         8092: "MJPEG", 9900: "WebSocket"}
SECRET = re.compile(r"pwd|psd|pass|ssid|^sn$|serial|mac(address)?$|^lat|^lon|^lng|latitude|longitude", re.I)
CLIENT_ID = "0000DAF2-0000-1000-8000-00805F9B34FB"
KNOWN_MODES = [1, 2, 3, 4, 5, 8, 9, 10]
BLE_CHAR = "00009999-0000-1000-8000-00805f9b34fb"


def redact(value, secrets):
    """Mask sensitive keys; the masked strings are added to `secrets`."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if SECRET.search(str(k)) and not isinstance(v, (dict, list)):
                if isinstance(v, str) and len(v) >= 4:
                    secrets.add(v)
                out[k] = "***" if v not in (None, "") else v
            else:
                out[k] = redact(v, secrets)
        return out
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    return value


def save(kind, report, secrets=()):
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    for s in sorted(secrets, key=len, reverse=True):
        text = text.replace(json.dumps(s, ensure_ascii=False)[1:-1], "***")
    name = f"probe_{kind}_{datetime.now():%Y%m%d_%H%M%S}.json"
    with open(name, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\n>>> Report written: {name}")


# --- Bluetooth -------------------------------------------------------------

async def probe_ble(args):
    from bleak import BleakClient, BleakScanner

    print("Bluetooth scan (15 s)...")
    found = await BleakScanner.discover(timeout=15, return_adv=True)
    picked = []
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        uuids = [u.lower() for u in adv.service_uuids]
        if args.list:
            print(f"  {name or '(no name)':<30} rssi={adv.rssi} {uuids}")
        match = name == args.name if args.name else (
            re.search("dwarf|draco", name, re.I) or any("daf" in u[:8] for u in uuids))
        if match:
            picked.append((dev, adv, name, uuids))
    if args.list:
        return
    if not picked:
        print("No Dwarf recognised. Run again with --list, find the telescope, then use --name.")
        return

    report = {"devices": []}
    for dev, adv, name, uuids in picked:
        print(f"\n{name}: advertised services {uuids}")
        entry = {"name": name, "advertised_services": uuids,
                 "manufacturer_ids": list(adv.manufacturer_data), "services": []}
        report["devices"].append(entry)
        try:
            async with BleakClient(dev, timeout=20) as client:
                for service in client.services:
                    chars = [{"uuid": c.uuid, "properties": list(c.properties)}
                             for c in service.characteristics]
                    entry["services"].append({"uuid": service.uuid, "characteristics": chars})
                    print(f"  service {service.uuid}")
                    for c in chars:
                        print(f"    char  {c['uuid']}  {','.join(c['properties'])}")
                entry["system_info"] = await ble_system_info(client)
        except Exception as e:
            entry["error"] = f"{type(e).__name__}: {e}"
        print("  system info:", entry.get("system_info"), entry.get("error", ""))
    save("ble", report)


async def ble_system_info(client):
    """BLE command 7 (read-only): protocol version, model, firmware."""
    import dwarf_python_api.proto.ble_pb2 as ble
    from dwarf_ble_connect.lib.dwarf_protocol_ble import create_packet_ble

    frames = []
    try:
        await client.start_notify(BLE_CHAR, lambda _c, data: frames.append(bytes(data)))
        await client.write_gatt_char(BLE_CHAR, create_packet_ble(7, ble.ReqGetsysteminfo(cmd=7)))
        await asyncio.sleep(4)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    out = []
    for f in frames:
        if len(f) < 12 or f[2] != 7:
            out.append({"cmd": f[2] if len(f) > 2 else None, "bytes": len(f)})
            continue
        res = ble.ResGetsysteminfo()
        try:
            res.ParseFromString(f[9:9 + f[7] * 256 + f[8]])
            out.append({"cmd": 7, "code": res.code, "protocol_version": res.protocol_version,
                        "device": res.device, "firmware": res.dwarf_ota_version})
        except Exception as e:
            out.append({"cmd": 7, "error": str(e), "bytes": len(f)})
    return out or "no reply"


# --- network ---------------------------------------------------------------

def http(method, ip, path, body=None):
    import requests
    try:
        r = requests.request(method, f"http://{ip}:8082{path}", json=body, timeout=15)
    except requests.RequestException as e:
        return {"error": type(e).__name__}
    try:
        return {"status": r.status_code, "json": r.json()}
    except ValueError:
        return {"status": r.status_code, "text": r.text[:500]}


def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes(out + bytes([n]))


def packet(module, cmd, data=b""):
    """WsPacket request: version 1.20, device_id 4, as the library sends for every model."""
    fields = ((1, 1), (2, 20), (3, 4), (4, module), (5, cmd))
    head = b"".join(varint(n << 3) + varint(v) for n, v in fields)
    cid = CLIENT_ID.encode()
    return head + b"\x3a" + varint(len(data)) + data + b"\x42" + varint(len(cid)) + cid


def get_params(ip, mode, secrets):
    """Full catalogue of a mode: possible values, ranges, param_id, current values."""
    return redact(http("POST", ip, "/shootingMode/getParamAndSetting", {"modeId": mode}), secrets)


async def probe_ws(ip, seconds, secrets):
    """Returns (WebSocket messages, HTTP parameters read while the WebSocket is open)."""
    from websockets.client import connect

    messages, seen = [], {}
    async with connect(f"ws://{ip}:9900", ping_interval=None, max_size=None) as ws:
        for p in (packet(14, 16405), packet(6, 14011, b"\x08\x01"), packet(6, 14011, b"\x08\x02")):
            await ws.send(p)
            await asyncio.sleep(0.5)
        modes = asyncio.create_task(asyncio.to_thread(
            lambda: {m: get_params(ip, m, secrets) for m in range(1, 21)}))
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(ws.recv(), left)
            except asyncio.TimeoutError:
                break
            except Exception as e:
                messages.append({"closed": f"{type(e).__name__}: {e}"})
                break
            p = ws_packet(raw) if isinstance(raw, bytes) else None
            if p is None:
                continue
            cmd, data = p.get(5, 0), p.get(7, b"")
            seen[cmd] = seen.get(cmd, 0) + 1
            if seen[cmd] > 5:  # repeated notifications: five examples are enough
                continue
            messages.append({
                "device_id": p.get(3), "version": f"{p.get(1)}.{p.get(2)}", "module": p.get(4),
                "cmd": cmd, "name": _name("DwarfCMD", cmd), "type": p.get(6, 0),
                "data": decode_raw(data), "hex": data.hex()})
        params = await modes
    return {"messages": messages, "counts": seen}, params


def probe_ftp(ip):
    out = {}
    try:
        with FTP() as ftp:
            ftp.connect(ip, 21, timeout=10)
            ftp.login("Anonymous", "")
            for folder in ["/"] + [f"/{n.strip('/')}" for n in ftp.nlst("/")][:20]:
                try:
                    out[folder] = ftp.nlst(folder)[:15]
                except Exception as e:
                    out[folder] = f"{type(e).__name__}: {e}"
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def probe_net(args):
    ip, secrets, report = args.ip, set(), {}
    report["ports"] = {}
    for port, label in PORTS.items():
        try:
            socket.create_connection((ip, port), timeout=2).close()
            state = "open"
        except OSError as e:
            state = type(e).__name__
        report["ports"][f"{port} {label}"] = state
        print(f"port {port:<5} {label:<11} {state}")
    if "open" not in report["ports"].values():
        print("Nothing answers at this address: check the IP and the Wi-Fi network.")
        return

    print("HTTP API...")
    report["deviceInfo"] = redact(http("POST", ip, "/deviceInfo"), secrets)
    report["defaultParams"] = redact(http("GET", ip, "/getDefaultParamsConfig"), secrets)
    print(f"WebSocket, listening {args.seconds} s...")
    try:
        report["websocket"], report["modes"] = asyncio.run(probe_ws(ip, args.seconds, secrets))
        print(f"  {len(report['websocket']['counts'])} different messages")
    except Exception as e:
        report["websocket"] = {"error": f"{type(e).__name__}: {e}"}
        print("  failed:", report["websocket"]["error"])
    print("FTP folders...")
    report["ftp"] = probe_ftp(ip)

    info = report["deviceInfo"].get("json") or {}
    info = info.get("data") or {}
    print("deviceId =", info.get("deviceId"), "| deviceName =", info.get("deviceName"))
    save("net", report, secrets)


def describe(reply):
    """One line per camera: exposure and gain ranges found in a mode's reply."""
    data = (reply.get("json") or {}).get("data") or {}
    lines = []
    for cam in data.get("cameraParams") or []:
        special = cam.get("specialParams") or {}
        exp = [v.get("name") for v in (special.get("exp") or {}).get("values") or [] if isinstance(v, dict)]
        gain = (special.get("gain") or {}).get("values") or []
        others = [g.get("name") for g in cam.get("generalParams") or []]
        lines.append(f"  camera {cam.get('cameraId')}: {len(exp)} exposures"
                     + (f" ({exp[0]} to {exp[-1]})" if exp else "")
                     + f", {len(gain)} gains" + (f" ({gain[0]} to {gain[-1]})" if gain else "")
                     + f", others: {others}")
    return lines


def probe_modes(args):
    import os

    if not os.path.exists("config.py"):
        with open("config.py", "w") as f:
            f.write(f'DWARF_IP = "{args.ip}"\nDWARF_ID = "6"\nDWARF_UI = "True"\n'
                    f'CLIENT_ID = "{CLIENT_ID}"\nTIMEOUT_CMD = "30"\nLOG_FILE = "False"\n')
        print("config.py created")
    import dwarf_python_api.lib.my_logger  # noqa: F401  first, or the library's imports are circular
    from dwarf_python_api.get_config_data import get_config_data
    from dwarf_python_api.lib import dwarf_utils as du
    if get_config_data().get("ip") != args.ip:
        print(f"config.py holds another address ({get_config_data().get('ip')}): correct DWARF_IP or delete the file.")
        return

    secrets, report = set(), {"modes": {}}
    report["deviceInfo"] = redact(http("POST", args.ip, "/deviceInfo"), secrets)
    report["defaultParams"] = redact(http("GET", args.ip, "/getDefaultParamsConfig"), secrets)
    if "error" in report["deviceInfo"]:
        print("The HTTP API does not answer at this address.")
        return
    wanted = [int(m) for m in args.modes.split(",")] if args.modes else KNOWN_MODES
    summary = []
    try:
        report["master_lock"] = str(du.set_HostMaster())
        time.sleep(args.pause * 2)
        for mode in wanted:
            entered = du.perform_enter_shooting_mode(mode, 1 if mode == 1 else 2)
            reply = {}
            for _ in range(3):  # the first reads after a mode change can fail
                time.sleep(args.pause)
                reply = get_params(args.ip, mode, secrets)
                if (reply.get("json") or {}).get("data"):
                    break
            report["modes"][mode] = {"entered": bool(entered), "reply": reply}
            summary.append(f"mode {mode}: entered={bool(entered)} status={reply.get('status', reply.get('error'))}")
            summary += describe(reply)
    finally:
        try:
            du.perform_disconnect()
        finally:
            print("\n" + "\n".join(summary))
            save("modes", report, secrets)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    b = sub.add_parser("ble", help="Bluetooth identity and services")
    b.add_argument("--list", action="store_true", help="print every device seen, save nothing")
    b.add_argument("--name", help="exact Bluetooth name of the telescope")
    n = sub.add_parser("net", help="ports, HTTP API, WebSocket, FTP")
    n.add_argument("--ip", required=True, help="address of the telescope (its own hotspot: 192.168.88.1)")
    n.add_argument("--seconds", type=int, default=30, help="WebSocket listening time (default 30)")
    m = sub.add_parser("modes", help="every possible parameter value, mode by mode (switches modes)")
    m.add_argument("--ip", required=True, help="address of the telescope")
    m.add_argument("--modes", help="comma-separated mode ids (default: 1,2,3,4,5,8,9,10)")
    m.add_argument("--pause", type=float, default=3, help="seconds before each read (default 3)")
    args = ap.parse_args()
    if args.what == "ble":
        asyncio.run(probe_ble(args))
    elif args.what == "net":
        probe_net(args)
    else:
        probe_modes(args)


if __name__ == "__main__":
    main()
