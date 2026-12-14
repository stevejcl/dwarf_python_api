"""Builds a spot's horizon from a capture: wide-angle photos taken all
round with the Dwarf, plus capture.json giving where each one points.

The photos are projected on an azimuth / altitude panorama from those
angles (no image registration), then the sky is told apart from trees and
roofs by brightness, colour and texture - made for daylight, preferably
overcast. Only what is connected to the ground counts, so isolated dark
clouds are ignored.

Needs numpy and Pillow (imported by the caller only when used).

capture.json:
    {"model": "dwarf3", "level_pitch": 79.0,
     "shots": [{"file": "00.jpg", "azimuth": 330.0, "pitch_read": 89.0}]}"""
from __future__ import annotations

import io
import json
import zipfile

import numpy as np
from PIL import Image, ImageDraw

import dwarf_python_api.lib.my_logger as log

SCALE = 8                        # panorama pixels per degree
ALT_MIN, ALT_MAX = -15, 75
HIGHEST_OBSTACLE = 68
# wide-angle field of view (degrees), used as is when the photos are not aligned
FIELD_OF_VIEW = {"dwarf3": (44.1, 24.8), "mini": (43.6, 24.5)}
DEFAULT_FOV = (44.0, 24.6)
# motor pitch at which the wide camera looks level
LEVEL_PITCH = {"dwarf2": 60.5, "dwarf3": 79.0, "mini": 93.0}
MAX_SHOTS = 200
MAX_FILE_BYTES = 30 * 1024 * 1024


class CaptureError(ValueError):
    """The zip is not a usable capture."""


