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
