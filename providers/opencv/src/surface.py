"""Pin artwork to a flat surface that moves through a shot.

Generated video keeps redrawing lettering, so the lettering is never followed. The points come from the edge of
the surface and what surrounds it, and every frame is measured against the frame where the corners were marked.
"""
import os
import re
import subprocess
import tempfile
from contextlib import closing

import cv2
import numpy as np

LONGEST = 60           # seconds
TRACK_SIDE = 1280      # frames are followed at this size
FLAT_SIDE = 480        # the surface is compared with itself at this size, seen straight on
FEWEST = 12            # points that must agree on the movement
LUMA = np.float32([0.114, 0.587, 0.299])
EXACT = ["-sws_flags", "bicubic+accurate_rnd+full_chroma_int+full_chroma_inp"]     # the default darkens every pixel a little


class Lost(Exception):
    pass


class DecodeError(Exception):
    pass


def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def corners(text, size):
    """Four x,y pairs clockwise from the top left. Up to 1 they are shares of the picture, otherwise pixels."""
    numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", text)]
    if len(numbers) != 8:
        raise ValueError(f"expected 4 corners as x,y pairs, got {len(numbers)} numbers")
    quad = np.float32(numbers).reshape(4, 2)
    if np.abs(quad).max() <= 1:
        quad *= size
    following = np.roll(quad, -1, 0)
    after = np.roll(quad, -2, 0)
    turns = np.cross(following - quad, after - following)
    if turns.min() <= 0 or cv2.contourArea(quad) < 0.0005 * size[0] * size[1]:
        raise ValueError("the corners must go clockwise from the top left around an area that is not tiny")
    return quad