def read_capture(data: bytes) -> tuple[dict, dict[str, bytes]]:
    """(capture.json, {file name: jpeg bytes}) from a zip of a capture
    folder. Nothing is written to disk."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [i for i in archive.infolist() if not i.is_dir()]
            descriptions = [i for i in members if i.filename.replace("\\", "/").split("/")[-1] == "capture.json"]
            if len(descriptions) != 1:
                raise CaptureError("the zip must hold exactly one capture.json")
            path = descriptions[0].filename.replace("\\", "/")
            folder = path[: -len("capture.json")]
            by_name = {i.filename.replace("\\", "/"): i for i in members}

            def read(info: zipfile.ZipInfo) -> bytes:
                if info.file_size > MAX_FILE_BYTES:
                    raise CaptureError(f"{info.filename}: file too large")
                return archive.read(info)

            meta = json.loads(read(descriptions[0]).decode("utf-8-sig"))
            shots = meta["shots"]
            if len(shots) > MAX_SHOTS:
                raise CaptureError("too many photos")
            images = {}
            for shot in shots:
                name = shot.get("file")
                if name and folder + name in by_name:
                    images[name] = read(by_name[folder + name])
    except CaptureError:
        raise
    except (zipfile.BadZipFile, KeyError, TypeError, AttributeError, ValueError, RuntimeError) as exc:
        raise CaptureError(str(exc) or type(exc).__name__) from None
    if not images:
        raise CaptureError("no photo found next to capture.json")
    return meta, images


def align_shots(meta: dict, images: dict[str, bytes]) -> dict:
    """`meta` with the direction of each photo found from the photos themselves
    (lib/horizon_align.py) and meta["alignment"] describing it: None
    without OpenCV or when the photos have nothing in common (motor angles)."""
    try:
        from dwarf_python_api.lib import horizon_align
    except ImportError:
        return {**meta, "alignment": None}
    model = meta.get("model")
    level = meta.get("level_pitch") or LEVEL_PITCH.get(model)
    used = [s for s in meta["shots"] if s.get("file") in images]
    try:
        if level is None or len(used) < 2:
            return {**meta, "alignment": None}
        found = horizon_align.align(
            [np.asarray(Image.open(io.BytesIO(images[s["file"]])).convert("L")) for s in used],
            [float(s["azimuth"]) for s in used],
            [float(s["pitch_read"]) - float(level) for s in used],
            FIELD_OF_VIEW.get(model, DEFAULT_FOV)[0] * 1.03,
            measured=[s.get("azimuth_measured", True) for s in used])
    except MemoryError:
        raise
    except Exception as exc:  # unreadable angles are reported by stitch()
        log.warning(f"Horizon: photos not aligned: {exc!r}")
        return {**meta, "alignment": None}
    if found is None:
        return {**meta, "alignment": None}
    shots = [{**s, "azimuth": found["azimuth"][n], "roll": found["roll"][n],
              "pitch_read": found["altitude"][n] + float(level)} for n, s in enumerate(used)]
    return {**meta, "shots": shots,
            "alignment": {"matched": len(found["matched"]), "photos": len(used),
                          "hfov": found["hfov"], "vfov": found["vfov"], "k1": found["k1"],
                          "error": found["error"]}}


def stitch(meta: dict, images: dict[str, bytes]) -> Image.Image:
    """Azimuth / altitude panorama (azimuth 0 at the left edge); what no
    photo covers stays black."""
    model = meta.get("model")
    lens = meta.get("alignment") or {}
    hfov, vfov = (lens["hfov"], lens["vfov"]) if lens else FIELD_OF_VIEW.get(model, DEFAULT_FOV)
    k1 = lens.get("k1", 0.0)
    level = meta.get("level_pitch") or LEVEL_PITCH.get(model)
    if level is None:
        raise CaptureError(f"unknown model {model!r} and no level_pitch")
    az = np.radians(np.arange(0, 360, 1 / SCALE))
    alt = np.radians(np.arange(ALT_MAX, ALT_MIN, -1 / SCALE))
    grid_az, grid_alt = np.meshgrid(az, alt)
    world = np.stack([np.cos(grid_alt) * np.sin(grid_az), np.cos(grid_alt) * np.cos(grid_az),
                      np.sin(grid_alt)], -1)  # east, north, up
    best = np.zeros(grid_az.shape)
    pano = np.zeros(grid_az.shape + (3,), np.uint8)
    for shot in meta["shots"]:
        data = images.get(shot.get("file"))
        if data is None:
            continue
        try:
            img = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))
            a = np.radians(float(shot["azimuth"]))
            e = np.radians(float(shot["pitch_read"]) - float(level))
            roll = np.radians(float(shot.get("roll") or 0.0))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise CaptureError(f"{shot.get('file')}: {exc}") from None
        h, w = img.shape[:2]
        forward = np.array([np.cos(e) * np.sin(a), np.cos(e) * np.cos(a), np.sin(e)])
        right = np.array([np.cos(a), -np.sin(a), 0])
        up = np.cross(right, forward)
        right, up = right * np.cos(roll) + up * np.sin(roll), up * np.cos(roll) - right * np.sin(roll)
        z = world @ forward
        z = np.where(z > 0.1, z, np.nan)
        x, y = (world @ right) / z, (world @ up) / z
        half_w, half_h = np.tan(np.radians(hfov / 2)), np.tan(np.radians(vfov / 2))
        if k1:
            # the distortion can only be inverted near the photo
            outside = ~((np.abs(x) < half_w * 1.1) & (np.abs(y) < half_h * 1.1))
            x, y = np.where(outside, np.nan, x), np.where(outside, np.nan, y)
            xd, yd = x, y
            for _ in range(6):
                stretch = 1 + k1 * (xd * xd + yd * yd)
                xd, yd = x / stretch, y / stretch
            x, y = xd, yd
        u, v = x / half_w, y / half_h
        # where photos overlap, the one seeing the point closest to its centre wins
        weight = np.nan_to_num(np.minimum(1 - np.abs(u), 1 - np.abs(v)), nan=-1)
        mask = weight > best
        px = ((u[mask] + 1) / 2 * (w - 1)).astype(int)
        py = ((1 - v[mask]) / 2 * (h - 1)).astype(int)
        pano[mask] = img[py, px]
        best[mask] = weight[mask]
    # the detection thresholds were set on JPEG panoramas: compression
    # changes the texture of thin branches, so go through one here too
    buffer = io.BytesIO()
    Image.fromarray(pano).save(buffer, "JPEG", quality=88)
    return Image.open(buffer).convert("RGB")


def build_from_zip(data: bytes) -> tuple[dict, Image.Image, list[float], list[int], list[int]]:
    """(capture.json, panorama, horizon, interpolated azimuths, clipped ones)."""
    meta, images = read_capture(data)
    meta = align_shots(meta, images)
    panorama = stitch(meta, images)
    horizon, interpolated, clipped = detect_horizon(panorama)
    return meta, panorama, horizon, interpolated, clipped


def _box_mean(values: np.ndarray, size: int) -> np.ndarray:
    """Mean over a size x size window, borders mirrored."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (size // 2, size - 1 - size // 2)
        padded = np.pad(values, pad, mode="symmetric")
        zero = np.zeros_like(np.take(padded, [0], axis=axis))
        total = np.cumsum(np.concatenate([zero, padded], axis=axis), axis=axis)
        n = total.shape[axis]
        values = (np.take(total, range(size, n), axis=axis) - np.take(total, range(n - size), axis=axis)) / size
    return values


