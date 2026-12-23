# Dwarf Draco: data collection protocol

Goal: collect what `dwarf_python_api` needs to support the Draco.
Steps 1 to 4 matter most. Each step is useful by itself: send results as you go.

## Before you start

- A computer with Bluetooth and Python 3.10 or later. An **Android** phone for step 3.
- Put the Draco on a level spot, clear all around. **Never towards the Sun.**
- Steps 1, 2 and 4: fully close the DWARFLAB app (one connection at a time).
- Write down the firmware version, the app version, and the edition (Standard or SHO).

Installation, while the computer has Internet access:

```
git clone https://github.com/stevejcl/dwarf_python_api
cd dwarf_python_api
python -m venv .venv
.venv\Scripts\activate            (Windows)
source .venv/bin/activate         (Mac / Linux)
pip install -r requirements.txt
```

If `draco_probe.py` is not already in this `dwarf_python_api` folder, copy it there.

## Step 1: Bluetooth (5 min, nothing moves)

Draco on, within 2 m of the computer:

```
python draco_probe.py ble
```

If the Draco isn't recognised, `python draco_probe.py ble --list` prints every device. Find it, then:

```
python draco_probe.py ble --name "EXACT NAME"
```

**Send:** `probe_ble_….json`

## Step 2: network (5 min, nothing moves)

Connect the computer to the Draco's Wi-Fi (usual address `192.168.88.1`), or to the same network as the Draco (address shown in the app):

```
python draco_probe.py net --ip 192.168.88.1
```

**Send:** `probe_net_….json`

## Step 3: record the official app (30 to 45 min)

This is the most useful step: it shows the commands the app sends to the Draco.

1. Install **PCAPdroid** (Play Store). Choose the DWARFLAB app as the target and "PCAP file" as the dump mode.
2. For each capture below: close DWARFLAB, **start the capture, then open DWARFLAB** and connect. Do the actions in order, **10 seconds apart**, then stop the capture.
3. Write down the time of each action and the value chosen (example: `21:04:10 tele gain 60`).
4. Copy the file to the computer and reduce it:

```
python decode_pcap.py capture_A.pcap --filter
python decode_pcap.py capture_A.pcap
```

**Send:** the `…_dwarf.pcap` and `.txt` files, with your notes. Don't send the original capture: it can contain your Wi-Fi password.

| Capture | Actions |
|---|---|
| **A. Photo** (daytime) | Connect; one tele photo; one wide-angle photo; tele exposure: auto, shortest, 1/30, longest; tele gain: minimum, 60, maximum; same settings on the wide camera; autofocus |
| **B. Filters** | In photo mode, then in astro mode: select every filter offered, one by one, noting its exact name (including solar ND and dark if shown) |
| **C. Draco only** | Cooling: on, change the temperature, off; sensor rotation, if the app offers it; binning or resolution: each choice; flat frames; dark frames, with and without HDR; guiding: on, off; cable anti-tangle: on, off; power-on sound: on, off; "do not disturb" mode: on, off; any other setting you don't know from other Dwarfs |
| **D. Movement** | Joystick: left, right, up, down, 2 s each; then open and fold the tube, if the app offers it |
| **E. Astro** (night) | Deep-sky mode; shortest exposure, 15 s, longest; astro autofocus; calibration; GOTO to M42 or M31; stack 5 frames; stop; stop tracking |
| **F. Wide-angle astro** (night) | Stack 5 frames with the wide camera |

For C, skip what the app doesn't offer, and note it. Let flat and dark frames finish before the next action. If guiding is only offered during an astro session, do it during capture E.

For A, B and E, add a **screenshot of the lists** of exposures, gains and filters.

## Step 4: possible values in each mode (10 min)

The Draco itself gives, over HTTP, the list of exposures, gains, filters and other settings of each mode. The script goes from mode to mode and saves these complete lists. It takes no photo, but **the Draco may move**: keep it clear.

```
python draco_probe.py modes --ip 192.168.88.1
```

The script creates a `config.py` file if there is none. At the end it prints one line per mode.

**Send:** `probe_modes_….json`

## Step 5: files produced

After capture E, open the M42 or M31 session folder in the Draco's storage.

**Send:** the list of files in the folder, `shotsInfo.json` if present, and **a single** raw FITS file.

## Privacy

`draco_probe.py` masks passwords, Wi-Fi names, serial number and coordinates in the HTTP part. Captures and WebSocket messages can still contain **your GPS position**: send everything privately, not on a forum or in a GitHub issue.

## Not yet

Don't use `main_v3.py` or the horizon scripts with the Draco: their exposure tables and motor angles belong to the other models.
