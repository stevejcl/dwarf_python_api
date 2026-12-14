#!/usr/bin/env python3
"""Manual horizon capture with the wide-angle camera of a Dwarf.

The Dwarf turns all round, one photo every 30 degrees, on one or more rows.
Turn the capture into a .hrz file with horizon_build_cmd.py.
"""

import argparse
import datetime
import json
import math
import os
import sys
import time
import zipfile
from ftplib import FTP, all_errors

sys.path.insert(0, os.getcwd())

import dwarf_python_api.lib.my_logger as log
from dwarf_python_api.lib import dwarf_utils as du
import dwarf_python_api.get_config_data

ROTATION, PITCH = 1, 2
MODELS = {"1": "dwarf2", "2": "dwarf3", "4": "mini"}
# Motor pitch at which the camera is level (Dwarf II not verified)
LEVEL_PITCH = {"dwarf2": 60.5, "dwarf3": 79.0, "mini": 93.0}
# Centre of the rotation (Dwarf II / 3): the turn goes on both sides of it
CENTER_YAW = {"dwarf2": 158.6, "dwarf3": 158.0}
# Usable rotation range measured on Dwarf 3
YAW_RANGE = {"dwarf3": (8.0, 308.0)}
# Mini: continuous rotation speed (measured: 2 s = 10, 4 s = 20, 18 s = 90 degrees)
MINI_DEG_PER_S = 5.0
VERSION = "1.0"
PHOTO_DIRS = ("/Normal_Photos", "/DWARF_II/Normal_Photos")

HELP = """
BEFORE YOU START
  - Never let the lenses sweep the Sun: capture only when the Sun cannot enter
    the field (overcast day, or Sun well away). Daylight is needed.
  - Set the Dwarf level on its spot, in alt-az mode (not on an EQ wedge).
  - Run from the folder holding config.py / config.ini (where
    connect_bluetooth_cmd.py was run), or add --ble.
  - Dwarf 3 and Dwarf Mini are tested. Dwarf II values are not verified.

USUAL CAPTURE
  python horizon_capture_cmd.py scan --spot garden --rows 3
      1. the motors are initialised and the camera set level
      2. turn the whole support so that the Dwarf faces due SOUTH (compass),
         then press Enter
      3. 12 photos per row, a few minutes per row
      4. Dwarf 3 / II only: you may then turn the support to face North to
         complete the back (s to skip)
  python horizon_build_cmd.py horizon_captures/<capture folder>

  The capture is a folder (capture.json + photos) and the same content as a .zip,
  which Astro Dwarf Session can import. Ctrl+C stops; photos taken are kept.

CHOOSING THE ROWS
  The first row is centred 10 degrees above the horizontal, then one every 20
  degrees: 2 rows see up to about 42 degrees, 3 rows up to 62. Use more rows for
  tall trees or close buildings.

TESTS AND ADJUSTMENTS
  check                 initialise and read the motor angles
  pitch 79 90           one photo at each motor pitch, to find the horizontal
                        (--pitch of scan overrides it; defaults: Dwarf 3 79,
                        Mini 93, Dwarf II 60.5)
  yaw 8 158 308         rotation test without photos (Dwarf 3 / II)
  turn 6 [--reverse]    continuous rotation for 6 s (Mini: about 30 degrees
                        to the left, to the right with --reverse)
  north --folder DIR    add the North photos to an existing capture

DWARF MINI
  Its rotation has no position: it is turned for a duration, always to the right,
  and the azimuths can drift by a few tens of degrees. horizon_build_cmd.py
  corrects this from the common points of the photos (OpenCV). The first photo
  gives South: aim it carefully.

common options go BEFORE the command:
  python horizon_capture_cmd.py --ble --model mini scan --spot garden
"""


def bluetooth_connect(select):
    from dwarf_ble_connect.lib.connect_direct_bluetooth import connect_ble_direct_dwarf

    ok = connect_ble_direct_dwarf(
        du.read_bluetooth_ble_psd() or "DWARF_12345678",
        du.read_bluetooth_ble_STA_ssid() or "",
        du.read_bluetooth_ble_STA_pwd() or "",
        select,
    )
    if not ok:
        sys.exit("Bluetooth connection failed.")


