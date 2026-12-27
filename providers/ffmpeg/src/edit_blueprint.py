"""Measurements and frame-grid arithmetic for the version 1 edit blueprint."""

from collections import Counter
from fractions import Fraction
import math


MAX_DIMENSION = 16384
MAX_SHOTS = 256


def ratio(value):
    return {"numerator": value.numerator, "denominator": value.denominator}


def color_profile(pixels):
    """Summarize sampled RGB pixels on a 0–255 scale."""
    histogram = Counter(zip(pixels[::3], pixels[1::3], pixels[2::3]))
    count = sum(histogram.values())
    if not count:
        raise ValueError("No video frames could be sampled")
    palette = Counter()
    sums = [0, 0, 0]
    luma_squared = 0.0
    for rgb, weight in histogram.items():
        for channel, value in enumerate(rgb):
            sums[channel] += weight * value
        luma_squared += weight * luma(rgb) ** 2
        palette[tuple((value // 32) * 32 + 16 for value in rgb)] += weight
    mean = [total / count for total in sums]
    luminance = luma(mean)
    return {
        "dominant_colors": [
            {"rgb": list(rgb), "share": round(weight / count, 6)}
            for rgb, weight in palette.most_common(5)
        ],
        "mean_rgb": [round(value, 6) for value in mean],
        "luminance": round(luminance, 6),
        "contrast": round(math.sqrt(max(0, luma_squared / count - luminance ** 2)), 6),
    }


def luma(rgb):
    red, green, blue = rgb
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def audio_profile(levels, window):
    onsets = []
    previous = -90
    for index, level in enumerate(levels):
        timestamp = round(index * window, 6)
        if level is not None and level >= -45 and level - previous >= 6:
            if not onsets or timestamp - onsets[-1] >= 0.199999:
                onsets.append(timestamp)
        previous = max(-90, level) if level is not None else -90
    return {"window_seconds": window, "energy_dbfs": levels, "onset_peaks_seconds": onsets}


def read_ratio(data):
    numerator, denominator = data["numerator"], data["denominator"]
    if any(type(value) is not int or not 0 < value <= 2_147_483_647 for value in (numerator, denominator)):
        raise ValueError("Expected a positive rational number")
    return Fraction(numerator, denominator)


def number(value, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError("Blueprint measurement is outside its valid range")
    return value


def render_geometry(video):
    """Validate the reference geometry and find the even output dimensions."""
    rate, aspect = read_ratio(video["fps"]), read_ratio(video["aspect_ratio"])
    width, height = video["width"], video["height"]
    if any(type(value) is not int or not 1 <= value <= MAX_DIMENSION for value in (width, height)):
        raise ValueError(f"Unsupported frame size: dimensions must be at most {MAX_DIMENSION} pixels")
    if rate > 240:
        raise ValueError("Unsupported frame rate: the blueprint can render at most 240 frames per second")
    if not Fraction(1, 100) <= aspect <= 100:
        raise ValueError("Unsupported aspect ratio")
    out_width = max(2, round(height * aspect) // 2 * 2)
    if out_width > MAX_DIMENSION:
        raise ValueError(f"Unsupported output frame size: display width exceeds {MAX_DIMENSION} pixels")
    return rate, aspect, out_width, max(2, height // 2 * 2)


def _frame(time, rate):
    return round(Fraction(str(time)) * rate)


def _duration_frames(duration, rate):
    number(duration, 0, (2 ** 31 + Fraction(1, 2)) / rate)
    frames = _frame(duration, rate)
    if frames < 1:
        raise ValueError("The timeline is too short for one output frame")
    return frames


def _check_shots(count):
    if count > MAX_SHOTS:
        raise ValueError(f"The blueprint can render at most {MAX_SHOTS} shots")


def timing_on_grid(duration, cuts, rate):
    """Project measured cuts onto distinct, interior boundaries of the output."""
    last = _duration_frames(duration, rate)
    measured_frames = {_frame(cut, rate) for cut in cuts}
    frame_cuts = sorted(frame for frame in measured_frames if 0 < frame < last)
    _check_shots(len(frame_cuts) + 1)
    times = [round(float(frame / rate), 6) for frame in [0, *frame_cuts, last]]
    return {
        "duration_seconds": times[-1],
        "cuts_seconds": times[1:-1],
        "shot_durations_seconds": [round(end - start, 6) for start, end in zip(times, times[1:])],
        "measured_duration_seconds": duration,
        "measured_cuts_seconds": cuts,
    }


def render_parameters(data):
    """Validate the fields consumed by the renderer and round cumulative cut times."""
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Expected edit blueprint version 1")
    rate, aspect, width, height = render_geometry(data["video"])
    duration = data["duration_seconds"]
    last = _duration_frames(duration, rate)
    cuts, shots = data["cuts_seconds"], data["shot_durations_seconds"]
    if not isinstance(cuts, list) or not isinstance(shots, list) or len(shots) != len(cuts) + 1:
        raise ValueError("Cut timestamps and shot durations must describe the same timeline")
    _check_shots(len(shots))
    boundaries = [0, *(number(cut, 0, duration) for cut in cuts), duration]
    for start, end, shot in zip(boundaries, boundaries[1:], shots):
        if end <= start or abs(number(shot, 0, duration) - (end - start)) > 0.000002:
            raise ValueError("Shot durations must match the ordered cut timestamps")
    frames = [0, *(_frame(time, rate) for time in boundaries[1:-1]), last]
    if any(end <= start for start, end in zip(frames, frames[1:])):
        raise ValueError("Each shot must occupy at least one output frame")
    color = data["color"]
    mean = color["mean_rgb"]
    if not isinstance(mean, list) or len(mean) != 3:
        raise ValueError("Expected three mean color channels")
    for value in mean:
        number(value, 0, 255)
    number(color["contrast"], 0, 127.5)
    return rate, aspect, width, height, frames, color


def grade(source, reference):
    """Match global contrast and channel means with bounded adjustments."""
    gain = 1.0
    if source["contrast"] >= 1:
        gain = min(1.5, max(0.67, reference["contrast"] / source["contrast"]))
    channels = []
    for name, before, after in zip("rgb", source["mean_rgb"], reference["mean_rgb"]):
        offset = min(32, max(-32, after - (128 + (before - 128) * gain)))
        channels.append(f"{name}='clip((val-128)*{gain:.8f}+128+({offset:.8f}),0,255)'")
    return "format=rgb24,lutrgb=" + ":".join(channels)
