"""Which part of the picture to hide at each moment. Plain arithmetic: no video, no files.

Hiding too much is harmless and hiding too little shows someone's face, so every doubt is settled by
hiding more: each mask covers an area from where it is to where it is about to be, and parts of a
mask's pixel count as whole ones.
"""
import math


def masks(tracks, size, rate, grow, linger, oval):
    """Yield one grey picture (0 shown, 255 hidden) for each 1/rate of a second, without end.

    tracks  [[(time, x, y, width, height)]] with boxes as fractions of the picture
    size    width and height of a mask, in pixels
    """
    spans = [(track[0][0] - linger, track[-1][0] + linger, track) for track in tracks]
    clear = bytes(size[0] * size[1])
    n = 0
    while True:
        # a little early and late: clocks in files are rounded, and a sighting counts for its whole picture
        start, end = n / rate - 0.01, (n + 1) / rate + 0.01
        mask = None
        for first, last, track in spans:
            if start <= last and end >= first:
                mask = mask or bytearray(clear)
                times = [min(max(t, first), last) for t in (start, end)]
                _paint(mask, size, _around([box for t in times for box in _at(track, t)]), grow, oval)
        yield bytes(mask) if mask else clear
        n += 1


def _at(track, t):
    """The boxes to hide at a time: one between two sightings; before the first and after the last, where the
    area was seen and where it was heading."""
    if len(track) == 1:
        return [track[0][1:]]
    for a, b in zip(track, track[1:]):
        if a[0] <= t <= b[0]:
            return [_between(a, b, t)]
    seen, near = (track[0], track[1]) if t < track[0][0] else (track[-1], track[-2])
    x, y = _between(seen, near, t)[:2]
    return [seen[1:], (x, y, *seen[3:])]


def _between(a, b, t):
    k = (t - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0
    return tuple(p + (q - p) * k for p, q in zip(a[1:], b[1:]))


def _around(boxes):
    x, y = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y


def _paint(mask, size, box, grow, oval):
    width, height = size
    # one pixel more on each side, because the edge turns soft when the mask is enlarged
    across, down = box[2] * width * (0.5 + grow) + 1, box[3] * height * (0.5 + grow) + 1
    x, y = (box[0] + box[2] / 2) * width, (box[1] + box[3] / 2) * height
    for row in range(max(0, math.floor(y - down)), min(height, math.ceil(y + down))):
        reach = across
        if oval:
            away = max(0.0, row - y, y - row - 1) / down       # the part of this row nearest the middle
            reach *= math.sqrt(max(0.0, 1 - away * away))
        left, right = max(0, math.floor(x - reach)), min(width, math.ceil(x + reach))
        if left < right:
            mask[row * width + left:row * width + right] = b"\xff" * (right - left)
