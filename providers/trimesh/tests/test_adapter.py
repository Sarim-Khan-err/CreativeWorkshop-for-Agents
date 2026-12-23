"""Provider tests for trimesh adapter."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
CUBE = os.path.join(ROOT, "conformance", "fixtures", "mesh", "cube.obj")


class TrimeshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, settings=None, mesh_path=CUBE):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(mesh_path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"mesh": {"path": mesh_path, "format": fmt}}, "output_dir": out_dir,
        }})[0]

    def painted(self, corners, faces):
        path = os.path.join(self.tmp, "painted.ply")
        with open(path, "w", encoding="ascii") as f:
            f.write(f"ply\nformat ascii 1.0\nelement vertex {len(corners)}\nproperty float x\nproperty float y\n"
                    f"property float z\nelement face {len(faces)}\nproperty list uchar int vertex_indices\n"
                    "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
                    + "\n".join(corners + faces) + "\n")
        return path

    def test_meshes_with_a_colour_per_face(self):
        path = self.painted(["0 0 0", "1 0 0", "0 1 0", "0 0 1"],
                            [f"3 {face} 255 0 0" for face in ("0 2 1", "0 1 3", "0 3 2", "1 2 3")])
        for fmt in ("glb", "gltf", "obj", "stl", "ply", "off", "3mf"):
            with self.subTest(format=fmt):
                mesh = self.invoke("3d.format.convert@1", {"format": fmt}, path)["result"]["outputs"]["mesh"]
                self.assertEqual((mesh["props"]["faces"], mesh["props"]["watertight"]), (4, True))
                if fmt in ("glb", "ply"):
                    colors = trimesh.load(mesh["path"], force="mesh").visual.vertex_colors
                    self.assertEqual({tuple(int(v) for v in c) for c in colors}, {(255, 0, 0, 255)})
        for cap in ("3d.mesh.repair@1", "3d.mesh.transform@1"):
            self.assertIn("result", self.invoke(cap, mesh_path=path))

    def test_face_colours_blend_at_shared_corners_and_survive_cutting_quads(self):
        # Two squares side by side, red then blue: the corners between them belong to both.
        corners = [f"{x} {y} 0" for x in (0, 1, 2) for y in (0, 1)]
        path = self.painted(corners, ["4 0 2 3 1 200 0 0", "4 2 4 5 3 0 0 100"])
        mesh = self.invoke("3d.format.convert@1", {"format": "ply"}, path)["result"]["outputs"]["mesh"]
        result = trimesh.load(mesh["path"], force="mesh", process=False)
        seen = {}
        for corner, color in zip(result.vertices, result.visual.vertex_colors):
            seen.setdefault(int(corner[0]), set()).add(tuple(int(v) for v in color))
        self.assertEqual((seen[0], seen[2]), ({(200, 0, 0, 255)}, {(0, 0, 100, 255)}))
        self.assertEqual(seen[1], {(133, 0, 33, 255), (67, 0, 67, 255)})  # one corner touches more red triangles

    def test_painted_faces_of_mixed_shapes_still_open(self):
        path = self.painted(["0 0 0", "1 0 0", "1 1 0", "0 1 0", "2 0 0"], ["4 0 1 2 3 200 0 0", "3 1 4 2 0 0 100"])
        self.assertEqual(self.invoke("3d.analyze.inspect@1", mesh_path=path)["result"]["outputs"]["report"]["props"]["faces"], 3)
        self.assertIn("result", self.invoke("3d.format.convert@1", {"format": "glb"}, path))

    def test_mixed_faces_keep_their_source_colours_after_triangulation(self):
        # Separate shapes make lost colour and a triangle assigned to the wrong face observable.
        corners = ["0 0 0", "1 0 0", "1 1 0", "0 1 0",
                   "2 0 0", "3 0 0", "3 1 0",
                   "4 0 0", "5 0 0", "5.5 0.5 0", "5 1 0", "4 1 0"]
        polygons = ["4 0 1 2 3 200 0 0", "3 4 5 6 0 0 100", "5 7 8 9 10 11 0 150 0"]
        expected = [(200, 0, 0, 255), (0, 0, 100, 255), (0, 150, 0, 255)]
        for fmt in ("ply", "glb"):
            for faces in (polygons, list(reversed(polygons))):
                with self.subTest(fmt=fmt, order=faces):
                    path = self.painted(corners, faces)
                    mesh = self.invoke("3d.format.convert@1", {"format": fmt}, path)["result"]["outputs"]["mesh"]
                    result = trimesh.load(mesh["path"], force="mesh", process=False)
                    self.assertEqual(len(result.faces), 6)
                    self.assertEqual(result.visual.kind, "vertex")
                    for vertex, color in zip(result.vertices, result.visual.vertex_colors):
                        self.assertEqual(tuple(color), expected[int(vertex[0] // 2)])

    def test_binary_quad_with_colour_and_singular_index_name(self):
        path = os.path.join(self.tmp, "binary.ply")
        with open(path, "wb") as out:
            out.write(b"ply\nformat binary_little_endian 1.0\nelement vertex 4\nproperty float x\n"
                      b"property float y\nproperty float z\nelement face 1\nproperty list uchar int vertex_index\n"
                      b"property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n")
            out.write(struct.pack("<12f", 0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0))
            out.write(struct.pack("<B4i3B", 4, 0, 1, 2, 3, 190, 21, 110))
        mesh = self.invoke("3d.format.convert@1", {"format": "ply"}, path)["result"]["outputs"]["mesh"]
        result = trimesh.load(mesh["path"], force="mesh", process=False)
        self.assertEqual(len(result.faces), 2)
        self.assertEqual({tuple(c) for c in result.visual.vertex_colors}, {(190, 21, 110, 255)})

    def test_repair_fills_a_missing_triangle(self):
        broken = os.path.join(self.tmp, "broken.obj")
        with open(CUBE, encoding="utf-8") as src, open(broken, "w", encoding="utf-8") as dest:
            dest.writelines(src.readlines()[:-1])
        result = self.invoke("3d.mesh.repair@1", mesh_path=broken)
        self.assertTrue(result["result"]["outputs"]["mesh"]["props"]["watertight"])

    def test_repair_turns_an_inside_out_body_outward(self):
        with open(CUBE, encoding="utf-8") as f:
            lines = f.read().splitlines()
        verts = [line.split()[1:] for line in lines if line.startswith("v ")]
        faces = [[int(i.split("/")[0]) for i in line.split()[1:]] for line in lines if line.startswith("f ")]
        path = os.path.join(self.tmp, "two.obj")
        with open(path, "w", encoding="utf-8") as f:
            for dx in (0, 3):
                f.writelines(f"v {float(x) + dx} {y} {z}\n" for x, y, z in verts)
            f.writelines("f " + " ".join(map(str, face)) + "\n" for face in faces)
            # Second cube: same faces wound backwards.
            f.writelines("f " + " ".join(str(i + len(verts)) for i in reversed(face)) + "\n" for face in faces)
        mesh = self.invoke("3d.mesh.repair@1", mesh_path=path)["result"]["outputs"]["mesh"]
        measured = self.invoke("3d.analyze.measure@1", mesh_path=mesh["path"])["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(measured["props"]["volume"], 2.0, places=3)

    def test_gltf_and_3mf_reopen_without_sidecar_files(self):
        for fmt in ("gltf", "3mf"):
            with self.subTest(fmt=fmt):
                converted = self.invoke("3d.format.convert@1", {"format": fmt})
                self.assertNotIn("error", converted)
                mesh = converted["result"]["outputs"]["mesh"]
                path = os.path.join(tempfile.mkdtemp(dir=self.tmp), f"cube.{fmt}")
                shutil.copyfile(mesh["path"], path)
                reopened = self.invoke("3d.analyze.inspect@1", mesh_path=path)
                self.assertNotIn("error", reopened)
                props = reopened["result"]["outputs"]["report"]["props"]
                self.assertEqual(props["faces"], 12)
                self.assertTrue(props["is_watertight"])

    def test_inspect_measure_repair_transform(self):
        ins = self.invoke("3d.analyze.inspect@1")["result"]["outputs"]["report"]
        self.assertEqual(ins["props"]["vertices"], 8)
        self.assertEqual(ins["props"]["faces"], 12)
        self.assertTrue(ins["props"]["is_watertight"])
        with open(ins["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(report["vertices"] - report["edges"] + report["faces"], report["euler_number"])

        meas = self.invoke("3d.analyze.measure@1")["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(meas["props"]["volume"], 1.0, places=3)
        self.assertAlmostEqual(meas["props"]["surface_area"], 6.0, places=3)

        rep = self.invoke("3d.mesh.repair@1", {"format": "glb"})["result"]["outputs"]["mesh"]
        self.assertEqual(rep["format"], "glb")

        tx = self.invoke("3d.mesh.transform@1", {
            "center": True, "scale": 2.0, "rotate_x": 0, "rotate_y": 90, "rotate_z": 0, "floor": True, "format": "stl"
        })["result"]["outputs"]["mesh"]
        self.assertEqual(tx["format"], "stl")
        meas2 = self.invoke("3d.analyze.measure@1", mesh_path=tx["path"])["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(meas2["props"]["volume"], 8.0, places=2)

    def test_rejects_a_file_with_no_faces(self):
        path = os.path.join(self.tmp, "points.obj")
        with open(path, "w", encoding="utf-8") as f:
            f.write("v 0 0 0\nv 1 0 0\nv 0 1 0\n")
        for cap in ("3d.format.convert@1", "3d.analyze.inspect@1"):
            self.assertIn("no faces", self.invoke(cap, mesh_path=path)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