def _check_mp4_length(path):
    """A cut exactly between packets can look like normal EOF even with strict decoding."""
    with open(path, "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        offset = 0
        while offset + 8 <= size:
            stream.seek(offset)
            head = stream.read(16)
            length = int.from_bytes(head[:4], "big")
            if length == 1:
                length = int.from_bytes(head[8:16], "big")
            if length < 8:     # zero means this box extends to EOF
                return
            offset += length
            if head[4:8] == b"mdat" and offset > size:
                raise DecodeError("the video ends before all its media data is present")


class Clip:
    """Upright frames at a steady rate, read as often as needed."""

    def __init__(self, path):
        video = cv2.VideoCapture(path)
        video.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        self.fps = video.get(cv2.CAP_PROP_FPS) or 30.0
        ok, first = video.read()
        # Raw frames keep their pixel grid but lose the pixel aspect ratio. OpenCV
        # reports the stored ratio even after turning a phone recording upright.
        x, y = int(video.get(cv2.CAP_PROP_SAR_NUM)), int(video.get(cv2.CAP_PROP_SAR_DEN))
        if video.get(cv2.CAP_PROP_ORIENTATION_META) % 180 == 90:
            x, y = y, x
        self.sar = f"{x}/{y}" if min(x, y) > 0 else "1/1"
        video.release()
        if not ok:
            raise DecodeError("no picture could be read from this file")
        self.path, self.size = path, (first.shape[1], first.shape[0])
        about = subprocess.run([ffmpeg(), "-hide_banner", "-i", path], capture_output=True, text=True,
                               encoding="utf-8", errors="replace").stderr
        if "Input #0, mov," in about:
            _check_mp4_length(path)
        self.bt709 = "bt709" in next((line for line in about.splitlines() if "Video:" in line), "")

    def __iter__(self):
        width, height = self.size
        args = [ffmpeg(), "-v", "error", "-xerror", "-abort_on", "empty_output", "-i", self.path,
                "-map", "0:v:0", "-r", f"{self.fps:.6f}", *EXACT, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                while raw := process.stdout.read(width * height * 3):
                    if len(raw) != width * height * 3:
                        raise DecodeError("the video ended in the middle of a frame")
                    yield np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                if process.wait():
                    raise DecodeError("the video is damaged or incomplete")
            finally:
                if process.poll() is None:      # the consumer stopped early
                    process.kill()


def inside(shape, quad, grow=0.0):
    mask = np.zeros(shape, np.uint8)
    middle = quad.mean(0)
    cv2.fillConvexPoly(mask, np.int32(np.rint(middle + (quad - middle) * (1 + grow))), 255)
    return mask


def follow(frames, shape, start, quad, surroundings, fps):
    """One 3x3 map per frame, from the marked frame to that frame. Walks out from the marked frame both ways."""
    count, height, width = shape
    stride = height * width

    def read(i):
        frames.seek(i * stride)
        return np.frombuffer(frames.read(stride), np.uint8).reshape(height, width)

    def points(frame, move):
        now = cv2.perspectiveTransform(quad[None], move)[0]
        ring = inside(frame.shape, now, surroundings)
        ring[inside(frame.shape, now, -0.06) > 0] = 0
        found = cv2.goodFeaturesToTrack(frame, 600, 0.01, 5, mask=ring)
        if found is None:
            return np.empty((0, 1, 2), np.float32), np.empty((0, 1, 2), np.float32)
        return found, cv2.perspectiveTransform(found, np.linalg.inv(move)).astype(np.float32)

    look = {"winSize": (21, 21), "maxLevel": 4}

    def matched(a, b, found):
        there, ok, _ = cv2.calcOpticalFlowPyrLK(a, b, found, None, **look)
        back, ok2, _ = cv2.calcOpticalFlowPyrLK(b, a, there, None, **look)
        return there, (ok.ravel() > 0) & (ok2.ravel() > 0) & (np.abs(back - found).max((1, 2)) < 1)

    def settle(frame, move):
        """Compare directly with the marked frame, so that small errors do not add up along the way."""
        straight = cv2.warpPerspective(frame, move, frame.shape[::-1], flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        there, good = matched(reference, straight, first)
        if good.sum() < 2 * FEWEST:
            return move
        nudge, agree = cv2.findHomography(first[good], there[good], cv2.RANSAC, 1.5)
        if nudge is None or agree.sum() < max(2 * FEWEST, 0.5 * good.sum()):
            return move
        hull = cv2.convexHull(first[good][agree.ravel() > 0])
        if min(cv2.pointPolygonTest(hull, (float(x), float(y)), False) for x, y in quad) < 0:
            return move                                 # points on one side only say little about the far corners
        shift = np.abs(cv2.perspectiveTransform(quad[None], nudge)[0] - quad).max()
        return move @ nudge if shift < 0.05 * np.sqrt(area) else move

    reference = read(start)
    moves = [None] * count
    moves[start] = np.eye(3)
    area = cv2.contourArea(quad)
    first, origin = points(reference, moves[start])
    for step, end in ((1, count), (-1, -1)):
        previous = reference
        here, marked = first, origin
        enough = max(FEWEST, len(here) // 2)
        for i in range(start + step, end, step):
            frame = read(i)
            move = None
            if len(here) >= FEWEST:
                there, good = matched(previous, frame, here)
                there, marked = there[good], marked[good]
                if len(there) >= FEWEST:
                    move, agree = cv2.findHomography(marked, there, cv2.RANSAC, 2.5)
            if move is not None:
                now = cv2.perspectiveTransform(quad[None], move)[0]
                size = cv2.contourArea(now) / area
                if agree.sum() < FEWEST or not cv2.isContourConvex(now) or not 0.02 < size < 50:
                    move = None
            if move is None:
                raise Lost(f"lost the surface at {i / fps:.2f} s")
            moves[i] = move = settle(frame, move)
            previous = frame
            here = there[agree.ravel() > 0]
            marked = cv2.perspectiveTransform(here, np.linalg.inv(move)).astype(np.float32)
            if len(here) < enough:
                more, extra = points(frame, move)
                here, marked = np.concatenate([here, more]), np.concatenate([marked, extra])
    return moves


class Surface:
    """What the surface normally looks like, to tell its light, and whatever passes in front, from its lettering."""

    def __init__(self, views):
        self.usual = np.median(np.stack(views), 0).astype(np.float32)
        height, width = self.usual.shape[:2]
        self.unit = max(3, round(max(width, height) * 0.045)) | 1
        near = np.ones((self.unit, self.unit), np.uint8)
        # lettering that shifts a little still finds its own tones nearby
        self.low, self.high = cv2.erode(self.usual, near), cv2.dilate(self.usual, near)
        # coloured lettering is off the line by itself; hairlines are only mixtures from people who passed
        stray = cv2.morphologyEx(self.away(self.usual, 1), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        self.stray = cv2.dilate(stray, near)
        self.luma = self.usual @ LUMA
        spread = (self.high - self.low).max(2)
        self.plain = (spread < max(24, np.percentile(spread, 25))) & (self.luma > 20)
        bright = np.percentile(self.luma, 97)
        paper = self.usual[self.luma >= bright].mean(0)
        self.white = np.clip(paper / 245, 0.3, 1.05)
        self.still = np.ones((height, width, 3), np.float32)
        if np.median(self.luma) > 0.6 * bright:        # a light surface shows the shadows that lie on it all the time
            wide = np.ones((self.unit * 3 | 1,) * 2, np.uint8)
            blank = cv2.morphologyEx(self.usual, cv2.MORPH_CLOSE, wide)          # the surface without its lettering
            blank = cv2.GaussianBlur(blank, (0, 0), self.unit * 0.3) / np.maximum(paper, 1)
            level = (blank @ LUMA)[..., None]
            tint = blank / np.maximum(level, 0.01)     # shade is cooler than sun, but a coloured panel is not a shadow
            strange = np.abs(tint - 1).max(2, keepdims=True)
            tint = 1 + (tint - 1) * np.clip((0.5 - strange) / 0.25, 0, 1)
            self.still = np.clip(level, 0.3, 1) * tint

    def away(self, view, lit):
        """Distance of each colour from the blend between the darkest and the lightest tone around it."""
        low, reach = self.low * lit, (self.high - self.low) * lit
        along = ((view - low) * reach).sum(2) / np.maximum((reach * reach).sum(2), 1)
        return np.linalg.norm(view - low - reach * np.clip(along, 0, 1)[..., None], axis=2)

    def read(self, view):
        """(light, front): brightness against the usual, and 0 to 1 where something is in the way."""
        view = view.astype(np.float32)
        luma = view @ LUMA
        ratio = luma / np.maximum(self.luma, 1)
        tone = np.abs(view / (view.sum(2, keepdims=True) + 1) - self.usual / (self.usual.sum(2, keepdims=True) + 1)).sum(2)
        trusted = (self.plain & (ratio > 0.35) & (ratio < 1.8) & (tone < 0.09)).astype(np.float32)
        light = np.zeros_like(luma)
        known = np.zeros_like(luma)
        for sigma, weight in ((self.unit * 0.5, 1.0), (self.unit * 3, 1e-2), (self.unit * 12, 1e-4)):
            light += weight * cv2.GaussianBlur(ratio * trusted, (0, 0), sigma)
            known += weight * cv2.GaussianBlur(trusted, (0, 0), sigma)
        light = np.where(known > 1e-7, light / np.maximum(known, 1e-7), 1)
        lit = light[..., None]
        odd = self.away(view, lit) > 26 + self.stray
        # an even area whose tone is neither the lettering nor what it is written on, such as a grey coat
        small = np.ones((max(3, self.unit // 3) | 1,) * 2, np.uint8)
        even = cv2.dilate(luma, small) - cv2.erode(luma, small) < 14
        dark, pale = (self.low @ LUMA) * light, (self.high @ LUMA) * light
        between = (luma - dark > 0.25 * (pale - dark)) & (pale - luma > 0.3 * (pale - dark)) & (pale - dark > 60)
        odd = (odd | (even & between)).astype(np.uint8)
        odd = cv2.morphologyEx(odd, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        rim = self.unit                                # room around it, so a gap next to the edge is not closed
        odd = cv2.copyMakeBorder(odd, rim, rim, rim, rim, cv2.BORDER_CONSTANT, value=0)
        odd = cv2.morphologyEx(odd, cv2.MORPH_CLOSE, np.ones((self.unit,) * 2, np.uint8))[rim:-rim, rim:-rim].copy()
        front = np.zeros_like(odd)
        for shape in cv2.findContours(odd, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(shape)
            cut = x == 0 or y == 0 or x + w == odd.shape[1] or y + h == odd.shape[0]
            if cv2.contourArea(shape) > (0.001 if cut else 0.012) * odd.size:     # lettering that moved is small and inside
                cv2.drawContours(front, [shape], -1, 1, -1)
        thin = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(3, self.unit // 2) | 1,) * 2)
        front = cv2.morphologyEx(front, cv2.MORPH_OPEN, thin)        # tails of the old lettering that touch a person
        return light.astype(np.float32), front.astype(np.float32)


def artwork(path):
    # imread cannot open a Windows path with letters outside the system's code page
    data = np.fromfile(path, np.uint8)
    # IMREAD_UNCHANGED preserves transparency but ignores EXIF rotation. JPEG has no alpha.
    mode = cv2.IMREAD_COLOR if data[:2].tobytes() == b"\xff\xd8" else cv2.IMREAD_UNCHANGED
    picture = cv2.imdecode(data, mode)
    if picture is None:
        raise ValueError("the artwork is not a picture that can be read")
    if picture.dtype != np.uint8:
        picture = cv2.convertScaleAbs(picture, alpha=1 / 257)
    if picture.ndim == 2:
        picture = cv2.cvtColor(picture, cv2.COLOR_GRAY2BGR)
    if picture.shape[2] == 3:
        picture = cv2.cvtColor(picture, cv2.COLOR_BGR2BGRA)
    picture = picture.astype(np.float32)
    picture[..., :3] *= picture[..., 3:] / 255
    return picture


def rectangle(width, height):
    return np.float32([[0, 0], [width, 0], [width, height], [0, height]])


def shrink(picture, quad):
    """Bring the artwork near the size it is shown at, so that small lettering does not shimmer."""
    height, width = picture.shape[:2]
    sides = np.linalg.norm(quad - np.roll(quad, -1, 0), axis=1)
    scale = max(max(sides[0], sides[2]) / width, max(sides[1], sides[3]) / height)
    if scale >= 1:
        return picture
    return cv2.resize(picture, (max(2, round(width * scale)), max(2, round(height * scale))), interpolation=cv2.INTER_AREA)


def replace(path, art_path, settings, out_dir):
    clip = Clip(path)
    marked = corners(settings["corners"], clip.size)
    art = artwork(art_path)
    scale = min(1.0, TRACK_SIDE / max(clip.size))
    small = tuple(max(1, round(side * scale)) for side in clip.size)
    out = os.path.join(out_dir, "video.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        grays = os.path.join(tmp, "frames")
        count = 0
        with open(grays, "wb") as f:                   # on disk: a minute of video does not fit in a small memory
            for picture in clip:
                count += 1
                if count > LONGEST * clip.fps + 1:
                    raise ValueError(f"this video is longer than {LONGEST} seconds; trim it to the shot first")
                f.write(cv2.resize(cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY), small, interpolation=cv2.INTER_AREA).tobytes())
        start = round(settings["at"] * clip.fps)
        if start >= count:
            raise ValueError(f"the corners are marked at {settings['at']} s but the video ends at {count / clip.fps:.2f} s")
        grow = np.diag([small[0] / clip.size[0], small[1] / clip.size[1], 1.0])
        # A traceback can retain frames after tracking fails. Read independent
        # bytes so Windows can remove the file as soon as this block exits.
        with open(grays, "rb") as frames:
            scaled = np.float32(marked * [grow[0, 0], grow[1, 1]])
            moves = follow(frames, (count, small[1], small[0]), start, scaled, settings["surroundings"], clip.fps)
        quads = [cv2.perspectiveTransform(marked[None], np.linalg.inv(grow) @ move @ grow)[0].astype(np.float32) for move in moves]

        sides = np.linalg.norm(marked - np.roll(marked, -1, 0), axis=1)
        wide, high = max(sides[0], sides[2]), max(sides[1], sides[3])
        flat = tuple(max(16, round(side * FLAT_SIDE / max(wide, high))) for side in (wide, high))
        square = rectangle(*flat)

        def straighten(picture, quad):
            return cv2.warpPerspective(picture, cv2.getPerspectiveTransform(quad, square), flat,
                                       flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

        every = max(1, count // 40)
        surface = Surface([straighten(picture, quads[min(i, count - 1)]) for i, picture in enumerate(clip) if i % every == 0])

        finished = os.path.join(tmp, "video.mp4")
        filters, colour = [], []
        if clip.bt709:
            filters.append("scale=out_color_matrix=bt709:out_range=tv")
            colour = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
        if any(side % 2 for side in clip.size):
            filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
        filters.append(f"setsar={clip.sar}:max=65535")
        with open(os.path.join(tmp, "log"), "w+b") as log:
            args = [ffmpeg(), "-y", "-v", "error", "-xerror", "-f", "rawvideo", "-pix_fmt", "bgr24",
                    "-s", "%dx%d" % clip.size, "-r", f"{clip.fps:.6f}", "-i", "-", "-i", path,
                    "-map", "0:v:0", "-map", "1:a:0?", "-vf", ",".join(filters), *colour, *EXACT,
                    "-c:v", "libx264", "-preset", "fast", "-crf", "17", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", finished]
            try:
                # Close the input pipe before waiting, even if painting a frame fails.
                with subprocess.Popen(args, stdin=subprocess.PIPE, stderr=log) as writer, closing(iter(clip)) as frames:
                    for picture, quad in zip(frames, quads, strict=True):
                        writer.stdin.write(paint(picture, quad, art, surface, straighten, square, settings).tobytes())
            except BrokenPipeError as exc:
                raise RuntimeError("the video encoder stopped before the last frame") from exc
            if writer.returncode:
                log.seek(0)
                raise RuntimeError(log.read().decode("utf-8", "replace")[-300:])
        has_audio = "Audio:" in subprocess.run([ffmpeg(), "-hide_banner", "-i", finished], capture_output=True, text=True,
                                               encoding="utf-8", errors="replace").stderr
        os.replace(finished, out)
    return {"path": out, "format": "mp4", "props": {
        "width": clip.size[0] + clip.size[0] % 2, "height": clip.size[1] + clip.size[1] % 2,
        "duration": round(count / clip.fps, 3), "has_audio": has_audio, "fps": round(clip.fps, 3)}}


def paint(picture, quad, art, surface, straighten, square, settings):
    size = picture.shape[1], picture.shape[0]
    light, front = surface.read(straighten(picture, quad))
    back = cv2.getPerspectiveTransform(square, quad)
    ready = shrink(art, quad)
    if settings["match_light"]:
        shade = cv2.resize(light[..., None] * surface.still, (ready.shape[1], ready.shape[0]), interpolation=cv2.INTER_LINEAR)
        ready = np.dstack([ready[..., :3] * shade * np.float32(surface.white), ready[..., 3]])
    move = cv2.getPerspectiveTransform(rectangle(ready.shape[1], ready.shape[0]), quad)
    layer = cv2.warpPerspective(ready.astype(np.float32), move, size, flags=cv2.INTER_LINEAR)   # premultiplied, so edges stay clean
    cover = layer[..., 3:] / 255
    if settings["keep_in_front"] and front.any():
        hidden = cv2.warpPerspective(front, back, size, flags=cv2.INTER_LINEAR)
        hidden = cv2.GaussianBlur(cv2.dilate(hidden, np.ones((3, 3), np.uint8)), (3, 3), 0)[..., None]
        layer, cover = layer * (1 - hidden), cover * (1 - hidden)
    return np.clip(picture * (1 - cover) + layer[..., :3] + 0.5, 0, 255).astype(np.uint8)
