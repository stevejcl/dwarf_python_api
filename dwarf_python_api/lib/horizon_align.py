"""Finds where each photo of a horizon capture really points, from the points
overlapping photos have in common.

The motor angles are only a first guess: the Dwarf Mini has no rotation
position and is turned for a duration, which can be tens of degrees off after
a turn. The pitch motor is reliable and gives the vertical; the first photo
(facing South on the Mini) gives the azimuth origin. Also fits the field of view and the
radial distortion of the wide lens.

Needs OpenCV (SIFT); without it horizon_builder keeps the motor angles.
"""
from __future__ import annotations

import cv2
import numpy as np

MIN_MATCHES = 12
MAX_WIDTH = 960         # photos are reduced to this width to find their points
WRONG_PAIR = 0.6        # degrees: two photos that cannot agree
MAX_MATCHES = 60        # per pair of photos
ITERATIONS = 200


def basis(az: float, el: float, roll: float) -> np.ndarray:
    """Columns: right, up, forward of a camera, in east-north-up (radians)."""
    forward = np.array([np.cos(el) * np.sin(az), np.cos(el) * np.cos(az), np.sin(el)])
    right = np.array([np.cos(az), -np.sin(az), 0.0])
    up = np.cross(right, forward)
    c, s = np.cos(roll), np.sin(roll)
    return np.stack([right * c + up * s, up * c - right * s, forward], 1)


def rays(points: np.ndarray, size: tuple[int, int], focal: float, k1: float) -> np.ndarray:
    """Unit directions, in the camera frame, of pixel positions."""
    width, height = size
    x = (points[:, 0] - (width - 1) / 2) / focal
    y = -(points[:, 1] - (height - 1) / 2) / focal
    stretch = 1 + k1 * (x * x + y * y)
    v = np.stack([x * stretch, y * stretch, np.ones_like(x)], 1)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def _wrap(angle):
    return (angle + np.pi) % (2 * np.pi) - np.pi


