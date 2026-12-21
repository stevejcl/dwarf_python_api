---
name: dwarf
description: Control a DWARF smart telescope (Dwarf II, Dwarf 3, Dwarf Mini) from the command line through stevejcl/dwarf_python_api - check it's reachable, read device info and camera parameters, set exposure/gain/filter, take photos, calibrate, GOTO a sky object or planet, autofocus, start/stop astro stacking, nudge the mount, list the album, join it to home Wi-Fi over Bluetooth, reboot. Use this whenever the user wants to talk to, test, poke, or script their telescope directly ("take a photo with the dwarf", "goto M31", "is the telescope reachable", "what's the gain set to", "try command 10037 on the hardware"), even if they don't say "CLI".
---

# DWARF telescope CLI

`scripts/dwarf.py` turns the library's functions into one-shot shell commands.
Each run prints exactly one JSON object on stdout (`{"command", "ok", ...}`)
and exits 0 when `ok` is true; the library's chatty logs go to stderr. The
upstream interactive menu (`main_v3.py`) waits on `input()` prompts, so use
this script instead.

## Running it

From the root of this repo, use a venv with the library installed in editable mode:

```bash
dwarf() { .venv/bin/python .claude/skills/dwarf/scripts/dwarf.py "$@"; }
dwarf ping 2>/dev/null
```

(Use a function, not `DWARF="..."; $DWARF`: zsh doesn't split variables into
words, so the variable form fails on macOS.)

If `.venv` is missing, create it:
`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -e .`
(the package declares no dependencies on purpose, so `requirements.txt` is needed).
Append `2>/dev/null` to keep output to the JSON; drop it when a command fails
and you need the library's log to see why.

Settings live in `~/.dwarf-cli/settings.json` (override with `DWARF_CLI_HOME`).
The first time, save the model and location; the IP defaults to the
telescope's own hotspot, `192.168.88.1`:

```bash
dwarf setup --model mini --lat 40.71 --lon -74.0 --tz America/New_York
dwarf setup --ip 192.168.1.42        # when it's on home Wi-Fi
dwarf --ip 192.168.1.42 info         # one-off override
```

Models: `dwarf2`, `dwarf3`, `mini`. The model picks the exposure table and the
`DWARF_ID` the library needs, so get it right (ask if unknown, or read
`deviceName` from `info`).

## Before anything that moves or shoots

1. `ping`: port 9900 must be open. If it isn't: the computer must be on the
   telescope's Wi-Fi (or the same LAN), and on macOS the terminal app needs
   Local Network permission (System Settings → Privacy & Security → Local
   Network).
2. Only one controller at a time. If another app (the phone app, Astro Dwarf, ...) is
   connected, commands can be refused or the other client kicked. Ask the user
   to disconnect the other app first.
3. `connect` once per power-on: it syncs time, timezone and location. Then
   give the firmware a few seconds before reading `params`.

The telescope is physical hardware outdoors. Motion (`goto`, `goto-solar`,
`move`, `home`, `park`, `calibrate`, `polar-align`), `reboot`, `poweroff` and `wifi` act on
the real device, so do them when the user asked for that action, not as a
side-effect of exploring. Read-only commands (`ping`, `info`, `state`,
`position`, `params`, `album`, `find`, `functions`, `show`) are always fine. Don't point at the
Sun unless the user explicitly asks and has a solar filter on.

## Commands

