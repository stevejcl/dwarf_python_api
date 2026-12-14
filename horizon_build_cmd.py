#!/usr/bin/env python3
"""Turns a horizon capture into a .hrz file and a panorama to check it."""
import argparse
import io
import sys
import zipfile
from pathlib import Path

HELP = """
CAPTURE is the folder or the .zip written by horizon_capture_cmd.py
(capture.json and the wide-angle photos).

Written next to the capture, or in --out:
  <name>.hrz            one "azimuth altitude" line per degree (Stellarium, N.I.N.A.)
  <name>_panorama.jpg   the stitched photos with the horizon in blue: check it

Check that the blue line follows the top of the trees and roofs. To fix a part
by hand, write a text file with one "from_azimuth to_azimuth altitude" per line
and pass it with --corrections, for example:

  # a thin wire seen as an obstacle
  206 228 14

Azimuths: 0 = North, 90 = East, 180 = South. "from" may be greater than "to"
(350 10 25 goes through North).

With OpenCV installed the photos are placed from the points they have in
common, which takes up to a minute. Without it only the motor angles are used:
on the Dwarf Mini the azimuths can then be tens of degrees off.

examples:
  python horizon_build_cmd.py horizon_captures/20261214_105633_mini_garden
  python horizon_build_cmd.py capture.zip --corrections garden.txt --out results
"""
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def zipped(folder: Path) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for path in sorted(folder.iterdir()):
            if path.name == "capture.json" or path.suffix.lower() == ".jpg":
                archive.write(path, path.name)
    return data.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("capture", type=Path, help="capture folder or .zip")
    parser.add_argument("--out", type=Path, help="output folder (default: next to the capture)")
    parser.add_argument("--name", help="base name of the files (default: capture name)")
    parser.add_argument("--corrections", type=Path, help="text file of manual fixes")
    args = parser.parse_args()

    try:
        from dwarf_python_api.lib import horizon_builder as builder
    except ImportError as exc:
        sys.exit(f"Missing package ({exc}): python -m pip install -r requirement_horizon.txt")

    capture = args.capture.resolve()
    if not capture.exists():
        sys.exit(f"{args.capture} not found.")
    print("Building the horizon, this can take a minute...", flush=True)
    try:
        data = zipped(capture) if capture.is_dir() else capture.read_bytes()
        meta, panorama, horizon, interpolated, clipped = builder.build_from_zip(data)
        if args.corrections:
            horizon = builder.apply_corrections(
                horizon, args.corrections.read_text(encoding="utf-8-sig"))
    except (builder.CaptureError, OSError) as exc:
        sys.exit(f"Capture not usable: {exc}")

    alignment = meta.get("alignment")
    if alignment:
        print(f"{alignment['matched']} of {alignment['photos']} photos placed from their common points.")
    else:
        print("WARNING: photos placed from the motor angles only (OpenCV missing, "
              "or nothing in common).")
    if interpolated:
        print(f"{len(interpolated)} azimuths not covered by the photos were interpolated.")
    if clipped:
        print(f"{len(clipped)} azimuths are cut at the top: capture more rows (--rows).")

    out = args.out or capture.parent
    out.mkdir(parents=True, exist_ok=True)
    name = args.name or (capture.name if capture.is_dir() else capture.stem)
    hrz = out / f"{name}.hrz"
    hrz.write_text("".join(f"{az} {alt:.1f}\n" for az, alt in enumerate(horizon)), encoding="utf-8")
    picture = out / f"{name}_panorama.jpg"
    picture.write_bytes(builder.preview(panorama, horizon, COMPASS))
    print(f"Horizon : {hrz}\nPanorama: {picture}")


if __name__ == "__main__":
    main()
