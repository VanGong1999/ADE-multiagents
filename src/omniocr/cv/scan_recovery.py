"""CPU scan recovery. Combine measured motion, red ink separation and deskew.

No document text, templates, OCR output or ground truth enter these transforms.
Only deskew changes the pixel grid, identically for evidence and OCR.
"""

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.photometric import red_mask
from omniocr.domain.deskew import DeskewProbe
from omniocr.domain.scan_recovery import (
    COMPOUND,
    CONTRAST,
    LINE_METHODS,
    MAX_PIXELS,
    MAX_RINGING,
    METHOD,
    MIN_SUPPORT,
    RecoveryProbe,
    SealContrast,
)

Image = NDArray[np.uint8]


def _ring(mask: NDArray[np.bool_]) -> tuple[int, int, int, int] | None:
    # Find a nearly circular, closed red outline. Never suppress a whole colour
    # channel: red headings, annotations and signatures outside the seal must survive.
    h, w = mask.shape
    # A large number of isolated red pixels would allocate one contour per
    # component. Bound transitions before asking OpenCV to allocate them.
    if (
        mask.mean() > 0.12
        or np.count_nonzero(mask[:, 1:] != mask[:, :-1]) > 64000
        or np.count_nonzero(mask[1:] != mask[:-1]) > 64000
    ):
        return None
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) > 1024:
        return None
    rings = []
    for contour in contours:
        x, y, a, b = cv2.boundingRect(contour)
        if not (
            60 <= a <= min(h, w) * 0.45
            and 0.88 < a / b < 1.13
            and 0.68 <= cv2.contourArea(contour) / (a * b) <= 0.84
        ):
            continue
        if len(contour) < 12 or min(x, y, w - x - a, h - y - b) < 2:
            continue
        ellipse = cv2.fitEllipse(contour)
        (cx, cy), (dw, dh), _ = ellipse
        if (
            min(dw, dh) <= 0
            or abs(cx - x - a / 2) + abs(cy - y - b / 2) > 0.06 * a
            or not 0.88 < dw / dh < 1.13
        ):
            continue
        rings.append((x, y, a, b))
    if len(rings) != 1:
        return None
    return rings[0]


def _seal(
    bgr: Image, mask: NDArray[np.bool_], *, combined: bool = False
) -> tuple[Image, RecoveryProbe] | None:
    bounds = _ring(mask)
    if not bounds:
        return None
    x, y, a, b = bounds
    sub = bgr[y : y + b, x : x + a]
    yy, xx = np.ogrid[:b, :a]
    radius = ((xx - (a - 1) / 2) / (a / 2)) ** 2 + ((yy - (b - 1) / 2) / (b / 2)) ** 2
    inside = mask[y : y + b, x : x + a] & (radius <= 1.03)
    if not 0.01 < inside.mean() < 0.32 or np.count_nonzero(inside & (radius < 0.6)) < 30:
        return None
    # A translucent, near-uniform ink overlay adds the same chroma over white
    # paper and dark print. Its red intensities must expose BOTH end points.
    pixels = sub[inside].astype(np.int16)
    blue, green, red = pixels.T
    delta = red - green
    if np.percentile(abs(blue - green), 95) > 15 or np.ptp(np.percentile(delta, [3, 97])) > 14:
        return None
    lo, hi = np.percentile(red, [1, 95])
    if not (
        35 <= hi - lo <= 170
        and hi >= 175
        and np.count_nonzero(red <= lo + 3) >= 25
        and np.mean(red >= hi - 4) > 0.55
    ):
        return None
    if combined:
        # Smearing attenuates dark print, so the darkest 1% may include grey
        # paper. Estimate the black endpoint from the lower tail inside the ring.
        lo = max(lo - 25, float(np.percentile(red, 0.05)))
        if hi - lo > 170:
            return None
    normalized = np.clip((red - lo) * 255 / (hi - lo), 0, 255).round().astype(np.uint8)
    out = bgr.copy()
    out[y : y + b, x : x + a][inside] = normalized[:, None]
    return out, RecoveryProbe(reason="red_stamp", red_pixels=int(inside.sum()))