def _matches(features, azimuth, altitude) -> list[tuple]:
    """(i, j, points in i, points in j) of the pairs of photos that overlap."""
    matcher = cv2.BFMatcher()
    pairs = []
    for i in range(len(features)):
        for j in range(i + 1, len(features)):
            (points_i, desc_i), (points_j, desc_j) = features[i], features[j]
            # neighbours only; wide in azimuth, the motor angles being rough
            if (abs(_wrap(azimuth[j] - azimuth[i])) > np.radians(65)
                    or abs(altitude[j] - altitude[i]) > np.radians(25)
                    or desc_i is None or desc_j is None or len(desc_j) < 2):
                continue
            good = [m[0] for m in matcher.knnMatch(desc_i, desc_j, k=2)
                    if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
            if len(good) < MIN_MATCHES:
                continue
            p = np.float32([points_i[m.queryIdx] for m in good])
            q = np.float32([points_j[m.trainIdx] for m in good])
            homography, inliers = cv2.findHomography(p, q, cv2.RANSAC, 4.0)
            if homography is None or inliers.sum() < MIN_MATCHES:
                continue
            keep = np.flatnonzero(inliers.ravel())
            keep = keep[np.linspace(0, len(keep) - 1, min(len(keep), MAX_MATCHES)).astype(int)]
            pairs.append((i, j, p[keep].astype(float), q[keep].astype(float)))
    return pairs


def _first_guess(pairs, azimuth, altitude, size, focal, k1) -> np.ndarray:
    """Azimuths from the offset each pair shows (robust, linear)."""
    offsets = []
    for i, j, p, q in pairs:
        angles = []
        for index, points in ((i, p), (j, q)):
            v = rays(points, size, focal, k1) @ basis(0.0, altitude[index], 0.0).T
            angles.append(np.arctan2(v[:, 0], v[:, 1]))
        offsets.append(np.median(_wrap(angles[0] - angles[1])))  # az[j] - az[i]
    result = azimuth.copy()
    for _ in range(300):
        total = np.zeros(len(result))
        weight = np.zeros(len(result))
        for (i, j, *_), offset in zip(pairs, offsets):
            error = _wrap(result[j] - result[i] - offset)
            w = 1.0 / (1.0 + (error / np.radians(3)) ** 2) + 0.01
            total[j] -= w * error
            total[i] += w * error
            weight[i] += w
            weight[j] += w
        total[0] = 0  # the first photo stays where it was aimed
        result = result + np.where(weight > 0, total / np.maximum(weight, 1e-9), 0)
    return result


def _points(sift, img):
    """SIFT points (in the pixels of `img`) and descriptors."""
    scale = min(1.0, MAX_WIDTH / img.shape[1])
    small = img if scale == 1 else cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    keypoints, descriptors = sift.detectAndCompute(small, None)
    return np.float32([k.pt for k in keypoints]).reshape(-1, 2) / scale, descriptors


def align(images: list[np.ndarray], azimuth, altitude, hfov: float, k1: float = -0.1,
          measured=None):
    """`images`: grey photos, `azimuth` / `altitude` in degrees from the motors,
    `measured`: per photo, whether its azimuth was read (not timed).
    Returns None when nothing matches, else a dict: azimuth, altitude, roll
    (degrees, one per photo), hfov, vfov, k1, matched (photo indexes) and
    error (median mismatch of the common points, degrees)."""
    height, width = images[0].shape
    if any(img.shape != (height, width) for img in images):
        return None
    size = (width, height)
    sift = cv2.SIFT_create(4000, contrastThreshold=0.02)
    features = [_points(sift, img) for img in images]
    az0 = np.radians(np.asarray(azimuth, float))
    el0 = np.radians(np.asarray(altitude, float))
    # how far (degrees) each azimuth may move: a read one hardly, a timed one freely
    freedom = np.where(np.ones(len(images), bool) if measured is None else measured, 1.5, 60.0)
    pairs = _matches(features, az0, el0)
    if not pairs:
        return None
    focal0 = width / 2 / np.tan(np.radians(hfov) / 2)
    # a repeated pattern (roof, fence) can match the wrong photo: leave out
    # the pairs the others contradict, and fit again
    while True:
        result, errors = _fit(pairs, az0, el0, size, focal0, k1, freedom)
        worst = max(errors)
        if worst <= WRONG_PAIR:
            return result
        limit = max(WRONG_PAIR, worst / 3)
        pairs = [pair for pair, error in zip(pairs, errors) if error <= limit]
        if not pairs:
            return None


def _fit(pairs, az0, el0, size, focal0, k1, freedom) -> tuple[dict, list[float]]:
    """(result of align(), median mismatch in degrees of each pair)."""
    width, height = size
    count = len(az0)

    start = np.zeros(3 * count + 2)
    start[0:count] = _first_guess(pairs, az0, el0, size, focal0, k1)
    start[count:2 * count] = el0
    start[-2], start[-1] = 1.0, k1  # focal as a factor of the nominal one

    first = np.concatenate([np.full(len(p), i) for i, _, p, _ in pairs])
    second = np.concatenate([np.full(len(p), j) for _, j, p, _ in pairs])
    points_first = np.concatenate([p for _, _, p, _ in pairs])
    points_second = np.concatenate([q for _, _, _, q in pairs])

    rows = np.arange(3 * len(first))

    def frames(z, shift=(0.0, 0.0, 0.0)):
        angles = z[0:3 * count].reshape(3, count).T + shift
        return np.stack([basis(*a) for a in angles])

    def mismatches(z, frames_first, frames_second):
        focal, dist = focal0 * z[-2], z[-1]
        a = np.einsum("nij,nj->ni", frames_first[first], rays(points_first, size, focal, dist))
        b = np.einsum("nij,nj->ni", frames_second[second], rays(points_second, size, focal, dist))
        return np.degrees(a - b).ravel() / 0.2

    def priors_of(z):
        az, el, roll = z[0:count], z[count:2 * count], z[2 * count:3 * count]
        return np.concatenate([
            np.degrees(el - el0) / 0.7,            # the pitch motor is reliable
            np.degrees(roll) / 1.5,                # the Dwarf stands level
            np.degrees(_wrap(az - az0)) / freedom,
            np.degrees(_wrap(az[:1] - az0[:1])) / 0.05,
            [(z[-2] - 1) / 0.05, (z[-1] - k1) / 0.1],
        ])

    def evaluate(z):
        f = frames(z)
        mismatch, priors = mismatches(z, f, f), priors_of(z)
        # soft_l1: a wrong match does not drag the photos
        loss = np.sum(2 * (np.sqrt(1 + mismatch ** 2) - 1)) + np.sum(priors ** 2)
        return mismatch, priors, loss

    def jacobian_of(z, mismatch, priors):
        eps = 1e-6
        jac = np.zeros((len(mismatch) + len(priors), len(z)))
        f = frames(z)
        # a residual depends on its two photos only (plus the lens)
        for angle in range(3):
            shifted = frames(z, np.eye(3)[angle] * eps)
            jac[rows, angle * count + np.repeat(first, 3)] = (mismatches(z, shifted, f) - mismatch) / eps
            jac[rows, angle * count + np.repeat(second, 3)] = (mismatches(z, f, shifted) - mismatch) / eps
        for n in (len(z) - 2, len(z) - 1):
            shifted = z.copy()
            shifted[n] += eps
            jac[rows, n] = (mismatches(shifted, f, f) - mismatch) / eps
        for n in range(len(z)):
            shifted = z.copy()
            shifted[n] += eps
            jac[len(mismatch):, n] = (priors_of(shifted) - priors) / eps
        return jac

    z, damping = start, 1e-3
    mismatch, priors, loss = evaluate(z)
    for iteration in range(ITERATIONS):
        weight = (1 + mismatch ** 2) ** -0.25
        jacobian = jacobian_of(z, mismatch, priors)
        jacobian[:len(mismatch)] *= weight[:, None]
        current = np.concatenate([mismatch * weight, priors])
        normal = jacobian.T @ jacobian
        gradient = jacobian.T @ current
        while damping < 1e8:
            step = np.linalg.solve(normal + damping * np.diag(np.diag(normal) + 1e-9), -gradient)
            trial = evaluate(z + step)
            if trial[2] < loss:
                break
            damping *= 10
        else:
            break
        gain = loss - trial[2]
        z = z + step
        mismatch, priors, loss = trial
        damping = max(damping / 10, 1e-6)
        if gain < 1e-7 * loss:
            break

    matched = sorted({int(n) for n in np.concatenate([first, second])})
    az, el, roll = z[0:count].copy(), z[count:2 * count].copy(), z[2 * count:3 * count].copy()
    # a photo of plain sky: take the correction of the nearest one taken at about the same height
    for n in range(count):
        if n not in matched:
            near = min(matched, key=lambda m: (abs(el0[m] - el0[n]) > 0.1, abs(m - n)))
            az[n] = az0[n] + _wrap(az[near] - az0[near])
    focal = focal0 * z[-2]
    distance = np.linalg.norm(mismatch.reshape(-1, 3), axis=1) * 0.2
    ends = np.cumsum([len(p) for _, _, p, _ in pairs])
    errors = [float(np.median(part)) for part in np.split(distance, ends[:-1])]
    error = np.median(distance)
    return {
        "azimuth": [float(v) for v in np.degrees(az) % 360],
        "altitude": [float(v) for v in np.degrees(el)],
        "roll": [float(v) for v in np.degrees(roll)],
        "hfov": float(2 * np.degrees(np.arctan(width / 2 / focal))),
        "vfov": float(2 * np.degrees(np.arctan(height / 2 / focal))),
        "k1": float(z[-1]),
        "matched": matched,
        "error": float(error),
        "pairs": len(pairs),
    }, errors
