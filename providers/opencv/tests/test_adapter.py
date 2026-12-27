"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/opencv/bin/python -I providers/opencv/tests/test_adapter.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
FIXTURES = os.path.join(HERE, "..", "..", "..", "conformance", "fixtures")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402

SIZE = (1000, 1000)


def ask(path, **settings):
    with tempfile.TemporaryDirectory() as out:
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.analyze.track-faces@1", "inputs": {"video": {"path": path}},
            "settings": settings, "output_dir": out}}
        reply = json.loads(subprocess.run([sys.executable, "-I", ADAPTER], input=json.dumps(request) + "\n",
                                          capture_output=True, text=True, check=True).stdout)
        if "error" in reply:
            return reply["error"]["data"]
        with open(reply["result"]["outputs"]["faces"]["path"], encoding="utf-8") as f:
            return json.load(f)


class ReplaceSurface(unittest.TestCase):
    """A sign whose wrong lettering keeps changing, on a wall seen by a moving camera, with someone walking past."""
    SIZE, COUNT, FPS = (480, 270), 30, 15
    PAPER, INK, COAT = (215, 228, 235), (40, 35, 30), (120, 70, 20)

    @classmethod
    def setUpClass(cls):
        import cv2
        import numpy as np
        import surface
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = tmp.name
        random = np.random.default_rng(5)
        width, height = cls.SIZE
        bricks = random.integers(40, 170, (90, 150), np.uint8)
        wall = cv2.cvtColor(cv2.resize(bricks, (900, 540), interpolation=cv2.INTER_CUBIC), cv2.COLOR_GRAY2BGR)
        sign = np.float32([[330, 190], [570, 190], [570, 350], [330, 350]])
        cls.truth, cls.people = [], []
        silent = os.path.join(cls.dir, "silent.avi")
        writer = cv2.VideoWriter(silent, cv2.VideoWriter_fourcc(*"FFV1"), cls.FPS, cls.SIZE)
        for i in range(cls.COUNT):
            u = i / (cls.COUNT - 1)
            scene = wall.copy()
            cv2.rectangle(scene, (324, 184), (576, 356), (20, 20, 20), -1)
            scene[190:350, 330:570] = cls.PAPER
            for row in range(3):
                x, y = 350 + int(5 * np.sin(i * .9 + row)), 235 + row * 45 + int(4 * np.cos(i * .7 + row))
                cv2.putText(scene, "WRNOG", (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.2, cls.INK, 4, cv2.LINE_AA)
            seen = np.float32([[90 + 60 * u, 60 + 20 * u], [800 - 20 * u, 40 + 50 * u],
                               [810 - 60 * u, 500 - 10 * u], [100 + 20 * u, 480 - 40 * u]])
            camera = cv2.getPerspectiveTransform(seen, np.float32([[0, 0], [width, 0], [width, height], [0, height]]))
            frame = cv2.warpPerspective(scene, camera, cls.SIZE, flags=cv2.INTER_AREA)
            frame = np.clip(frame * (1 - 0.35 * u), 0, 255).astype(np.uint8)
            person = np.zeros((height, width), np.uint8)
            cv2.rectangle(person, (int(-60 + 560 * u), 90), (int(-10 + 560 * u), height), 1, -1)
            frame[person > 0] = cls.COAT
            writer.write(frame)
            cls.truth.append(cv2.perspectiveTransform(sign[None], camera)[0])
            cls.people.append(person > 0)
        writer.release()
        cls.video = os.path.join(cls.dir, "shot.mkv")
        subprocess.run([surface.ffmpeg(), "-v", "error", "-i", silent, "-f", "lavfi", "-i", "sine=440:d=2", "-c:v", "copy",
                        "-c:a", "aac", cls.video], check=True)
        cls.silent = silent
        cls.art = os.path.join(cls.dir, "art.png")
        cv2.imwrite(cls.art, np.full((160, 240, 3), (60, 200, 60), np.uint8))

    def run_on(self, video=None, frame=0, **settings):
        out = tempfile.TemporaryDirectory()
        self.addCleanup(out.cleanup)
        settings = {"corners": " ".join(f"{x:.2f},{y:.2f}" for x, y in self.truth[frame]), "at": frame / self.FPS,
                    "surroundings": 0.35, "match_light": True, "keep_in_front": True, **settings}
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.composite.replace-surface@1", "settings": settings, "output_dir": out.name,
            "inputs": {"video": {"path": video or self.video}, "artwork": {"path": self.art}}}}
        reply = json.loads(subprocess.run([sys.executable, "-I", ADAPTER], input=json.dumps(request) + "\n",
                                          capture_output=True, text=True, check=True).stdout)
        if "error" in reply:
            self.assertEqual(os.listdir(out.name), [])
            return reply["error"]["data"], None
        video = reply["result"]["outputs"]["video"]
        import cv2
        capture, frames = cv2.VideoCapture(video["path"]), []
        while True:
            ok, picture = capture.read()
            if not ok:
                break
            frames.append(picture)
        capture.release()
        return video, frames

    def test_artwork_covers_the_sign_and_stays_behind_people(self):
        import cv2
        import numpy as np
        for marked in (0, 15):
            video, frames = self.run_on(frame=marked)
            self.assertEqual(len(frames), self.COUNT)
            self.assertTrue(video["props"]["has_audio"])
            for i, (frame, quad, person) in enumerate(zip(frames, self.truth, self.people)):
                with self.subTest(marked=marked, frame=i):
                    sign = np.zeros(person.shape, np.uint8)
                    cv2.fillConvexPoly(sign, np.int32(np.rint(quad)), 1)
                    core = cv2.erode(sign, np.ones((7, 7))) > 0
                    clear = core & (cv2.dilate(person.astype(np.uint8), np.ones((9, 9))) == 0)
                    walker = core & (cv2.erode(person.astype(np.uint8), np.ones((7, 7))) > 0)
                    pixels = frame.astype(int)
                    green = pixels[..., 1] - pixels[..., [0, 2]].max(2) > 40
                    around = (cv2.dilate(sign, np.ones((11, 11))) == 0) & ~person
                    if clear.sum() > 200:
                        self.assertGreater(green[clear].mean(), 0.97)
                    if walker.sum() > 200:
                        self.assertLess(green[walker].mean(), 0.03)
                    self.assertEqual(green[around].sum(), 0)

    def test_light_follows_the_scene(self):
        import numpy as np

        def level(frame, quad):
            x, y = np.rint(quad.mean(0)).astype(int)
            return frame[y - 5:y + 5, x + 25:x + 35, 1].mean()

        _, lit = self.run_on(frame=15)
        _, flat = self.run_on(frame=15, match_light=False)
        self.assertLess(level(lit[-1], self.truth[-1]) / level(lit[0], self.truth[0]), 0.8)
        self.assertAlmostEqual(level(flat[-1], self.truth[-1]) / level(flat[0], self.truth[0]), 1, delta=0.05)

    def test_lasting_shade_keeps_its_depth_and_tint(self):
        import cv2
        import numpy as np
        import surface
        view = np.full((180, 480, 3), (150, 180, 200), np.uint8)
        view[:, 300:] = (108, 110, 108)                        # cool shade over the right side
        cv2.putText(view, "WRNOG", (30, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (30, 30, 30), 4, cv2.LINE_AA)
        still = surface.Surface([view] * 3).still
        np.testing.assert_allclose(still[20:160, 20:260], 1, atol=0.04)
        np.testing.assert_allclose(still[90, 420], np.divide((108, 110, 108), (150, 180, 200)), atol=0.04)

    def test_a_person_half_past_the_edge_stays_in_front(self):
        import numpy as np
        import surface
        paper = np.full((180, 480, 3), (150, 180, 200), np.uint8)
        look = surface.Surface([paper] * 3)
        leaving, inside = paper.copy(), paper.copy()
        leaving[130:, 470:] = self.COAT
        inside[100:, 440:470] = self.COAT
        self.assertGreater(look.read(leaving)[1][140:, 472:].mean(), 0.95)
        front = look.read(inside)[1]
        self.assertGreater(front[110:, 445:465].mean(), 0.95)
        self.assertEqual(front[110:, 474:].max(), 0)           # the sign is visible again between them and the edge

    def test_the_rest_of_the_picture_keeps_its_colours(self):
        import cv2
        import numpy as np
        source = cv2.VideoCapture(self.silent)
        _, frames = self.run_on(self.silent)
        for i, frame in enumerate(frames):
            before = source.read()[1]
            sign = np.zeros(before.shape[:2], np.uint8)
            cv2.fillConvexPoly(sign, np.int32(np.rint(self.truth[i])), 1)
            rest = cv2.dilate(sign, np.ones((11, 11))) == 0
            self.assertLess(abs((frame.astype(float) - before)[rest].mean()), 0.7)
        source.release()

    def test_shares_and_silent_video(self):
        shares = " ".join(f"{x / self.SIZE[0]:.5f},{y / self.SIZE[1]:.5f}" for x, y in self.truth[0])
        video, frames = self.run_on(self.silent, corners=shares)
        self.assertFalse(video["props"]["has_audio"])
        self.assertEqual(len(frames), self.COUNT)

    def test_truncated_shot_never_publishes_a_shorter_video(self):
        import surface
        path = os.path.join(self.dir, "truncated.mp4")
        subprocess.run([surface.ffmpeg(), "-v", "error", "-i", self.silent, "-c:v", "libx264",
                        "-g", "1", "-movflags", "+faststart", path], check=True)
        os.truncate(path, os.path.getsize(path) // 2)
        problem, _ = self.run_on(path)
        self.assertEqual(problem["code"], "input.unreadable")

    def test_mp4_cut_between_complete_frames_is_still_incomplete(self):
        import surface
        path = os.path.join(self.dir, "missing-packets.mp4")
        subprocess.run([surface.ffmpeg(), "-v", "error", "-i", self.silent, "-frames:v", "8", "-c:v", "libx264",
                        "-g", "1", "-movflags", "+faststart", path], check=True)
        packets = subprocess.check_output([surface.ffmpeg(), "-v", "error", "-i", path, "-c:v", "copy",
                                           "-f", "framecrc", "-"], text=True)
        sizes = [int(line.split(",")[4]) for line in packets.splitlines() if not line.startswith("#")]
        os.truncate(path, os.path.getsize(path) - sum(sizes[-4:]))
        problem, _ = self.run_on(path)
        self.assertEqual(problem.get("code"), "input.unreadable")

    def test_tracking_failure_closes_frame_file_even_if_tracker_retains_it(self):
        import surface
        settings = {"corners": " ".join(f"{x},{y}" for x, y in self.truth[0]), "at": 0, "surroundings": 0.35}
        with tempfile.TemporaryDirectory() as out:
            # Retain the tracker's argument just as a traceback would. Windows
            # cannot remove the temporary directory while the file is in use.
            with patch.object(surface, "follow", side_effect=surface.Lost("cut")) as tracker:
                with self.assertRaisesRegex(surface.Lost, "cut"):
                    surface.replace(self.silent, self.art, settings, out)
            frames = tracker.call_args.args[0]
            self.assertTrue(frames.closed)
            self.assertEqual(os.listdir(out), [])

    def test_paint_failure_closes_encoder_and_preserves_previous_output(self):
        import surface
        settings = {"corners": " ".join(f"{x},{y}" for x, y in self.truth[0]),
                    "at": 0, "surroundings": 0.35, "match_light": False, "keep_in_front": False}
        with tempfile.TemporaryDirectory() as out:
            previous = os.path.join(out, "video.mp4")
            with open(previous, "wb") as f:
                f.write(b"previous")
            with patch.object(surface, "paint", side_effect=RuntimeError("paint failed")):
                with self.assertRaisesRegex(RuntimeError, "paint failed"):
                    surface.replace(self.silent, self.art, settings, out)
            self.assertEqual(os.listdir(out), ["video.mp4"])
            with open(previous, "rb") as f:
                self.assertEqual(f.read(), b"previous")

    def test_non_square_pixels_keep_their_shape_even_when_rotated(self):
        import surface
        wide = os.path.join(self.dir, "wide.mp4")
        rotated = os.path.join(self.dir, "rotated.mp4")
        subprocess.run([surface.ffmpeg(), "-v", "error", "-i", self.silent, "-frames:v", "4",
                        "-vf", "setsar=4/3", "-c:v", "libx264", wide], check=True)
        subprocess.run([surface.ffmpeg(), "-v", "error", "-display_rotation", "90", "-i", wide,
                        "-c", "copy", rotated], check=True)
        for path, size, sar in ((wide, self.SIZE, "4:3"), (rotated, self.SIZE[::-1], "3:4")):
            with self.subTest(path=path):
                result, frames = self.run_on(path, corners="0.3,0.3 0.7,0.3 0.7,0.7 0.3,0.7")
                self.assertEqual(len(frames), 4)
                self.assertEqual(frames[0].shape[:2], size[::-1])
                info = subprocess.run([surface.ffmpeg(), "-hide_banner", "-i", result["path"]],
                                      capture_output=True, text=True).stderr
                self.assertIn("SAR " + sar, info)

    def test_artwork_respects_jpeg_orientation(self):
        import cv2
        import numpy as np
        import surface
        artwork = np.zeros((20, 40, 3), np.uint8)
        artwork[:, :20, 2] = 255
        jpeg = cv2.imencode(".jpg", artwork)[1].tobytes()
        # EXIF orientation 6 displays the red left half at the top.
        exif = bytes.fromhex("ffe1 0022 457869660000 49492a00 08000000 0100 1201 0300 01000000 06000000 00000000")
        path = os.path.join(self.dir, "upright.jpg")
        with open(path, "wb") as f:
            f.write(jpeg[:2] + exif + jpeg[2:])
        upright = surface.artwork(path)
        self.assertEqual(upright.shape, (40, 20, 4))
        self.assertGreater(upright[5, 10, 2], 245)
        self.assertLess(upright[35, 10, 2], 10)

    def test_bad_requests_are_explained(self):
        for settings in ({"corners": "0.1,0.1 0.9,0.1"}, {"corners": "0.1,0.1 0.1,0.9 0.9,0.9 0.9,0.1"},
                         {"corners": "0.1,0.1 0.9,0.9 0.9,0.1 0.1,0.9"}, {"at": 9}):
            with self.subTest(settings=settings):
                self.assertEqual(self.run_on(**settings)[0]["code"], "input.invalid")

    def test_a_cut_is_reported_with_its_time(self):
        import cv2
        import numpy as np
        path = os.path.join(self.dir, "cut.avi")
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"FFV1"), self.FPS, self.SIZE)
        capture = cv2.VideoCapture(self.silent)
        for i in range(20):
            frame = capture.read()[1]
            writer.write(frame if i < 10 else np.full_like(frame, 90))
        capture.release()
        writer.release()
        problem, _ = self.run_on(path)
        self.assertEqual(problem["code"], "input.unsuitable")
        self.assertIn("0.67 s", problem["message"])