def _motion(gray: Image) -> tuple[int, float] | None:
    # For a uniform linear smear the first derivative has opposing edges
    # separated by the kernel length. Require the same lag across many rows.
    g = np.diff(gray[:: max(1, len(gray) // 256)].astype(np.float32), axis=1)
    power = np.sum(g * g, axis=1)
    active = np.flatnonzero(power > 300)
    if len(active) < 12 or np.ptp(active) < 12:
        return None
    g = g[active]
    power = power[active]
    corr = np.stack([np.sum(g[:, k:] * g[:, :-k], axis=1) for k in range(8, 37)])
    scores = -corr.sum(axis=1) / power.sum()
    i = int(scores.argmax())
    length = i + 8
    support = round(float(scores[i]), 4)
    if (
        length % 2 == 0
        or support < MIN_SUPPORT
        or support - max(scores[i - 1], scores[i + 1]) < 0.015
        or support - scores[abs(np.arange(len(scores)) - i) >= 3].max() < 0.10
        or np.mean(-corr[i] / power >= 0.23) < 0.65
    ):
        return None
    return length, support


def _restore(gray: Image, length: int, *, aligned: bool = False) -> tuple[Image, float]:
    # Ridge-regularized inverse filter in strips, padded on both sides.
    # Discard the entire candidate if strong out-of-range lobes are common.
    width = gray.shape[1]
    n = cv2.getOptimalDFTSize(2 * width)
    offset = (n - width) // 2
    kernel = np.zeros(n, dtype=np.float32)
    kernel[:length] = 1 / length
    transfer = np.fft.rfft(np.roll(kernel, -(length // 2)))
    ridge = 0.004 if aligned else 0.00008
    inverse = transfer.conj() * (1 + ridge) / (np.abs(transfer) ** 2 + ridge)
    if aligned:
        # Suppress high frequencies already lost when rotated pixels were resampled.
        inverse *= np.exp(-2 * (np.pi * 1.5 * np.fft.rfftfreq(n)) ** 2)
    output = gray.copy()
    overshoot = dark = 0
    for y in range(0, len(gray), 96):
        part = gray[y : y + 96]
        if part.min() > 248:
            continue
        padded = np.pad(part.astype(np.float32), ((0, 0), (offset, n - width - offset)), mode="edge")
        view = np.fft.irfft(np.fft.rfft(padded) * inverse, n=n)[:, offset : offset + width]
        dark += int((view < 128).sum())
        overshoot += int(((view > 300) | (view < -45)).sum())
        output[y : y + 96] = np.clip(np.rint(view), 0, 255).astype(np.uint8)
    return output, round(min(1, overshoot / max(1, dark)), 5) if dark > 500 else 1.0


def recover(bgr: Image) -> tuple[Image | None, RecoveryProbe]:
    h, w = bgr.shape[:2]
    if min(h, w) < 180 or h * w > MAX_PIXELS or max(h, w) > 6400:
        return None, RecoveryProbe(reason="limit")
    red = red_mask(bgr)
    if np.count_nonzero(red) > 100:
        candidate = _seal(bgr, red)
        return candidate or (None, RecoveryProbe(reason="color"))
    sample = bgr[::3, ::3]
    if np.any(np.ptp(sample, axis=2) > 25):
        return None, RecoveryProbe(reason="color")
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.uint8, copy=False)
    small = gray[::3, ::3].astype(np.float32)
    if np.mean(small > 244) < 0.60 or small.mean() < 215:
        return None, RecoveryProbe(reason="weak")
    # Compare first differences at full pixel resolution in both directions.
    gx = float(np.mean(np.diff(gray[::6].astype(np.float32), axis=1) ** 2))
    gy = float(np.mean(np.diff(gray[:, ::6].astype(np.float32), axis=0) ** 2))
    if min(gx, gy) * 3 >= max(gx, gy):
        return None, RecoveryProbe(reason="clear")
    vertical = gx > gy
    axis = gray.T if vertical else gray
    signal = _motion(axis)
    if signal is None:
        return None, RecoveryProbe(reason="weak")
    length, support = signal
    view, ringing = _restore(axis, length)
    if ringing >= MAX_RINGING:
        return None, RecoveryProbe(reason="ringing", length=length, support=support, ringing=ringing)
    return cv2.cvtColor(view.T if vertical else view, cv2.COLOR_GRAY2BGR).astype(
        np.uint8, copy=False
    ), RecoveryProbe(
        reason="vertical" if vertical else "horizontal", length=length, support=support, ringing=ringing
    )


def _smeared_seal(bgr: Image, *, method: str) -> tuple[Image, int, bool, bool] | None:
    """Estimate the background correction from a blurred red border on neutral paper.

    Motion spreads chroma outside the seal. R-G cancels neutral text. Use it only
    inside one confirmed ring and only for a combined motion candidate. Never fill
    covered strokes. Preserve darkness relative to the paper, including occlusion.
    """
    blue, green, red = cv2.split(bgr)
    if cv2.norm(blue, green, cv2.NORM_INF) > 12 or cv2.subtract(green, red).max() > 12:
        return None
    chroma = cv2.subtract(red, green)
    peak = int(chroma.max())
    if peak < 85:
        return None
    ring = _ring(chroma > peak * 0.30)
    if ring is None:
        return None
    x, y, w, h = ring
    margin = 36
    roi = np.s_[max(0, y - margin) : y + h + margin, max(0, x - margin) : x + w + margin]
    local = chroma[roi]
    if np.count_nonzero(chroma > 10) != np.count_nonzero(local > 10):
        return None
    yy, xx = np.ogrid[: local.shape[0], : local.shape[1]]
    radius = ((xx - min(x, margin) - (w - 1) / 2) / (w / 2)) ** 2 + (
        (yy - min(y, margin) - (h - 1) / 2) / (h / 2)
    ) ** 2
    if np.any((local > 12) & (radius > 1.15)) or np.count_nonzero((local > 25) & (radius < 0.6)) < 30:
        return None
    ink = local > peak * 0.95
    area = np.count_nonzero(local > 12)
    if not 0.01 < area / (w * h) < 0.32 or not 300 < ink.sum() < area * 0.70:
        return None
    values = red[roi][ink]
    lo, hi = np.percentile(values, [1, 95])
    # Motion can wash out the first percentile under fully covered ink.
    # v3 requires a 35-level dark tail. v4 can instead verify partial overlap.
    # A deferred result may never be emitted without post-inverse validation.
    deferred = hi - lo < 35
    partial = bool(deferred and hi - np.percentile(values, 0.25) < 35)
    if deferred and (method == COMPOUND or (partial and method not in LINE_METHODS)):
        return None
    if hi - lo > 170 or hi < 175 or np.mean(values >= hi - 4) < 0.55:
        return None
    # On neutral paper the expected red response is linear in the local ink
    # coverage. Reject mixed pens or a coloured background.
    lift = local.astype(np.float32) * ((255 - hi) / peak)
    neutral = red[roi] + lift
    if partial:
        # A transverse streak can displace the ink peak away from the stroke.
        # Require substantial dark print at >= half coverage within the same ring.
        # Do not emit this intermediate view even when this check succeeds.
        overlaps = (local >= peak * 0.5) & (neutral <= 220)
        if np.count_nonzero(overlaps) < max(100, area * 0.005):
            return None
    # Dense lines inside the seal are not blank paper. Measure agreement
    # on ink with white margins on opposite sides, excluding image borders.
    white = green[roi] > 248
    between = np.zeros_like(white)
    between[:, 15:-15] = white[:, :-30] & white[:, 30:]
    between[15:-15] |= white[:-30] & white[30:]
    anchors = (local > 12) & between
    if anchors.sum() < 500 or np.mean(np.abs(neutral[anchors] - 255) < 5) < 0.88:
        return None
    red[roi] = np.clip(np.rint(neutral), 0, 255).astype(np.uint8)
    return (
        cv2.cvtColor(red, cv2.COLOR_GRAY2BGR).astype(np.uint8, copy=False),
        int(area),
        bool(deferred),
        partial,
    )


def _restore_contrast(
    bgr: Image, restored: Image, length: int, vertical: bool, *, aligned: bool = False
) -> SealContrast | None:
    """Undo print attenuation only where both the scan and inverse show red ink.

    After neutralization, darkness = (1 - ink coverage * opacity) * print darkness.
    Estimate coverage from the chroma blurred by the same motion as the print.
    Reject an unstable inverse, poor forward fit or insufficient dark strokes.
    The visible page never enters this function as a writable target.
    """
    chroma = cv2.subtract(bgr[:, :, 2], bgr[:, :, 1])
    x, y, w, h = cv2.boundingRect(cv2.threshold(chroma, 12, 255, cv2.THRESH_BINARY)[1])
    if not w or not h or w * h > MAX_PIXELS // 3:
        return None
    roi = np.s_[y : y + h, x : x + w]
    observed = chroma[roi]
    peak = int(observed.max())
    if peak < 85:
        return None
    axis = observed.T if vertical else observed
    normalized = np.clip(np.rint(axis.astype(np.float32) * (255 / peak)), 0, 255).astype(np.uint8)
    padded = np.pad(normalized, ((0, 0), (length, length)))
    estimate, ringing = _restore(255 - padded, length, aligned=aligned)
    if ringing >= MAX_RINGING:
        return None
    if aligned:
        update = _refine(255 - padded, estimate, length)
        if update is None:
            return None
        estimate, _ = update
    ink = (255 - estimate[:, length:-length]).astype(np.float32) * (peak / 255)
    prediction = cv2.blur(ink, (length, 1), borderType=cv2.BORDER_CONSTANT)
    residual = float(np.mean(np.abs(prediction - axis)[axis > 12]))
    if residual > 5:
        return None
    if vertical:
        ink = ink.T
    local = restored[roi]
    gray = local[:, :, 0]
    supported = observed > 12
    full = gray[supported & (ink > peak * 0.95)]
    if len(full) < 300 or np.count_nonzero(full < 230) < 25 or np.mean(full >= 245) < 0.5:
        return None
    # A saturated black stroke supplies an upper bound for opacity. Cap the
    # inverse gain at 4 and fade out low chroma to suppress ringing halos.
    opacity = min(0.75, float(np.percentile(full, 0.5)) / 255)
    if opacity < 0.25 or np.percentile(full, 1) > 218 or np.ptp(np.percentile(full, [1, 95])) < 35:
        return None
    coverage = np.clip((ink / peak - 0.12) / 0.88, 0, 1)
    # Do not amplify small ripples on white paper. Fade the correction in
    # through the uncertain band, without a hard jump at the noise floor.
    darkness = np.clip((240 - gray.astype(np.float32)) / 32, 0, 1)
    gain = 1 / (1 - opacity * coverage * darkness)
    corrected = 255 - np.clip(np.rint((255 - gray) * gain), 0, 255).astype(np.uint8)
    changed = supported & (corrected != gray)
    count = int(changed.sum())
    if count < 25 or np.count_nonzero(changed & (corrected == 0)) > count * 0.15:
        return None
    patch = SealContrast(
        x=x, y=y, width=w, height=h, changed=count, opacity=round(opacity, 4), residual=round(residual, 4)
    )
    local[changed] = corrected[changed, None]
    return patch


def _compound(bgr: Image, method: str) -> tuple[Image | None, RecoveryProbe]:
    view, probe = recover(bgr)
    if probe.reason not in ("red_stamp", "color"):
        if view is not None and (
            cv2.norm(bgr[:, :, 0], bgr[:, :, 2], cv2.NORM_INF) > 25
            or cv2.norm(bgr[:, :, 1], bgr[:, :, 2], cv2.NORM_INF) > 25
        ):
            return None, RecoveryProbe(reason="color")
        return view, probe
    deferred = partial = False
    if view is not None:
        # Only run whole-page deconvolution on neutral images. Keep any other
        # colour ink in the stamp-only view, even a one-pixel annotation.
        if (
            cv2.norm(view[:, :, 0], view[:, :, 2], cv2.NORM_INF) > 12
            or cv2.norm(view[:, :, 1], view[:, :, 2], cv2.NORM_INF) > 12
        ):
            return view, probe
        sharper = _seal(bgr, red_mask(bgr), combined=True)
        if sharper is None:
            return view, probe
        neutral, pixels = sharper[0], probe.red_pixels
    else:
        composite = _smeared_seal(bgr, method=method)
        if composite is None:
            return view, probe
        neutral, pixels, deferred, partial = composite
    restored, motion = recover(neutral)
    if restored is None or motion.reason not in ("horizontal", "vertical"):
        return view, probe
    patch = None
    if method in (CONTRAST, *LINE_METHODS) and view is None and motion.length:
        patch = _restore_contrast(bgr, restored, motion.length, motion.reason == "vertical")
    if deferred and patch is None:
        return view, probe
    return restored, RecoveryProbe.model_validate(
        motion.model_dump() | dict(method=method, red_pixels=pixels, contrast=patch, partial_ink=partial)
    )


def _refine(gray: Image, initial: Image, length: int) -> tuple[Image, float] | None:
    """Recover detail after resampling. Require a better forward fit to the scan.

    Each bounded update uses the discrepancy between a re-blurred estimate and the
    input. Projection onto the valid intensity range never bypasses the overshoot
    check: measure every update before projection, including the initial inverse.
    """
    width = gray.shape[1]
    n = cv2.getOptimalDFTSize(width + 2 * length)
    kernel = np.zeros(n, dtype=np.float32)
    kernel[:length] = 1 / length
    transfer = np.fft.rfft(np.roll(kernel, -(length // 2)))
    inverse = transfer.conj() / (np.abs(transfer) ** 2 + 0.003)
    output = initial.copy()
    prior = final = 0.0
    ratios = np.zeros((6, 2), dtype=np.float64)
    for y in range(0, len(gray), 96):
        src = gray[y : y + 96]
        if src.min() > 248:
            continue
        view = initial[y : y + 96].astype(np.float32)
        for step in range(len(ratios)):
            residual = src - cv2.blur(view, (length, 1))
            if not step:
                prior += float(np.sum(residual**2))
            if step < 3:
                padded = np.pad(residual, ((0, 0), (length, n - width - length)), mode="edge")
                delta = np.fft.irfft(np.fft.rfft(padded) * inverse, n=n)[:, length : length + width]
                proposed = view + 0.38 * delta
            else:
                # Project back toward the measured signal using the adjoint of
                # the uniform motion filter, without another inverse.
                proposed = view + 0.95 * cv2.blur(residual, (length, 1))
            ratios[step] += (
                np.count_nonzero((proposed > 300) | (proposed < -45)),
                np.count_nonzero(proposed < 128),
            )
            view = np.clip(proposed, 0, 255).astype(np.float32)
        output[y : y + 96] = np.rint(view).astype(np.uint8)
        final += float(np.sum((src - cv2.blur(np.rint(view), (length, 1))) ** 2))
    ringing = round(float(np.max(ratios[:, 0] / np.maximum(1, ratios[:, 1]))), 5)
    if final >= prior or ringing >= MAX_RINGING or ratios[:, 1].min() <= 500:
        return None
    return output, ringing


def _after_rotation(bgr: Image, limit: int, method: str) -> tuple[Image, DeskewProbe, Image] | None:
    """Retry once on the page axes if the smear moved with the paper."""
    from omniocr.cv.deskew import _supported, warp
    from omniocr.cv.geometry_ops import Deskew
    from omniocr.domain.deskew import MAX_ANGLE, MAX_RESIDUAL, MIN_ANGLE, MIN_GAIN
    from omniocr.domain.geometry import rotate

    h, w = bgr.shape[:2]
    if (
        cv2.norm(bgr[:, :, 0], bgr[:, :, 2], cv2.NORM_INF) > 12
        or cv2.norm(bgr[:, :, 1], bgr[:, :, 2], cv2.NORM_INF) > 12
    ):
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.uint8, copy=False)
    small = gray[::3, ::3]
    if np.mean(small > 244) < 0.60 or small.mean() < 215:
        return None
    operator = Deskew()
    angle, gain = operator.estimate(gray)
    if angle is None or not MIN_ANGLE <= abs(angle) <= MAX_ANGLE or gain < MIN_GAIN:
        return None
    angle = round(angle, 2)
    transform = rotate(angle, (w, h))
    nw, nh = transform.dst_size
    if nw * nh > min(MAX_PIXELS, limit) or max(nw, nh) > 6400:
        return None
    visible = warp(bgr, angle)
    gray = cv2.cvtColor(visible, cv2.COLOR_BGR2GRAY).astype(np.uint8, copy=False)
    gx = float(np.mean(np.diff(gray[::6].astype(np.float32), axis=1) ** 2))
    gy = float(np.mean(np.diff(gray[:, ::6].astype(np.float32), axis=0) ** 2))
    if min(gx, gy) * 3 >= max(gx, gy):
        return None
    vertical = gx > gy
    axis = gray.T if vertical else gray
    # Removing thin transverse strokes only for the measurement limits
    # interpolation artefacts. The inverse always uses unmodified grey levels.
    signal = _motion(axis) or _motion(
        cv2.dilate(axis, np.ones((3, 1), np.uint8)).astype(np.uint8, copy=False)
    )
    if signal is None:
        return None
    length, support = signal
    restored, ringing = _restore(axis, length, aligned=True)
    if ringing >= MAX_RINGING:
        return None
    updated = _refine(axis, restored, length)
    if updated is None:
        return None
    restored, ratio = updated
    ringing = max(ringing, ratio)
    page = restored.T.copy() if vertical else restored
    residual, _ = operator.estimate(page)
    if residual is None or abs(residual) > MAX_RESIDUAL or not _supported(page):
        return None
    report = DeskewProbe(
        width=w,
        height=h,
        estimate=angle,
        angle_ccw=angle,
        gain=round(gain, 4),
        residual=round(residual, 2),
        reason="corrected",
        source_to_render=transform.matrix,
        render_to_source=np.linalg.inv(transform.as_array()).tolist(),
        recovery=RecoveryProbe(
            method=method,
            reason="aligned_vertical" if vertical else "aligned_horizontal",
            length=length,
            support=support,
            ringing=ringing,
        ),
    )
    return visible, report, cv2.cvtColor(page, cv2.COLOR_GRAY2BGR).astype(np.uint8, copy=False)


def _aligned_seal(bgr: Image, limit: int) -> tuple[Image, DeskewProbe, Image] | None:
    """A stamped page blurred along its own axes before a later rotation.

    Use the neutral image only for estimating and undoing motion. Apply exactly
    the same geometric transform to the original for display and chroma checks.
    """
    from omniocr.cv.deskew import warp

    composite = _smeared_seal(bgr, method=METHOD)
    if composite is None:
        return None
    neutral, pixels, deferred, partial = composite
    retry = _after_rotation(neutral, limit, METHOD)
    if retry is None:
        return None
    _, report, restored = retry
    motion = report.recovery
    if not motion or not motion.length or not report.angle_ccw:
        return None
    visible = warp(bgr, report.angle_ccw)
    patch = _restore_contrast(
        visible, restored, motion.length, motion.reason == "aligned_vertical", aligned=True
    )
    if deferred and patch is None:
        return None
    if patch:
        # SealContrast describes the source chroma footprint before rotation.
        chroma = cv2.subtract(bgr[:, :, 2], bgr[:, :, 1])
        x, y, w, h = cv2.boundingRect(cv2.threshold(chroma, 12, 255, cv2.THRESH_BINARY)[1])
        if patch.changed > min(pixels, w * h):
            return None
        patch = SealContrast.model_validate(patch.model_dump() | dict(x=x, y=y, width=w, height=h))
    decision = motion.model_dump() | dict(red_pixels=pixels, contrast=patch, partial_ink=partial)
    record = DeskewProbe.model_validate(report.model_dump() | {"recovery": decision})
    return visible, record, restored


def prepare(bgr: Image, limit: int, *, method: str = METHOD) -> tuple[Image, DeskewProbe, Image | None]:
    """One decision for image and PDF ingestion. The first image remains visual evidence."""
    from omniocr.cv.deskew import correct, warp

    if method not in (COMPOUND, CONTRAST, *LINE_METHODS):
        raise ValueError("unsupported compound scan policy")
    recovered, decision = _compound(bgr, method)
    if recovered is None:
        if method == METHOD and decision.reason == "color":
            retry = _aligned_seal(bgr, limit)
            if retry is not None:
                return retry
        if decision.reason in ("weak", "ringing"):
            retry = _after_rotation(bgr, limit, method)
            if retry is not None:
                return retry
        visible, probe = correct(bgr, limit)
    else:
        aligned, probe = correct(recovered, limit)
        if probe.angle_ccw and (
            aligned.shape[0] * aligned.shape[1] > MAX_PIXELS or max(aligned.shape[:2]) > 6400
        ):
            visible, probe = correct(bgr, limit)
            recovered = None
            decision = RecoveryProbe(reason="limit")
        else:
            recovered = aligned
            visible = warp(bgr, probe.angle_ccw) if probe.angle_ccw else bgr
    record = DeskewProbe.model_validate(
        probe.model_dump() | {"recovery": decision.model_dump() | {"method": method}}
    )
    return visible, record, recovered