def wide_photos(ip):
    """Paths of the wide-angle photos on the Dwarf (anonymous FTP)."""
    found = set()
    with FTP() as ftp:
        ftp.connect(ip, timeout=10)
        ftp.login("Anonymous", "")
        for folder in PHOTO_DIRS:
            try:
                ftp.cwd(folder)
                names = ftp.nlst()
            except all_errors:
                continue
            found.update(f"{folder}/{n}" for n in names
                         if "WIDE" in n.upper() and n.lower().endswith(".jpg"))
    return found


def download(ip, remote, local):
    with FTP() as ftp:
        ftp.connect(ip, timeout=10)
        ftp.login("Anonymous", "")
        with open(local, "wb") as handle:
            ftp.retrbinary(f"RETR {remote}", handle.write)


def shoot(ip, local):
    before = wide_photos(ip)
    if not du.perform_takeWidePhoto():
        log.error("Photo refused")
        return None
    deadline = time.time() + 20
    while time.time() < deadline:
        time.sleep(1)
        new = wide_photos(ip) - before
        if new:
            time.sleep(1)  # let the Dwarf finish writing the file
            remote = sorted(new)[-1]
            download(ip, remote, local)
            return remote
    log.error("No new photo found on the Dwarf")
    return None


def position(motor):
    return du.perform_get_motor_position_full(motor)


def move(motor, target, speed=10):
    """Absolute move, then wait for it to settle. Returns the angle read (or None)."""
    if not du.perform_motor_run_to_v3(motor, target, speed):
        log.error(f"Motor {motor}: move to {target} refused")
        return None
    last = None
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(1)
        now = position(motor)
        if now is not None and last is not None and abs(now - last) < 0.2:
            break
        last = now
    time.sleep(1.5)  # let the vibrations die
    final = position(motor)
    if final is None or abs(final - target) > 1:
        log.warning(f"Motor {motor}: target {target} not reached, position read {final}")
    return final


def turn(seconds, speed, direction):
    """Continuous rotation for a duration (the Mini cannot turn to an angle).
    The stop is always sent, also on Ctrl+C."""
    asked = time.monotonic()
    stopped = False
    try:
        if not du.perform_motor_run_v3(ROTATION, speed, direction):
            sys.exit("Rotation refused: capture stopped.")
        answered = time.monotonic()
        time.sleep(seconds)
    finally:
        stopping = time.monotonic()
        stopped = du.perform_motor_stop_v3(ROTATION)
        if not stopped:
            print("STOP NOT CONFIRMED: if the Dwarf keeps turning, switch it off.", flush=True)
    if not stopped:
        sys.exit("Capture stopped.")
    # late answers make a timed turn longer than asked
    log.info(f"Turn: run answered in {answered - asked:.2f} s, stop in {time.monotonic() - stopping:.2f} s")
    time.sleep(1)


def rotate_mini(degrees):
    """Turns the Mini by `degrees` (positive = right), timed at 5 degrees/s."""
    if abs(degrees) < 0.1:
        return
    seconds = abs(degrees) / MINI_DEG_PER_S
    side = "right" if degrees > 0 else "left"
    print(f"Turning {abs(degrees):.0f} degrees {side} ({seconds:.0f} s)...", flush=True)
    turn(seconds, MINI_DEG_PER_S, degrees < 0)  # True = left


def scan_mini(ip, args, folder):
    """Full turn without reading the rotation: from South, always to the right."""
    level = LEVEL_PITCH["mini"] if args.pitch is None else args.pitch
    count = math.ceil(360 / args.step)
    step = 360 / count
    offsets = [round(i * step, 1) for i in range(count)]
    move(PITCH, level)
    input("Turn the support so that the Mini faces due SOUTH (compass), check that the Sun "
          "cannot enter the field, then press Enter...")
    os.makedirs(folder)
    prepare_camera()
    shots, current = [], 0.0
    for row in range(args.rows):
        pitch = level + args.first_row + row * args.row_step
        for offset in offsets if row % 2 == 0 else offsets[::-1]:
            if offset != current:
                rotate_mini(offset - current)
                current = offset
            pitch_read = move(PITCH, pitch)
            if pitch_read is None:
                sys.exit("Pitch not readable: capture stopped.")
            name = f"{len(shots):02d}.jpg"
            remote = shoot(ip, os.path.join(folder, name))
            shots.append({"file": name if remote else None, "remote": remote,
                          "azimuth": round((180 + offset) % 360, 1), "azimuth_measured": False,
                          "pitch_target": pitch, "pitch_read": pitch_read,
                          "altitude": round(pitch_read - level, 1)})
            with open(os.path.join(folder, "capture.json"), "w", encoding="utf-8") as handle:
                json.dump({"model": "mini", "spot": args.spot, "level_pitch": level,
                           "shots": shots}, handle, indent=2)
            print(f"{len(shots)}/{count * args.rows} azimuth={shots[-1]['azimuth']}", flush=True)
    # back to South by the shortest way
    rotate_mini(360 - current if current > 180 else -current)
    print(f"Capture in {os.path.abspath(folder)}")