class Blocking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = tmp.name

    def preview(self, plan, **settings):
        path = os.path.join(self.out, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        settings = {"fps": 24, "portrait": False, "vertical_fov": 42, **settings}
        params = {"capability": "video.generate.blocking@1", "inputs": {"plan": {"path": path}},
                  "settings": settings, "output_dir": self.out}
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": params})
        return json.loads(subprocess.run([sys.executable, "-I", ADAPTER], input=request + "\n",
                                         text=True, capture_output=True, check=True).stdout)

    def test_decoded_portrait_crossing(self):
        import cv2
        import numpy as np
        result = self.preview({"duration": 1, "actors": [[[-0.5, 0, 0], [0.5, 0, 0]]]}, fps=10, portrait=True)
        video = result["result"]["outputs"]["video"]
        self.assertEqual(video["props"]["duration"], 1)
        capture = cv2.VideoCapture(video["path"])
        try:
            self.assertEqual(capture.get(cv2.CAP_PROP_FPS), 10)
            centres = []
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                self.assertEqual(frame.shape[:2], (640, 360))
                centres.append(np.where(frame[:, :, 2] > 200)[1].mean())
            self.assertEqual(len(centres), 10)
            self.assertLess(centres[0], 150)
            self.assertGreater(centres[-1], 210)
        finally:
            capture.release()

    def test_tilt_keeps_feet_on_target(self):
        import blocking
        import numpy as np
        camera = np.array([[0, 1, 6], [0, 6, 2]])
        origin = np.zeros((2, 3))
        for t in (0, 0.5, 1):
            with self.subTest(t=t):
                frame = blocking.frame((640, 360), 469, camera, origin, [origin], t)
                # The camera aims at the feet, so they stay at the frame centre.
                self.assertEqual(np.flatnonzero(frame[:, 320, 2] > 200)[-1], 180)

    def test_bad_camera_never_publishes_a_partial_clip(self):
        for fps in (9, 24):
            for move in ({"camera": [[0, 1, 2], [0, 1, -2]]},
                         {"camera": [[0, 6, 0]] * 2, "target": [[-1, 0, 0], [2, 0, 0]]}):
                with self.subTest(fps=fps, move=move):
                    reply = self.preview({"duration": 1, **move}, fps=fps)
                    self.assertEqual(reply["error"]["data"]["code"], "input.invalid")
                    self.assertEqual(os.listdir(self.out), ["plan.json"])

    def test_camera_can_pass_beside_target(self):
        reply = self.preview({"duration": 1, "camera": [[0.5, 1, 2], [0.5, 1, -2]]})
        self.assertIn("video", reply["result"]["outputs"])

    def test_bad_shot_plans(self):
        for plan in [{"duration": 3600}, {"duration": 1, "actors": []},
                     {"duration": 1, "camera": [[0, 1], [0, 0, 0]]},
                     {"duration": 1, "camera": [[0, 6, 0]] * 2},
                     {"duration": 1, "target": [[101, 0, 0]] * 2},
                     {"duration": 1, "padding": " " * 65536}]:
            with self.subTest(keys=list(plan)):
                self.assertEqual(self.preview(plan)["error"]["data"]["code"], "input.invalid")

    def test_encoder_failure_preserves_previous_output(self):
        path = os.path.join(self.out, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"duration": 1}, f)
        output = os.path.join(self.out, "blocking.mp4")
        with open(output, "wb") as f:
            f.write(b"previous")
        with patch("cv2.VideoWriter") as writer, self.assertRaises(adapter.ProviderError) as raised:
            writer.return_value.isOpened.return_value = False
            adapter.preview(path, {"fps": 24, "portrait": False, "vertical_fov": 42}, self.out)
        self.assertIn("MP4", raised.exception.fix)
        with open(output, "rb") as f:
            self.assertEqual(f.read(), b"previous")
        self.assertEqual(sorted(os.listdir(self.out)), ["blocking.mp4", "plan.json"])

    def test_front_marker_occludes_rear(self):
        import blocking
        import numpy as np
        eye = np.array([[0, 1, 6]] * 2)
        target = np.array([[0, 1, 0]] * 2)
        near = np.array([[0, 0, 1]] * 2)
        far = np.array([[0, 0, 0]] * 2)
        front = blocking.frame((640, 360), 400, eye, target, [near, far], 0)
        reverse = blocking.frame((640, 360), 400, eye, target, [far, near], 0)
        self.assertGreater(front[165, 320, 2], reverse[165, 320, 2])


