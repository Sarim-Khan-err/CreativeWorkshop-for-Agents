"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/blender/bin/python -I providers/blender/tests/test_adapter.py
"""
import base64
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
CUBE = os.path.join(HERE, "..", "..", "..", "conformance", "fixtures", "mesh", "cube.obj")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402

SIZE = 96
SETTINGS = {"view": "front", "width": SIZE, "height": SIZE, "background": "transparent", "shadow": False, "up": "auto"}
CORNERS = np.array([(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
# The triangle (0, 0, 0), (1, 0, 0), (0, 1, 0), packed by Blender on Windows, where it comes with Draco.
PACKED = base64.b64decode("RFJBQ08CAgEBAAAAAwEAAQAAAQf/AREB/wAAAQAJAwAAAgEBAQADA1UVrSoDBHCBMRAAAAAA/z8AAAAAAAAAAAAAAAAAgAAAgD8O")
SIDES = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))      # left right bottom top back front


def box(low, high):
    return np.array(low) + CORNERS * (np.array(high) - low)


def png(colour, size=(4, 4)):
    data = io.BytesIO()
    Image.new("RGB", size, colour).save(data, "PNG")
    return data.getvalue()


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="{shot} #1 ")       # Blender gives braces and # a meaning of their own
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def save(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def obj(self, *boxes, name="model.obj", head=""):
        text = head + "".join(f"v {x} {y} {z}\n" for points in boxes for x, y, z in points)
        for number in range(len(boxes)):
            text += "".join("f " + " ".join(str(i + 1 + 8 * number) for i in side) + "\n" for side in SIDES)
        return self.save(name, text)

    def gltf(self, triangles, name="model.gltf", node=None, material=None, uvs=None, colours=None, **more):
        """A model of loose triangles, with its data inside."""
        points = np.asarray(triangles, "<f4").reshape(-1, 3)
        parts, attributes, accessors, views = [points.tobytes()], {"POSITION": 0}, [], []
        accessors.append({"bufferView": 0, "componentType": 5126, "count": len(points), "type": "VEC3",
                          "min": np.nan_to_num(points.min(0)).tolist(), "max": np.nan_to_num(points.max(0)).tolist()})
        for key, values, kind in (("TEXCOORD_0", uvs, "VEC2"), ("COLOR_0", colours, "VEC4")):
            if values is not None:
                attributes[key] = len(accessors)
                accessors.append({"bufferView": len(parts), "componentType": 5126, "count": len(points), "type": kind})
                parts.append(np.asarray(values, "<f4").tobytes())
        for part in parts:
            views.append({"buffer": 0, "byteOffset": sum(v["byteLength"] for v in views), "byteLength": len(part)})
        model = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, **(node or {})}],
                 "meshes": [{"primitives": [{"attributes": attributes, **({"material": 0} if material else {})}]}],
                 "accessors": accessors, "bufferViews": views, "buffers": [{"byteLength": sum(map(len, parts)), "uri":
                     "data:application/octet-stream;base64," + base64.b64encode(b"".join(parts)).decode()}], **more}
        if material:
            model["materials"] = [{"doubleSided": True, **material}]
        return self.save(name, json.dumps(model))

    def draw(self, path, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        result = adapter.render_still(path, {**SETTINGS, **settings}, out)["image"]
        self.assertEqual(os.listdir(out), ["image.png"])        # nothing half-made is left behind
        with Image.open(result["path"]) as image:
            self.assertEqual(image.size, (result["props"]["width"], result["props"]["height"]))
            return np.array(image.convert("RGBA")).astype(int)

    def refuse(self, path, code, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaises(adapter.Stop) as caught:
            adapter.render_still(path, {**SETTINGS, **settings}, out)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(os.listdir(out), [])
        self.assertNotIn("next to", caught.exception.fix)       # the engine hands over the model alone, so that would not help
        return str(caught.exception)

    def frame(self, picture):
        """The rows and columns the model covers: top, bottom, left, right."""
        rows, columns = np.nonzero(picture[..., 3] > 127)
        return rows.min(), rows.max(), columns.min(), columns.max()

    def test_the_model_fills_the_picture_without_touching_its_edge(self):
        for place, size in ((0, (0.0001, 0.0002, 0.0001)), (500, (3, 1, 2)), (0, (90000, 400000, 20000))):
            path = self.obj(box((place, place, place), np.add(place, size)))
            for view in adapter.VIEWS:
                with self.subTest(size=size, view=view):
                    top, bottom, left, right = self.frame(self.draw(path, view=view))
                    self.assertGreaterEqual(min(top, left, SIZE - 1 - bottom, SIZE - 1 - right), 1)
                    np.testing.assert_allclose((top + bottom, left + right), SIZE - 1, atol=3)
                    self.assertGreater(max(bottom - top, right - left), 0.75 * SIZE)

    def test_a_wide_picture_shows_a_tall_model_whole(self):
        picture = self.draw(self.obj(box((0, 0, 0), (1, 5, 1))), width=200, height=50)
        top, bottom, left, right = self.frame(picture)
        self.assertGreater(top, 0)
        self.assertLess(bottom, 49)
        self.assertAlmostEqual((left + right) / 2, 99.5, delta=3)

    def test_each_view_shows_its_own_side(self):
        # A small nose on one side of a body tells where the camera stands.
        body = box((-1, -1, -1), (1, 1, 1))
        nose = {"front": ((-0.2, -0.2, 1), (0.2, 0.2, 2)), "right": ((1, -0.2, -0.2), (2, 0.2, 0.2))}
        path = self.obj(body, box(*nose["right"]))
        top, bottom, left, right = self.frame(self.draw(path, view="front"))
        front = self.draw(path, view="front")
        middle = (bottom + top) // 2
        self.assertGreater(front[middle, right - 2, 3], 127)          # it points to the right from the front
        self.assertLess(front[top + 3, right - 2, 3], 127)
        back = self.draw(path, view="back")
        top, bottom, left, right = self.frame(back)
        self.assertGreater(back[(bottom + top) // 2, left + 2, 3], 127)
        self.assertLess(back[top + 3, left + 2, 3], 127)
        for view in ("left", "right"):                          # and straight at or away from the camera from the sides
            top, bottom, left, right = self.frame(self.draw(path, view=view))
            self.assertAlmostEqual(right - left, bottom - top, delta=2)

    def test_up_follows_the_kind_of_file(self):
        tall_y, tall_z = box((0, 0, 0), (1, 3, 1)), box((0, 0, 0), (1, 1, 3))

        def stl(points):
            faces = [points[list(t)] for a, b, c, d in SIDES for t in ((a, b, c), (a, c, d))]
            return b"\0" * 80 + struct.pack("<I", 12) + b"".join(struct.pack("<12fH", 0, 0, 0, *face.ravel(), 0) for face in faces)

        def ply(points):
            return ("ply\nformat ascii 1.0\nelement vertex 8\nproperty float x\nproperty float y\nproperty float z\n"
                    "element face 6\nproperty list uchar int vertex_indices\nend_header\n"
                    + "".join("%f %f %f\n" % tuple(p) for p in points) + "".join("4 %d %d %d %d\n" % side for side in SIDES))

        def triangles(points):
            return [points[list(t)] for a, b, c, d in SIDES for t in ((a, b, c), (a, c, d))]
        for name, path, up in (("obj", self.obj(tall_y), "auto"), ("stl", self.save("a.stl", stl(tall_z)), "auto"),
                               ("ply", self.save("a.ply", ply(tall_z)), "auto"), ("gltf", self.gltf(triangles(tall_y)), "auto"),
                               ("obj z", self.obj(tall_z, name="z.obj"), "z"), ("stl y", self.save("y.stl", stl(tall_y)), "y"),
                               ("ply y", self.save("y.ply", ply(tall_y)), "y"), ("gltf z", self.gltf(triangles(tall_z), "z.gltf"), "z")):
            with self.subTest(name=name):
                top, bottom, left, right = self.frame(self.draw(path, up=up))
                self.assertGreater(bottom - top, 2 * (right - left))

    def centre(self, picture):
        return picture[SIZE // 2 - 4:SIZE // 2 + 4, SIZE // 2 - 4:SIZE // 2 + 4].mean((0, 1))

    def wall(self, **more):
        return self.gltf([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 0), (1, 1, 0), (0, 1, 0)], **more)

    def test_colours_come_from_materials_pictures_and_painted_corners(self):
        flat = {"metallicFactor": 0, "roughnessFactor": 1}
        inside = "data:image/png;base64," + base64.b64encode(png((0, 0, 255))).decode()
        picture = {"images": [{"uri": inside}], "textures": [{"source": 0}]}
        uvs = [(0, 1), (1, 1), (1, 0), (0, 1), (1, 0), (0, 0)]
        ply = ("ply\nformat ascii 1.0\nelement vertex 3\nproperty float x\nproperty float y\nproperty float z\nproperty uchar red\n"
               "property uchar green\nproperty uchar blue\nelement face 1\nproperty list uchar int vertex_indices\nend_header\n"
               "0 0 0 255 0 0\n1 0 0 255 0 0\n0.5 0 1 255 0 0\n3 0 1 2\n")
        self.save("skin.mtl", "newmtl skin\nKd 0 0.8 0\n")
        for name, path, channel in (
                ("material", self.wall(material={"pbrMetallicRoughness": {**flat, "baseColorFactor": [1, 0, 0, 1]}}), 0),
                ("picture", self.wall(name="p.gltf", uvs=uvs, material={"pbrMetallicRoughness": {**flat, "baseColorTexture": {"index": 0}}}, **picture), 2),
                ("corners", self.wall(name="c.gltf", colours=[(0, 1, 0, 1)] * 6), 1),
                ("ply corners", self.save("c.ply", ply), 0),
                ("mtl", self.obj(box((0, 0, 0), (1, 1, 1)), head="mtllib skin.mtl\nusemtl skin\n"), 1)):
            with self.subTest(name=name):
                colour = self.centre(self.draw(path))
                others = [colour[i] for i in range(3) if i != channel]
                self.assertGreater(colour[channel], max(others) + 60, colour)

    def test_missing_colours_and_pictures_are_named(self):
        cube = box((0, 0, 0), (1, 1, 1))
        self.assertIn("paint.mtl", self.refuse(self.obj(cube, head="mtllib paint.mtl\n"), "model.missing-files"))
        self.save("found.mtl", "newmtl a\nKd 1 1 1\nmap_Kd wood.png\n")
        self.assertIn("wood.png", self.refuse(self.obj(cube, head="mtllib found.mtl\nusemtl a\n"), "model.missing-files"))
        skin = {"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}
        uvs = np.zeros((6, 2))
        for data in ("gone.png", "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nbroken").decode()):
            path = self.wall(material=skin, uvs=uvs, images=[{"uri": data, "name": "gone"}], textures=[{"source": 0}])
            self.assertIn("gone", self.refuse(path, "model.missing-files"))

    def test_light_and_cameras_in_the_file_change_nothing(self):
        lamp = {"extensions": {"KHR_lights_punctual": {"lights": [{"type": "point", "intensity": 90000, "color": [1, 0, 0]}]}},
                "extensionsUsed": ["KHR_lights_punctual"], "scenes": [{"nodes": [0, 1, 2]}],
                "cameras": [{"type": "perspective", "perspective": {"yfov": 0.1, "znear": 0.1}}]}
        nodes = [{"mesh": 0}, {"translation": [0, 0, 9], "extensions": {"KHR_lights_punctual": {"light": 0}}}, {"camera": 0, "translation": [90, 0, 0]}]
        np.testing.assert_array_equal(self.draw(self.wall()), self.draw(self.wall(name="lit.gltf", nodes=nodes, **lamp)))

    def test_a_model_that_moves_by_itself_is_still_framed(self):
        # The movement belongs to the model; Blender would let it undo the size and place given here.
        times, sizes, places = (np.array(v, "<f4").tobytes() for v in ([0, 1], [(3, 3, 3), (1, 1, 1)], [(50, 0, 0), (0, 9, 0)]))
        still, path = self.draw(self.wall(name="still.gltf", node={"scale": [3, 3, 3]})), self.wall(name="moving.gltf")
        with open(path, encoding="utf-8") as f:
            model = json.load(f)
        model["buffers"].append({"byteLength": 56, "uri": "data:;base64," + base64.b64encode(times + sizes + places).decode()})
        for start, length, kind, more in ((0, 8, "SCALAR", {"min": [0], "max": [1]}), (8, 24, "VEC3", {}), (32, 24, "VEC3", {})):
            model["accessors"].append({"bufferView": len(model["bufferViews"]), "componentType": 5126, "count": 2, "type": kind, **more})
            model["bufferViews"].append({"buffer": 1, "byteOffset": start, "byteLength": length})
        times = len(model["accessors"]) - 3
        model["animations"] = [{"samplers": [{"input": times, "output": times + 1}, {"input": times, "output": times + 2}],
                                "channels": [{"sampler": i, "target": {"node": 0, "path": path}} for i, path in enumerate(("scale", "translation"))]}]
        path = self.save("moving.gltf", json.dumps(model))
        for settings in ({}, {"up": "z", "view": "top"}):
            np.testing.assert_allclose(self.frame(self.draw(path, **settings)), self.frame(still), atol=1)

    def test_parts_fastened_to_a_lamp_or_a_camera_stay_in_place(self):
        lamp = {"extensions": {"KHR_lights_punctual": {"lights": [{"type": "point", "intensity": 90000}]}}, "extensionsUsed": ["KHR_lights_punctual"],
                "cameras": [{"type": "perspective", "perspective": {"yfov": 0.1, "znear": 0.1}}], "scenes": [{"nodes": [0, 1]}]}
        for name, holder in (("nothing", {}), ("light", {"extensions": {"KHR_lights_punctual": {"light": 0}}}), ("camera", {"camera": 0})):
            nodes = [{"mesh": 0}, {"translation": [3, 0, 0], "children": [2], **holder}, {"mesh": 0, "translation": [1, 0, 0]}]
            with self.subTest(name=name):
                top, bottom, left, right = self.frame(self.draw(self.wall(name="lamp.gltf", nodes=nodes, **lamp)))
                self.assertGreater(right - left, 4 * (bottom - top))         # one square at 0 and one at 4

    def red(self, **more):
        return {"pbrMetallicRoughness": {"metallicFactor": 0, "roughnessFactor": 1, "baseColorFactor": [1, 0, 0, 1]}, **more}

    def assert_red(self, picture):
        colour = self.centre(picture)
        self.assertGreater(colour[0], max(colour[1:3]) + 60, colour)
        self.assertGreater(colour[3], 250)

    def test_surfaces_that_are_there_twice_keep_their_colour(self):
        # Cycles draws them black, because each one lies in the shadow of the other.
        wall = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 0), (1, 1, 0), (0, 1, 0)]
        other_cut = [(1, 0, 0), (1, 1, 0), (0, 1, 0), (1, 0, 0), (0, 1, 0), (0, 0, 0)]
        for sided in (True, False):
            for name, triangles in (("same", wall * 2), ("facing back", wall + wall[::-1]), ("cut the other way", wall + other_cut)):
                for view in ("front", "back"):
                    with self.subTest(name=name, sided=sided, view=view):
                        if view == "front" or sided or name == "facing back":
                            self.assert_red(self.draw(self.gltf(triangles, material=self.red(doubleSided=sided)), view=view))
        nodes = [{"mesh": 0}, {"mesh": 0}]
        self.assert_red(self.draw(self.wall(name="two.gltf", material=self.red(), nodes=nodes, scenes=[{"nodes": [0, 1]}])))

    def test_a_flat_model_on_the_ground_keeps_its_colour(self):
        floor = [(0, 0, 0), (1, 0, -1), (1, 0, 0), (0, 0, 0), (0, 0, -1), (1, 0, -1)]
        for view in ("top", "three-quarter"):
            self.assert_red(self.draw(self.gltf(floor, material=self.red()), view=view, shadow=True))

    def test_surfaces_that_only_show_from_the_front_do_not_hide_the_rest(self):
        # Cartoon outlines are a larger black copy, turned inside out.
        cube = [box((0, 0, 0), (1, 1, 1))[list(t)] for a, b, c, d in SIDES for t in ((a, b, c), (a, c, d))]
        shell = [box((-0.05,) * 3, (1.05,) * 3)[list(t)] for a, b, c, d in SIDES for t in ((c, b, a), (d, c, a))]
        path = self.gltf(cube, material=self.red())
        with open(path, encoding="utf-8") as f:
            model = json.load(f)
        points = np.asarray(shell, "<f4").reshape(-1, 3)
        model["buffers"].append({"byteLength": points.nbytes, "uri": "data:;base64," + base64.b64encode(points.tobytes()).decode()})
        model["bufferViews"].append({"buffer": 1, "byteLength": points.nbytes})
        model["accessors"].append({"bufferView": len(model["bufferViews"]) - 1, "componentType": 5126, "count": len(points), "type": "VEC3",
                                   "min": points.min(0).tolist(), "max": points.max(0).tolist()})
        model["materials"].append({"pbrMetallicRoughness": {"baseColorFactor": [0, 0, 0, 1]}})
        model["meshes"][0]["primitives"].append({"attributes": {"POSITION": len(model["accessors"]) - 1}, "material": 1})
        for view in ("front", "back", "top"):
            self.assert_red(self.draw(self.save("toon.gltf", json.dumps(model)), view=view))

    def test_a_picture_with_nothing_in_it_is_refused(self):
        self.refuse(self.wall(name="one-sided.gltf", material=self.red(doubleSided=False)), "model.nothing-visible", view="back", shadow=True)
        clear = {"pbrMetallicRoughness": {"baseColorFactor": [1, 0, 0, 0]}, "alphaMode": "BLEND"}
        path = self.wall(name="clear.gltf", material=clear)
        self.refuse(path, "model.nothing-visible")
        out = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaises(adapter.Stop):
            adapter.render_frames(path, {**SETTINGS, "frames": 4}, out)
        self.assertEqual(os.listdir(out), [])

    def test_many_clear_layers_do_not_turn_black(self):
        layers = [(x, y, z / 50) for z in range(20) for x, y in ((0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1))]
        faint = {"pbrMetallicRoughness": {"metallicFactor": 0, "roughnessFactor": 1, "baseColorFactor": [1, 1, 1, 0.05]}, "alphaMode": "BLEND"}
        self.assertGreater(self.centre(self.draw(self.gltf(layers, material=faint), background="#ffffff"))[:3].min(), 200)

    def test_background_and_shadow(self):
        path = self.obj(box((0, 0, 0), (1, 1, 1)), head="o ground\n")
        bare = self.draw(path, view="three-quarter")
        self.assertEqual(bare[2, 2, 3], 0)
        shaded = self.draw(path, view="three-quarter", shadow=True)
        soft = (shaded[..., 3] > 10) & (bare[..., 3] == 0)
        self.assertGreater(soft.sum(), 100)
        self.assertLess(shaded[soft][:, :3].max(), 60)         # a shadow is dark and see-through, not a grey floor
        blue = self.draw(path, background="#0000ff")
        self.assertEqual(blue[2, 2].tolist(), [0, 0, 255, 255])
        self.assertGreater(self.draw(path, view="bottom", shadow=True)[SIZE // 2, SIZE // 2, 3], 250)
        self.assertFalse(adapter.bpy.data.objects["ground"].hide_render)
        self.refuse(path, "settings.unknown-color", background="sky")

    def test_the_same_model_gives_the_same_picture(self):
        first = self.draw(CUBE, view="three-quarter", shadow=True)
        self.draw(self.wall())
        np.testing.assert_array_equal(first, self.draw(CUBE, view="three-quarter", shadow=True))

    def test_a_turn_comes_back_to_where_it_began(self):
        out = os.path.join(self.tmp, "turn")
        os.mkdir(out)
        path = self.obj(box((-1, -1, -1), (1, 1, 1)), box((1, -0.2, -0.2), (4, 0.2, 0.2)), head="o turntable\n")
        result = adapter.render_frames(path, {**SETTINGS, "frames": 8, "width": 96, "height": 64}, out)["frames"]
        self.assertEqual(result["props"], {"frames": 8, "width": 96, "height": 64})
        self.assertAlmostEqual(adapter.bpy.data.objects["turntable"].rotation_euler.z, 0)
        self.assertEqual(os.listdir(out), ["frames.zip"])
        with zipfile.ZipFile(result["path"]) as archive:
            self.assertEqual(archive.namelist(), [f"frame_{n:05d}.png" for n in range(1, 9)])
            frames = [np.array(Image.open(io.BytesIO(archive.read(name)))).astype(int) for name in archive.namelist()]
        for frame in frames:
            top, bottom, left, right = self.frame(frame)
            self.assertGreaterEqual(min(top, left, 63 - bottom, 95 - right), 1)
        steps = [np.abs(a - b).mean() for a, b in zip(frames, frames[1:] + frames[:1])]
        self.assertGreater(min(steps), 1)                       # never the same picture twice, also not at the seam
        self.assertGreater(np.ptp([self.frame(f)[3] for f in frames]), 10)

    def test_models_that_cannot_be_drawn_are_refused(self):
        self.refuse(self.save("points.obj", "v 0 0 0\nv 1 1 1\nv 2 0 1\n"), "model.nothing-to-draw")
        self.refuse(self.save("dot.obj", "v 1 1 1\nv 1 1 1\nv 1 1 1\nf 1 2 3\n"), "model.unreadable")
        self.refuse(self.save("nan.obj", "v 0 0 0\nv 1 0 0\nv nan 1 0\nf 1 2 3\n"), "model.unreadable")
        for spoiled in (0, float("nan")):
            head, corner = b"any" + b"\0" * 77 + struct.pack("<I", 2), struct.pack("<12fH", *[0] * 9, spoiled, 1, 0, 0)
            triangle = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
            whole = self.save("two.stl", head + triangle + corner)
            if spoiled:
                self.refuse(whole, "model.unreadable")
            else:
                self.draw(whole, view="top")
                self.refuse(self.save("cut.stl", head + triangle + corner[:20]), "model.unreadable")
        text = "solid a\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\n"
        self.draw(self.save("text.stl", text + "endsolid a\n"), view="top")
        self.refuse(self.save("cut.stl", text), "model.unreadable")
        self.refuse(self.save("nan.stl", text.replace("1 0 0", "nan 0 0") + "endsolid a\n"), "model.unreadable")
        self.refuse(self.save("broken.glb", b"glTF" + b"\0" * 50), "model.unreadable")
        self.refuse(self.save("empty.stl", b""), "model.unreadable")
        self.refuse(self.save("shape.off", "OFF\n"), "model.unknown-kind")
        self.refuse(CUBE, "model.too-large", width=4096, height=4097)
        whole = self.wall()
        with open(whole, encoding="utf-8") as f:
            model = json.load(f)
        model["buffers"][0]["uri"] = "far.bin"
        self.assertIn("far.bin", self.refuse(self.save("far.gltf", json.dumps(model)), "model.unreadable"))

    def test_damaged_text_models_are_refused(self):
        # Blender leaves out what it cannot read in these, without a word.
        cube = self.obj(box((0, 0, 0), (1, 1, 1)))
        with open(cube, encoding="utf-8") as f:
            whole = f.read()
        for name, text in (("odd words", whole + "o v nan\ng inf\n# v x\nvn nan nan nan\n"), ("a comment", whole.replace("\n", " # nan\n")),
                           ("backwards", whole + "f -8 -7 -5\n"), ("two lines", whole + "f 1 2 \\\n3\n"), ("no last line end", whole.rstrip()),
                           ("quotes", 'mtllib "skin.mtl"\n' + whole)):
            self.save("skin.mtl", "newmtl skin\nKd 0 0.8 0\n")
            with self.subTest(name=name):
                self.draw(self.save("good.obj", text), width=16, height=16)
        for name, text in (("not a number", whole.replace("v 1", "v x", 1)), ("decimal commas", whole.replace("v 1.0 1.0 1.0", "v 1,0 1,0 1,0")),
                           ("cut inside a face", whole.rstrip()[:-4]), ("a corner that is not there", whole + "f 1 2 9\n"),
                           ("one too far back", whole + "f -9 -8 -7\n"), ("corner zero", whole + "f 0 1 2\n"), ("nan", whole.replace("v 1", "v nan", 1))):
            with self.subTest(name=name):
                self.refuse(self.save("bad.obj", text), "model.unreadable")
        for line in ("mtllib\tgone.mtl\n", "  mtllib gone.mtl\n"):
            self.assertIn("gone.mtl", self.refuse(self.save("bad.obj", line + whole), "model.missing-files"))
        facet = "facet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\n"
        whole = f"solid a\n{facet}endsolid a\nsolid b\n{facet}endsolid b\n"
        self.draw(self.save("two.stl", whole), view="top")
        for name, text in (("the second part is cut short", whole[:-40]), ("not a number", whole.replace("1 0 0", "x 0 0", 1))):
            with self.subTest(name=name):
                self.refuse(self.save("bad.stl", text), "model.unreadable")

    def row(self, name, *parts):
        """Triangles side by side, each packed with Draco."""
        primitives = [{"attributes": {"POSITION": 2 * n}, "indices": 2 * n + 1, "extensions": {
            "KHR_draco_mesh_compression": {"bufferView": n, "attributes": {"POSITION": 0}}}} for n in range(len(parts))]
        return self.gltf([(0, 0, 0), (1, 0, 0), (0, 1, 0)], name, scenes=[{"nodes": list(range(len(parts)))}],
                         nodes=[{"mesh": n, "translation": [2 * n, 0, 0]} for n in range(len(parts))], meshes=[{"primitives": [p]} for p in primitives],
                         accessors=[{"componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]},
                                    {"componentType": 5123, "count": 3, "type": "SCALAR"}] * len(parts),
                         bufferViews=[{"buffer": n, "byteLength": len(part)} for n, part in enumerate(parts)],
                         buffers=[{"byteLength": len(part), "uri": "data:application/octet-stream;base64," + base64.b64encode(part).decode()} for part in parts],
                         extensionsRequired=["KHR_draco_mesh_compression"], extensionsUsed=["KHR_draco_mesh_compression"])

    def test_a_packed_model_is_drawn_whole_or_refused(self):
        whole = self.row("whole.gltf", PACKED, PACKED)
        adapter._load_blender()
        from io_scene_gltf2.io.com.library import dll_exists
        if dll_exists("bf_intern_draco_bridge", "Draco"):       # not every Blender comes with it
            covered = (self.draw(whole)[..., 3] > 127).any(0)
            starts = np.flatnonzero(covered[1:] & ~covered[:-1])
            self.assertEqual(len(starts), 2)                    # both triangles, with a gap between them
            damaged = "model.unreadable"
        else:
            self.refuse(whole, "model.compressed")
            damaged = "model.compressed"
        for name, part in (("rubbish", b"\0" * len(PACKED)), ("cut short", PACKED[:40]), ("spoiled", PACKED[:30] + b"\xff" * 9 + PACKED[39:])):
            with self.subTest(name=name):
                self.refuse(self.row("damaged.gltf", PACKED, part), damaged)

    def test_a_failure_keeps_the_picture_from_before(self):
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        path = adapter.render_still(CUBE, SETTINGS, out)["image"]["path"]
        with open(path, "rb") as f:
            before = f.read()
        with mock.patch.object(adapter, "_shoot", side_effect=RuntimeError("no memory")), self.assertRaises(RuntimeError):
            adapter.render_still(CUBE, SETTINGS, out)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(out), ["image.png"])

    def test_only_replies_reach_the_engine_and_a_bad_request_does_not_stop_the_next(self):
        good = {"id": 5, "method": "invoke", "params": {"capability": "3d.render.still@1", "inputs": {"mesh": {"path": CUBE}},
                                                        "settings": SETTINGS, "output_dir": self.tmp}}
        lines = ["{broken", "[]", '{"id": 2}', '{"id": 3, "method": "dance"}', '{"id": 4, "method": "invoke", "params": 5}',
                 json.dumps(good), '{"id": 6, "method": "describe"}']
        done = subprocess.run([sys.executable, "-I", ADAPTER], input="\n".join(lines), capture_output=True, text=True, check=True)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [None, None, 2, 3, 4, 5, 6])
        self.assertEqual([r["error"]["code"] for r in replies[:5]], [-32700, -32600, -32600, -32601, -32000])
        self.assertIn("image", replies[5]["result"]["outputs"])
        with open(os.path.join(HERE, "..", "machine.yaml"), encoding="utf-8") as f:
            manifest = f.read()
        self.assertEqual(replies[6]["result"]["bindings"], re.findall(r"^  - (\S+@\d+)$", manifest, re.MULTILINE))
        self.assertIn(f'version: "{replies[6]["result"]["upstream_version"]}"', manifest)


if __name__ == "__main__":
    unittest.main()