def write_zip(folder):
    """The same content as the folder, in one file (Astro Dwarf Session imports it)."""
    if not os.path.isfile(os.path.join(folder, "capture.json")):
        return
    target = os.path.normpath(folder) + ".zip"
    with zipfile.ZipFile(target, "w") as archive:
        for name in sorted(os.listdir(folder)):
            if name == "capture.json" or name.lower().endswith(".jpg"):
                archive.write(os.path.join(folder, name), name)
    print(f"Zip: {os.path.abspath(target)}")


def home(model):
    """Motor homing. The Mini has no rotation stop."""
    if model != "mini" and not du.motor_action(5):
        sys.exit("Rotation motor initialisation failed.")
    if not du.motor_action(6):
        sys.exit("Pitch motor initialisation failed.")
    time.sleep(2)


def prepare_camera():
    du.perform_time()
    du.perform_timezone()
    du.perform_enter_photo_mode()
    time.sleep(1)
    du.perform_open_widecamera()
    time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ble", action="store_true", help="connect by Bluetooth first")
    parser.add_argument("--select", default="", help="exact Dwarf name if several are around")
    parser.add_argument("--model", choices=sorted(MODELS.values()), help="default: read in config.py")
    parser.add_argument("--out", default="horizon_captures", help="where captures go")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    s = sub.add_parser("scan", help="the capture: a full turn with photos")
    s.add_argument("--spot", default="spot", help="name of the place, e.g. garden")
    s.add_argument("--rows", type=int, default=3, help="number of rows, from the horizontal up (default 3)")
    s.add_argument("--first-row", type=float, default=10.0,
                   help="height of the first row centre above the horizontal, degrees")
    s.add_argument("--row-step", type=float, default=20.0, help="degrees between rows")
    s.add_argument("--pitch", type=float, help="motor pitch of the horizontal (default: per model)")
    s.add_argument("--step", type=float, default=30.0, help="degrees between photos (default 30)")
    s.add_argument("--yaw-center", type=float, help="centre motor angle (Dwarf 3: 158)")
    s.add_argument("--no-north", action="store_true", help="do not offer the North photos")
    n = sub.add_parser("north", help="add the North photos to a capture (Dwarf 3 / II)")
    n.add_argument("--folder", required=True, help="capture folder (with capture.json)")
    sub.add_parser("check", help="initialise and read the motor angles")
    p = sub.add_parser("pitch", help="one photo at each motor pitch")
    p.add_argument("angles", type=float, nargs="+")
    y = sub.add_parser("yaw", help="rotation test without photos (Dwarf 3 / II)")
    y.add_argument("angles", type=float, nargs="+")
    t = sub.add_parser("turn", help="continuous rotation for N seconds (Mini test)")
    t.add_argument("seconds", type=float)
    t.add_argument("--speed", type=float, default=5.0, choices=[1.0, 5.0, 10.0])
    t.add_argument("--reverse", action="store_true", help="turn right instead of left")
    args = parser.parse_args()
    print(f"horizon_capture_cmd {VERSION}", flush=True)

    if args.ble:
        bluetooth_connect(args.select)

    config = dwarf_python_api.get_config_data.get_config_data()
    ip = config.get("ip")
    model = args.model or MODELS.get(str(config.get("dwarf_id")))
    if not ip or not model:
        sys.exit("Unknown IP or model: run with --ble, or give --model.")
    log.info(f"Dwarf {model} at {ip}")

    folder = os.path.join(args.out, f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{model}_{getattr(args, 'spot', args.command)}")
    shots = []
    center = None
    previous = {}
    if args.command == "north":
        folder = args.folder
        with open(os.path.join(folder, "capture.json"), encoding="utf-8") as handle:
            previous = json.load(handle)
        shots = previous["shots"]
        args.spot = previous.get("spot")
    north = []  # pitches to repeat once the support faces North
    try:
        du.set_HostMaster()
        home(model)

        if args.command == "scan" and model == "mini":
            scan_mini(ip, args, folder)
            return

        if args.command == "check":
            log.info(f"Rotation read: {position(ROTATION)}")
            log.info(f"Pitch read: {position(PITCH)}")
            return

        if args.command == "yaw":
            for angle in args.angles:
                print(f"Asked {angle} -> read {move(ROTATION, angle)}", flush=True)
            return

        if args.command == "turn":
            if not 0 < args.seconds <= 20:
                sys.exit("Duration between 0 and 20 seconds.")
            turn(args.seconds, args.speed, not args.reverse)
            return

        os.makedirs(folder, exist_ok=args.command == "north")
        prepare_camera()

        if args.command == "pitch":
            targets = [(None, angle) for angle in args.angles]
        elif args.command == "north":
            level = LEVEL_PITCH[model]
            center = previous["yaw_center"]
            targets = []
            north = sorted({shot["pitch_target"] for shot in shots})
        else:
            level = LEVEL_PITCH[model] if args.pitch is None else args.pitch
            count = math.ceil(360 / args.step)
            center = args.yaw_center
            if center is None:
                center = CENTER_YAW.get(model)
            if center is None:
                center = position(ROTATION)
            if center is None:
                sys.exit("Rotation not readable: give --yaw-center (see 'check').")
            move(ROTATION, center)
            move(PITCH, level)
            input("Turn the support so that the Dwarf faces due SOUTH (compass), check that "
                  "the Sun cannot enter the field, then press Enter...")
            # e.g. 30 degree step: 5 positions on one side of the centre, 6 on the other
            start = center - ((count - 1) // 2) * args.step
            yaws = [start + i * args.step for i in range(count)]
            if model in YAW_RANGE and args.yaw_center is None:
                low, high = YAW_RANGE[model]
                yaws = [low + i * (high - low) / (count - 1) for i in range(count)]
            targets = []
            for row in range(args.rows):
                # back and forth: the next row starts where this one ends
                sweep = yaws if row % 2 == 0 else yaws[::-1]
                targets += [(yaw, level + args.first_row + row * args.row_step) for yaw in sweep]
            if model in YAW_RANGE and not args.no_north:
                north = [level + args.first_row + row * args.row_step for row in range(args.rows)]

        main_count = len(targets)
        targets = targets + [(center, pitch) for pitch in north]
        first = len(shots)
        for step, (yaw, pitch) in enumerate(targets):
            index = first + step
            facing = 180  # azimuth faced in the centre position
            if step >= main_count:
                facing = 0
                if step == main_count:
                    move(ROTATION, center)
                    answer = input("Turn the support by 180 degrees, due NORTH (compass), "
                                   "then press Enter (s = skip)...")
                    if answer.strip().lower() == "s":
                        break
            yaw_read = move(ROTATION, yaw) if yaw is not None else position(ROTATION)
            if yaw is not None and yaw_read is None:
                log.error(f"Rotation {yaw} refused: no photo")
                continue
            pitch_read = move(PITCH, pitch)
            if pitch_read is None:
                break
            name = f"{index:02d}.jpg"
            remote = shoot(ip, os.path.join(folder, name))
            shots.append({"file": name if remote else None, "remote": remote,
                          "yaw_target": yaw, "yaw_read": yaw_read,
                          # increasing motor angle = turning left; centre = South
                          "azimuth": None if center is None or yaw_read is None
                          else round((facing - (yaw_read - center)) % 360, 1),
                          "pitch_target": pitch, "pitch_read": pitch_read,
                          "altitude": None if args.command == "pitch"
                          else round(pitch_read - level, 1)})
            with open(os.path.join(folder, "capture.json"), "w", encoding="utf-8") as handle:
                json.dump({"model": model, "spot": getattr(args, "spot", None),
                           "level_pitch": None if args.command == "pitch" else level,
                           "yaw_center": center, "azimuth_center": None if center is None else 180,
                           "shots": shots}, handle, indent=2)
            log.info(f"{step + 1}/{len(targets)} rotation={yaw_read} pitch={pitch_read}")
        log.success(f"Capture in {os.path.abspath(folder)}")
    finally:
        if args.command in ("scan", "north", "pitch"):
            write_zip(folder)
        du.perform_disconnect()


if __name__ == "__main__":
    main()