class Faces(unittest.TestCase):
    def test_one_moving_face_is_one_track_that_follows_it(self):
        found = ask(os.path.join(FIXTURES, "video", "face.mp4"))
        self.assertEqual((found["count"], found["width"], found["height"]), (1, 480, 270))
        boxes = found["faces"][0]["boxes"]
        self.assertGreater(len(boxes), 20)
        for time, x, _y, _w, _h in boxes:                      # the test face moves 100 pixels a second
            self.assertAlmostEqual((x - boxes[0][1]) * 480, 100 * time, delta=5)

    def test_the_same_video_gives_the_same_answer(self):
        path = os.path.join(FIXTURES, "video", "face.mp4")
        self.assertEqual(ask(path), ask(path))

    def test_a_phone_held_upright_is_seen_upright(self):
        import struct
        with open(os.path.join(FIXTURES, "video", "face.mp4"), "rb") as f:
            data = f.read()
        flat = struct.pack(">9i", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
        track = data.index(flat, data.index(b"tkhd"))                      # the picture's own turn, not the movie's
        turned = struct.pack(">9i", 0, 65536, 0, -65536, 0, 0, 270 << 16, 0, 1 << 30)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "turned.mp4")
            with open(path, "wb") as f:
                f.write(data[:track] + turned + data[track + 36:])
            found = ask(path)
        self.assertEqual((found["width"], found["height"]), (270, 480))

    def test_no_faces_is_an_answer_not_an_error(self):
        self.assertEqual(ask(os.path.join(FIXTURES, "video", "clip.mp4"))["faces"], [])

    def test_a_file_that_is_not_a_video_says_so(self):
        self.assertEqual(ask(os.path.join(FIXTURES, "text", "sample.txt"))["code"], "input.unreadable")