def _connected_to(mask: np.ndarray, first_row: int) -> np.ndarray:
    """The part of mask connected (4 neighbours) to a pixel at or below
    first_row."""
    parent: list[int] = []

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    runs, previous = [], []  # runs: (row, start, end) of consecutive True pixels
    for y in range(mask.shape[0]):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], mask[y].view(np.int8), [0]))))
        current, j = [], 0
        for start, end in zip(edges[::2].tolist(), edges[1::2].tolist()):
            index = len(parent)
            parent.append(index)
            runs.append((y, start, end))
            current.append((start, end, index))
            while j < len(previous) and previous[j][1] <= start:
                j += 1
            k = j
            while k < len(previous) and previous[k][0] < end:
                parent[find(previous[k][2])] = find(index)
                k += 1
        previous = current
    ground = {find(i) for i, (y, _s, _e) in enumerate(runs) if y >= first_row}
    result = np.zeros_like(mask)
    for i, (y, start, end) in enumerate(runs):
        if find(i) in ground:
            result[y, start:end] = True
    return result


def detect_horizon(panorama: Image.Image) -> tuple[list[float], list[int], list[int]]:
    """(360 altitudes, azimuths that had no usable photo and were
    interpolated, azimuths where the obstacle reaches the top of the
    photos - it may well be higher than that)."""
    rgb = np.asarray(panorama.convert("RGB")).astype(float)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    lum = 0.3 * r + 0.6 * g + 0.1 * b
    black = rgb.max(-1) < 12  # not covered
    texture = np.sqrt(np.maximum(_box_mean(lum ** 2, 9) - _box_mean(lum, 9) ** 2, 0))
    obstacle = ((lum < 75) | ((r - b > 55) & (lum < 215)) | ((texture > 28) & (lum < 125))) & ~black
    obstacle[: (ALT_MAX - HIGHEST_OBSTACLE) * SCALE] = False
    dense = _box_mean(obstacle.astype(float), SCALE) > 0.25
    horizontal = ALT_MAX * SCALE
    dense[horizontal:] = ~black[horizontal:]
    dense = _connected_to(dense, horizontal)

    alts = np.full(360, np.nan)
    clipped = []
    low_sky = slice((ALT_MAX - 15) * SCALE, horizontal)  # 0 to 15 degrees
    for az in range(360):
        columns = slice(az * SCALE, (az + 1) * SCALE)
        rows = np.flatnonzero(dense[:, columns].mean(1) > 0.3)
        # even a single row of photos covers the low sky
        if len(rows) and (~black[low_sky, columns]).mean() > 0.5:
            alts[az] = ALT_MAX - rows[0] / SCALE
            top = np.flatnonzero((~black[:, columns]).mean(1) > 0.5)[0]
            if rows[0] - top <= SCALE and alts[az] < HIGHEST_OBSTACLE:
                clipped.append(az)
    good = ~np.isnan(alts)
    if not good.any():
        raise CaptureError("no horizon found in these photos")
    x = np.arange(360)
    alts = np.interp(x, x[good], alts[good], period=360)
    # 3 degrees window, to stay on the safe side of thin branches
    alts = np.maximum(np.maximum(np.roll(alts, 1), alts), np.roll(alts, -1))
    return [round(float(v), 1) for v in np.clip(alts, 0, 90)], np.flatnonzero(~good).tolist(), clipped


def apply_corrections(horizon: list[float], text: str) -> list[float]:
    """Manual fixes, one "from_azimuth to_azimuth altitude" per line (from
    may be greater than to: through North)."""
    result = list(horizon)
    for line in (text or "").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        try:
            first, last, height = line.split()
            first, last, height = int(first), int(last), float(height.replace(",", "."))
            if not (0 <= first < 360 and 0 <= last < 360 and 0 <= height <= 90):
                raise ValueError
        except ValueError:
            raise CaptureError(line) from None
        for offset in range((last - first) % 360 + 1):
            result[(first + offset) % 360] = height
    return result


def preview(panorama: Image.Image, horizon: list[float], compass: list[str]) -> bytes:
    """JPEG of the panorama with the horizon line, to check it by eye."""
    image = panorama.copy()
    draw = ImageDraw.Draw(image)
    for index, name in enumerate(compass):
        x = index * 45 * SCALE
        draw.line((x, 0, x, 14), fill=(255, 255, 0), width=2)
        draw.text((x + 5, 3), name, fill=(255, 255, 0))
    for altitude in (0, 20, 40, 60):
        y = (ALT_MAX - altitude) * SCALE
        for x in range(0, image.width, 16):
            draw.line((x, y, x + 6, y), fill=(255, 80, 80))
        draw.text((4, y - 12), str(altitude), fill=(255, 255, 0))
    draw.line([(a * SCALE + SCALE // 2, (ALT_MAX - h) * SCALE) for a, h in enumerate(horizon)],
              fill=(0, 255, 255), width=5)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()