| Command | What it does |
|---|---|
| `ping` | Which ports answer (9900 control, 8082 HTTP, 8092 MJPEG, 80 files) |
| `info` | Identity over HTTP: name, serial, firmware, IPs, SD card. Passwords are redacted |
| `connect` | Host lock + time, timezone, location |
| `state` | Device state info (results land in the stderr log) |
| `position` | Motor angles from the encoders (yaw, pitch). Read-only. Code -14520 = unhomed (after power-on or a joystick stop); `home`, `park`, calibrate or a GOTO re-home. The Mini never reports rotation (no home sensor), so it counts as homed when pitch is homed |
| `params [--mode 1\|2]` | Live camera parameters and current values (1 photo, 2 astro) |
| `mode photo\|astro` | Enter a shooting mode; needed before that mode's settings and captures |
| `exposure VALUE [--camera wide] [--astro]` | By displayed name: `15`, `1/30`, `0.5` |
| `gain VALUE [--camera wide] [--astro]` | Displayed gain value, e.g. `60` |
| `filter vis\|astro\|duo [--astro]` | IR filter. In astro mode only `astro`/`duo` apply |
| `photo [--wide]` | Take one photo |
| `home` | Reset pitch against its end stop (and rotation on D2/D3), then go to the home pose calibration starts from. Run before `calibrate`, especially after power-on or a joystick move. The Mini's rotation has no home sensor and stays put |
| `park` | Reset pitch, then fold the barrel: lens straight down. Rotation stays put |
| `calibrate` / `stop-calibrate` | Plate-solve calibration. Needed before `goto` |
| `goto --ra 00:42:44 --dec +41:16:09 --name M31 [--goto-only]` | RA hours, Dec degrees (decimal or sexagesimal) |
| `goto-solar mercury…neptune\|moon\|sun` | Needs a saved location. Moon/Sun fail with -11531 if not visible |
| `stop-goto` | Stop slewing/tracking |
| `polar-align` / `stop-polar-align` | Start/stop the polar alignment routine (moves the mount) |
| `autofocus [--astro] [--infinity]` / `stop-autofocus` | Photo AF, astro AF, or fast infinity AF (needs one slow AF first) |
| `stack count N` / `stack start [--ir 1\|2]` / `stack stop` | Astro stacking; start needs a GOTO first (-11513 otherwise) |
| `move --angle 90 --speed 0.5 --seconds 1` | Joystick nudge: re-sends the stick every 0.1 s on one connection, then stops. Max 10 s. Angle 90 = up, 270 = down, 0/180 = sideways. Full speed for 3 s is roughly 45°. The stop unhomes the mount, so `home` + `calibrate` before the next `goto` |
| `light rgb\|indicator on\|off` | LEDs |
| `album [--media-type 6] [--limit 20]` | SD card listing: 1 = photos (newest first), 4 = astro sessions with annotations. Download a file with `curl http://<ip>/<downloadInfos[].path>` |
| `wifi --ssid NAME --pwd PASS [--select NAME]` | Bluetooth: join home Wi-Fi; saves the new IP. The telescope often switches without replying (hotspot and Bluetooth drop): then join the computer to that network and run `find --save` |
| `find [--save] [--subnet 192.168.1]` | Scan the local /24 for telescopes (port 9900 + deviceInfo) |
| `reboot --yes` / `poweroff --yes` | |
| `show` | Print the saved settings |
| `functions [--grep word]` | List every library function with signature, for `call` |
| `call FUNC [args…] [--kw name=value]` | Run any library function; args parsed as JSON |

A typical deep-sky run:

```bash
dwarf connect && dwarf mode astro && dwarf home
dwarf autofocus --infinity
dwarf exposure 1 --astro && dwarf gain 80 --astro && dwarf filter astro --astro
dwarf calibrate    # plate-solves from the home pose; needs clear sky
dwarf goto --ra 5:35:17 --dec -5:23:28 --name M42
dwarf exposure 15 --astro && dwarf gain 80 --astro
dwarf stack count 50 && dwarf stack start
```

Calibration and stacking keep going on the telescope after the command
returns. A one-shot process can't follow progress (the library only learns it
from notifications on an open connection), so check results with `album`, or
ask the user what the phone app shows.

## Reading results

- `ok: false` with `error` = the script refused or couldn't reach the device.
- `ok: false` with a negative `result` = the firmware answered with an error
  code. Common ones: -11511/-11505 needs calibration, -11513 needs a GOTO
  first, -11531 Sun/Moon not found, -15101 fast AF needs a slow AF first,
  -15106 exposure too long for autofocus (use 1/60 s or shorter in daylight),
  -14520 motor unhomed, -5 timeout (also used for "not activated"). For the full list see the `DwarfErrorCode`
  enum in `dwarf_python_api/proto/protocol.proto`.
- Many library functions return nothing and only log; `ok` is then false even
  if the command worked, so read the stderr log before concluding it failed.

## Experimenting with raw commands

For commands the table doesn't cover, find the function and call it:

```bash
dwarf functions --grep burst 2>/dev/null
dwarf call perform_set_burst_count_v3 5
dwarf call perform_goto 5.588 -5.391 M42 --kw goto_only=true
```

Use `call` for testing evidence gaps (e.g. whether 10037 sets the frame count)
and report what the stderr log shows, since that's where the replies appear.

The reply wait is 60 s by default (`setup --timeout N`); a command that never
gets a reply costs that long. (Tested on a Dwarf Mini: `connect` takes about
5 s, and the 13004 host lock was acknowledged via notification 15223, though
upstream reports no reply on some firmware.)

## Field notes (Dwarf Mini, firmware tested Dec 2026)

- A parked Mini points its lens straight down. `park` reproduces that pose.
- To see where the telescope points, take `photo --wide` and look at it: the
  tele camera's field is tiny, and indoors it often sees one blurred colour
  (a wall, blinds, a box in front of the lens) that tells you nothing.
- The tele camera can't focus on things a few metres away; for a sharp tele
  test shot, aim at something distant (out a window, outdoors).
- After a joystick `move`, `position` reports -14520 until `home` or `park`.
- `connect` takes about 5 s; the 13004 host lock was acknowledged via 15223.