class Joining(unittest.TestCase):
    def test_brief_sightings_are_available_without_changing_the_camera_tracks(self):
        steady, brief = (0.1, 0.2, 0.1, 0.2), (0.7, 0.2, 0.1, 0.2)
        seen = [(0, [steady]), (0.1, [steady, brief]), (0.2, [steady, brief]), (0.3, [steady])]
        with tempfile.TemporaryDirectory() as folder, patch.object(adapter, "look", return_value=(seen, SIZE, 0.4)):
            output = adapter.track_faces("input.mp4", {}, folder)["faces"]
            with open(output["path"], encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(data["count"], 1)
        self.assertEqual(len(data["faces"][0]["boxes"]), 4)
        self.assertEqual(data["brief"][0]["boxes"], [[0.1, *brief], [0.2, *brief]])

    def test_a_fast_mover_stays_one_face(self):
        seen = [(n / 8, [(0.05 + 0.08 * n, 0.4, 0.05, 0.07)]) for n in range(11)]
        self.assertEqual([len(t) for t in adapter.join(seen, SIZE)], [11])

    def test_two_people_side_by_side_do_not_swap(self):
        seen = [(n / 8, sorted([(0.3 + 0.002 * n, 0.4, 0.08, 0.1), (0.5 - 0.002 * n, 0.4, 0.08, 0.1)])) for n in range(20)]
        for track in adapter.join(seen, SIZE):
            self.assertLess(max(abs(a[1] - b[1]) for a, b in zip(track, track[1:])), 0.01)

    def test_a_turned_head_is_the_same_face_and_a_glimpse_is_nothing(self):
        face = (0.4, 0.4, 0.08, 0.1)
        seen = [(n / 8, [face] if not 5 < n < 10 else []) for n in range(20)] + [(2.5, [face, (0.9, 0.9, 0.02, 0.03)])]
        self.assertEqual(len(adapter.join(seen, SIZE)), 1)


if __name__ == "__main__":
    unittest.main()
