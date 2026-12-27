"""Blender provider: speaks provider-protocol@1 and renders 3D models with the Cycles path tracer."""
import io
import json
import logging.handlers
import math
import os
import sys
import tempfile
import zipfile

# Blender writes its progress to standard output, where only replies belong.
REPLIES = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
os.dup2(2, 1)

from PIL import Image, ImageColor  # noqa: E402

PROVIDER, VERSION = "blender", "5.3.1"
SAMPLES = {"still": 32, "frame": 8}      # rays for each pixel; with denoising, more is hardly visible
MOST_PIXELS = 4096 * 4096
# Degrees around the model from its front, and above the ground.
VIEWS = {"three-quarter": (35, 20), "front": (0, 0), "right": (90, 0), "back": (180, 0), "left": (270, 0), "top": (0, 90), "bottom": (0, -90)}
DAMAGED = "some corners of this model have no place"
Z_UP = (".stl", ".ply")         # printers and scanners call the height z, everything else y


class Stop(Exception):
    """The model cannot be drawn; say why and what to do."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


def render_still(path, settings, out_dir):
    background, size = _background(settings["background"]), _size(settings)
    scene, corners, ground, _ = _stage(path, settings, size, SAMPLES["still"])
    turn, height = VIEWS[settings["view"]]
    _aim(scene, corners, turn, height)
    if settings["view"] == "bottom":
        ground.hide_render = True       # it would cover the model
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        if not _visible(scene, ground, work):
            raise Stop("model.nothing-visible", "nothing of this model can be seen from this side",
                       "choose another view; if every view is empty, its surfaces are fully see-through")
        picture = _shoot(scene, work, background)
        staged = os.path.join(work, "image.png")
        picture.save(staged)
        out = os.path.join(out_dir, "image.png")
        os.replace(staged, out)
    return {"image": {"path": out, "format": "png", "props": {"width": size[0], "height": size[1], "format": "png"}}}


def render_frames(path, settings, out_dir):
    background, size, count = _background(settings["background"]), _size(settings), settings["frames"]
    scene, corners, ground, turntable = _stage(path, settings, size, SAMPLES["frame"])
    turn, height = VIEWS["three-quarter"]
    # Stand back far enough for the widest moment, so the size does not change on the way round.
    rings = [(math.hypot(x, y), z) for x, y, z in corners]
    around = [(r * math.cos(a), r * math.sin(a), z) for r, z in rings for a in (math.radians(d) for d in range(0, 360, 15))]
    _aim(scene, around, 0, height)
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        for quarter in range(4):
            turntable.rotation_euler.z = math.radians(-turn) + math.pi / 2 * quarter
            if _visible(scene, ground, work):
                break
        else:
            raise Stop("model.nothing-visible", "nothing of this model can be seen from any side", "make its surfaces less see-through and export it again")
        staged = os.path.join(work, "frames.zip")
        with zipfile.ZipFile(staged, "w") as archive:       # PNG is compressed already
            for number in range(count):
                turntable.rotation_euler.z = math.radians(-turn) + 2 * math.pi * number / count
                data = io.BytesIO()
                _shoot(scene, work, background).save(data, "PNG", compress_level=3)
                archive.writestr(zipfile.ZipInfo(f"frame_{number + 1:05d}.png"), data.getvalue())
        out = os.path.join(out_dir, "frames.zip")
        os.replace(staged, out)
    return {"frames": {"path": out, "format": "zip", "props": {"frames": count, "width": size[0], "height": size[1]}}}


def _background(value):
    if value.strip().lower() == "transparent":
        return None
    try:
        return ImageColor.getcolor(value.strip(), "RGBA")
    except ValueError:
        raise Stop("settings.unknown-color", f"{value!r} is not a colour", "use a hex colour such as #ffffff, or transparent") from None


def _size(settings):
    size = settings["width"], settings["height"]
    if size[0] * size[1] > MOST_PIXELS:
        raise Stop("model.too-large", f"{size[0]} by {size[1]} pixels is too much to draw", "choose a smaller width or height")
    return size


def _stage(path, settings, size, samples):
    """An empty studio with the model on a turntable, one unit in size, and the outermost points of it."""
    _load_blender()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    lying = settings["up"] == "z" and path.lower().endswith((".glb", ".gltf"))          # opened as if y were up
    _open(path, settings["up"])
    for thing in bpy.data.objects:
        if thing.type in ("LIGHT", "LIGHT_PROBE"):
            thing.hide_render = True        # not removed, because parts of the model can be fastened to it
    _dress()
    _check_pictures()
    turned = _hold(list(scene.objects), "turned")
    if lying:
        turned.matrix_world = mathutils.Matrix.Rotation(math.radians(-90), 4, "X")
    corners = _corners()
    low, high = corners.min(0), corners.max(0)
    scale = 1 / (high - low).max()
    middle = (low + high) / 2
    fit = mathutils.Matrix.Scale(scale, 4) @ mathutils.Matrix.Translation((-middle[0], -middle[1], -low[2]))
    turned.matrix_world = fit @ turned.matrix_world
    turntable = _hold([turned], "turntable")
    corners = (corners - (middle[0], middle[1], low[2])) * scale
    _mend()
    ground = _light(scene, settings["shadow"])
    render, cycles = scene.render, scene.cycles
    render.engine = "CYCLES"
    render.resolution_x, render.resolution_y = size
    render.film_transparent = True
    render.image_settings.file_format, render.image_settings.color_mode = "PNG", "RGBA"
    cycles.device, cycles.samples, cycles.use_denoising, cycles.seed = "CPU", samples, True, 0
    cycles.film_transparent_glass = True
    cycles.max_bounces, cycles.transparent_max_bounces, render.use_persistent_data = 8, 64, True
    scene.view_settings.view_transform = "Khronos PBR Neutral"      # keeps the colours the maker chose
    return scene, corners, ground, turntable


def _hold(things, name):
    """Fasten everything that stands by itself to a new empty object. A model that moves by itself undoes a place given to its own parts."""
    holder = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(holder)
    for thing in things:
        if thing.parent is None:
            thing.parent = holder
    return holder


def _load_blender():
    global bpy, mathutils, np
    try:
        import bpy
        import mathutils
        import numpy as np
    except ImportError as exc:
        raise Stop("provider.cannot-start", f"the renderer could not start: {exc}",
                   "on a bare Linux server, install the system library it names") from None


def _open(path, up):
    kind = os.path.splitext(path)[1].lower()
    if up == "auto":
        up = "z" if kind in Z_UP else "y"
    axes = {"up_axis": "Y", "forward_axis": "NEGATIVE_Z"} if up == "y" else {"up_axis": "Z", "forward_axis": "Y"}
    try:
        if kind in (".glb", ".gltf"):
            _open_gltf(path)
        elif kind == ".obj":
            _check_text(path)
            bpy.ops.wm.obj_import(filepath=path, **axes)
        elif kind == ".stl":
            _check_triangles(path)
            bpy.ops.wm.stl_import(filepath=path, **axes)
        elif kind == ".ply":
            bpy.ops.wm.ply_import(filepath=path, **axes)
        else:
            raise Stop("model.unknown-kind", f"{kind or 'this kind of'} files cannot be drawn directly",
                       "convert it to glb with 3d.format.convert first")
    except RuntimeError as exc:
        if "draco" in str(exc).lower():
            raise Stop("model.compressed", "this model is packed with Draco compression, which cannot be opened here",
                       "export it again without mesh compression") from None
        said = [line.removeprefix("Error: ") for line in str(exc).strip().splitlines() if not line.startswith("Location:")]
        reason = said[-1] if said else "the importer failed"
        raise Stop("model.unreadable", f"the model could not be read: {reason}", "export it again, best as glb") from None


def _open_gltf(path):
    """Blender leaves out a packed part that is damaged, and only its log says so."""
    log, said = logging.getLogger("glTFImporter_errors"), logging.handlers.BufferingHandler(10 ** 6)
    log.addHandler(said)
    try:
        bpy.ops.import_scene.gltf(filepath=path, disable_bone_shape=True)
    finally:
        log.removeHandler(said)
    if any("Skipping primitive" in line.getMessage() for line in said.buffer):
        raise Stop("model.unreadable", "a part of this model is damaged", "download or export it again")


def _check_triangles(path):
    """Blender opens an STL that was cut short as if the rest had never been there."""
    with open(path, "rb") as f:
        head = f.read(84)
        count = int.from_bytes(head[80:], "little")
        size = f.seek(0, os.SEEK_END)
        if head.lstrip().startswith(b"solid") and size != 84 + 50 * count:
            f.seek(max(size - 4096, 0))
            whole = f.read().rstrip().rsplit(b"\n", 1)[-1].lstrip().startswith(b"endsolid")
        else:
            whole = len(head) == 84 and size >= 84 + 50 * count
            f.seek(84)
            points = np.frombuffer(f.read(50 * count) if whole else b"", np.dtype([("p", "<f4", 12), ("_", "<u2")]))["p"][:, 3:]
            if not np.isfinite(points).all():
                raise Stop("model.unreadable", DAMAGED, "export it again")
    if not whole:
        raise Stop("model.unreadable", "this STL file is damaged or was cut short", "download or export it again")
    if head.lstrip().startswith(b"solid"):
        _check_text(path)


def _check_text(path):
    """Blender leaves out what it cannot read in an OBJ or a text STL, or puts it in the middle, and draws the rest."""
    corners, highest, colours, before = 0, 0, set(), b""
    with open(path, "rb") as f:
        for line in f:
            line = before + line.split(b"#")[0].strip()
            before = line[:-1] + b" " if line.endswith(b"\\") else b""
            key, *values = line.split() if not before and line else [b""]
            try:
                if key in (b"v", b"vertex"):
                    corners += 1
                    whole = len(values) >= 3 and all(map(math.isfinite, map(float, values[:3])))
                elif key == b"f":
                    used = [int(value.split(b"/")[0]) for value in values]
                    highest = max(highest, *used)
                    whole = len(used) >= 3 and 0 not in used and min(used) >= -corners
                elif key == b"mtllib":
                    colours.add(line.split(None, 1)[1].strip(b'"').decode("utf-8", "replace"))
                    whole = True
                else:
                    whole = True
            except (ValueError, TypeError, IndexError):
                whole = False
            if not whole:
                raise Stop("model.unreadable", f"this line of the model is damaged: {line[:60].decode('utf-8', 'replace')}", "download or export it again")
    if highest > corners:
        raise Stop("model.unreadable", "some surfaces of this model use corners that are not in the file", "download or export it again")
    missing = [name for name in colours if not os.path.isfile(os.path.join(os.path.dirname(path), name))]
    if missing:         # Blender would draw the model grey
        raise Stop("model.missing-files", f"the model needs {', '.join(sorted(missing))} for its colours", "export it as glb, which holds its colours too")


def _check_pictures():
    missing = [image.name for image in bpy.data.images if image.source == "FILE" and image.users and not (image.has_data or image.size[0])]
    if missing:
        raise Stop("model.missing-files", f"these pictures of the model are missing or damaged: {', '.join(sorted(missing))}",
                   "export it as glb with its pictures inside")


def _dress():
    """Give a model without materials the colours stored on its corners, which nothing shows otherwise, or a clay grey."""
    for thing in bpy.context.scene.objects:
        if thing.type != "MESH" or any(thing.data.materials):
            continue
        material = bpy.data.materials.new("clay")
        skin = material.node_tree.nodes["Principled BSDF"].inputs
        skin["Base Color"].default_value, skin["Roughness"].default_value = (0.35, 0.35, 0.35, 1), 0.6
        if thing.data.color_attributes:
            colour = material.node_tree.nodes.new("ShaderNodeVertexColor")
            colour.layer_name = thing.data.color_attributes[0].name
            material.node_tree.links.new(colour.outputs["Color"], skin["Base Color"])
            material.node_tree.links.new(colour.outputs["Alpha"], skin["Alpha"])
        thing.data.materials.clear()
        thing.data.materials.append(material)


def _surfaces():
    """Each mesh of the model, and its points where it stands, with poses and copies applied."""
    for item in bpy.context.evaluated_depsgraph_get().object_instances:
        thing = item.object
        if thing.type == "MESH" and item.show_self and len(thing.data.polygons):
            points = _read(thing.data.vertices, "co", np.float32, 3)
            place = np.array(item.matrix_world, np.float64)
            yield thing, points @ place[:3, :3].T + place[:3, 3]


def _read(rows, name, kind, width=1):
    values = np.empty(len(rows) * width, kind)
    rows.foreach_get(name, values)
    return values.reshape(-1, width) if width > 1 else values


def _mend():
    """Correct what Cycles, unlike other viewers, gets wrong.

    Surfaces that are there twice shade each other black, so a ray passes a surface it meets at once.
    Surfaces made to be seen from the front only would hide what is behind them. If they face inwards, as the
    walls of a room or the black shell around a cartoon figure do, they would also keep out the light.
    """
    keys, skins, inward = [], [], set()
    for thing, points in _surfaces():
        mixed = np.zeros(len(points), np.uint64)
        for axis in range(3):
            mixed = (mixed ^ np.rint(points[:, axis] * 1e6).astype(np.int64).astype(np.uint64)) * np.uint64(0x9E3779B97F4A7C15)
            mixed ^= mixed >> np.uint64(31)
        sides = _read(thing.data.polygons, "loop_start", np.int32)
        keys.append(np.add.reduceat(mixed[_read(thing.data.loops, "vertex_index", np.int32)], sides))      # the same for the same corners in any order
        names = np.array([slot.material.name if slot.material else "" for slot in thing.material_slots] or [""])
        index = np.minimum(_read(thing.data.polygons, "material_index", np.int32), len(names) - 1)
        skins.append(names[index])
        area, facing, middle = (_read(thing.data.polygons, name, np.float32, width) for name, width in (("area", 1), ("normal", 3), ("center", 3)))
        volume = np.bincount(index, area * (facing * (middle - middle.mean(0))).sum(1) / 3, len(names))
        inward.update(names[volume < -0.01 * np.bincount(index, area, len(names)) ** 1.5].tolist())
    _, which, times = np.unique(np.concatenate(keys), return_inverse=True, return_counts=True)
    two_sided = set(np.concatenate(skins)[times[which] > 1].tolist())         # front and back are both there
    for material in bpy.data.materials:
        exit = material.node_tree and material.node_tree.get_output_node("CYCLES")
        if not exit or not exit.inputs["Surface"].is_linked:
            continue
        nodes, link = material.node_tree.nodes, material.node_tree.links.new
        surface, mix = exit.inputs["Surface"].links[0].from_socket, nodes.new("ShaderNodeMixShader")

        def sum_up(operation, first, second):
            node = nodes.new("ShaderNodeMath")
            node.operation = operation
            for value, place in ((first, node.inputs[0]), (second, node.inputs[1])):
                if isinstance(value, (int, float)):
                    place.default_value = value
                else:
                    link(value, place)
            return node.outputs[0]

        ray = nodes.new("ShaderNodeLightPath").outputs
        through = sum_up("LESS_THAN", ray["Ray Length"], 1e-5)
        if material.use_backface_culling and material.name not in two_sided:
            through = sum_up("MAXIMUM", through, nodes.new("ShaderNodeNewGeometry").outputs["Backfacing"])
            if material.name in inward:
                through = sum_up("MAXIMUM", through, sum_up("SUBTRACT", 1, ray["Is Camera Ray"]))
        link(through, mix.inputs[0])
        link(surface, mix.inputs[1])
        link(nodes.new("ShaderNodeBsdfTransparent").outputs[0], mix.inputs[2])
        link(mix.outputs[0], exit.inputs["Surface"])


def _corners():
    """The outermost points of the model are among these."""
    found = [points for _, points in _surfaces()]
    corners = np.concatenate(found) if found else np.zeros((0, 3))
    if not len(corners):
        raise Stop("model.nothing-to-draw", "there are no surfaces in this model, only points, lines or nothing at all", "export it again as a mesh")
    if not np.isfinite(corners).all() or not np.ptp(corners, 0).max() > 0:
        raise Stop("model.unreadable", "the shape of this model is damaged", "export it again")
    return corners


def _light(scene, shadow):
    """A photo studio: a bright room, a large key light from the left, a softer one on the right and one behind."""
    scene.world = bpy.data.worlds.new("studio")
    room = scene.world.node_tree.nodes["Background"].inputs
    room["Color"].default_value, room["Strength"].default_value = (1, 1, 1, 1), 0.45
    for name, place, size, power in (("key", (-2.2, -2.0, 2.6), 1.6, 75), ("fill", (2.6, -1.4, 1.2), 2.0, 22), ("rim", (0.8, 2.6, 2.2), 1.6, 45)):
        lamp = bpy.data.lights.new(name, "AREA")
        lamp.energy, lamp.size = power, size
        lamp = bpy.data.objects.new(name, lamp)
        lamp.location = place
        lamp.rotation_euler = (mathutils.Vector((0, 0, 0.4)) - lamp.location).to_track_quat("-Z", "Y").to_euler()
        scene.collection.objects.link(lamp)
    ground = bpy.data.meshes.new("ground")
    low = -0.001        # or it would hide a flat model that lies on it
    ground.from_pydata([(-20, -20, low), (20, -20, low), (20, 20, low), (-20, 20, low)], [], [(0, 1, 2, 3)])
    ground = bpy.data.objects.new("ground", ground)
    ground.is_shadow_catcher, ground.hide_render = True, not shadow
    scene.collection.objects.link(ground)
    return ground


def _aim(scene, corners, turn, height):
    """Point the camera from this side, just far enough away to show all of the model."""
    lens = bpy.data.cameras.new("camera")
    lens.lens = 70
    camera = bpy.data.objects.new("camera", lens)
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.rotation_euler = (math.radians(90 - height), 0, math.radians(turn))
    bpy.context.view_layer.update()
    place, _ = camera.camera_fit_coords(bpy.context.evaluated_depsgraph_get(), np.asarray(corners, np.float32).ravel().tolist())
    away = camera.matrix_world.to_3x3() @ mathutils.Vector((0, 0, 1))
    camera.location = place + away * 0.08 * (place - mathutils.Vector((0, 0, 0.5))).length       # a margin around it
    seen = (np.asarray(corners) - camera.location) @ np.array(camera.rotation_euler.to_matrix())
    for axis, name in enumerate(("shift_x", "shift_y")):        # and as much of it on one side as on the other
        edges = seen[:, axis] / -seen[:, 2]
        setattr(lens, name, float((edges.min() + edges.max()) / 2 * lens.lens / lens.sensor_width))


def _shoot(scene, work, background):
    path = os.path.join(work, "shot.png")
    scene.render.filepath = path.replace("{", "{{").replace("}", "}}")      # Blender fills in names between single ones
    bpy.ops.render.render(write_still=True)
    with Image.open(path) as shot:
        picture = shot.convert("RGBA")
    if background:
        picture = Image.alpha_composite(Image.new("RGBA", picture.size, background), picture)
    return picture


def _visible(scene, ground, work):
    """Whether the model itself, without its shadow, shows up in the picture. One ray for each pixel tells."""
    cycles = scene.cycles
    before = ground.hide_render, cycles.samples, cycles.use_denoising
    ground.hide_render, cycles.samples, cycles.use_denoising = True, 1, False
    try:
        return _shoot(scene, work, None).getchannel("A").getbbox() is not None
    finally:
        ground.hide_render, cycles.samples, cycles.use_denoising = before


HANDLERS = {"3d.render.frames": render_frames, "3d.render.still": render_still}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"Blender does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["mesh"]["path"], params["settings"], params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": VERSION, "bindings": [f"{name}@1" for name in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix, rpc_code=-32000):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": rpc_code, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def _reply(line):
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return _error(None, "protocol.parse-error", "invalid JSON", "send one JSON object per line", -32700)
    request_id = request.get("id") if isinstance(request, dict) else None
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return _error(request_id, "protocol.invalid-request", "missing or invalid method",
                      "send a JSON object with a method name", -32600)
    method = METHODS.get(request["method"])
    if method is None:
        return _error(request_id, "protocol.unknown-method", f"unknown method {request['method']!r}",
                      "use describe or invoke", -32601)
    try:
        return {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
    except Stop as exc:
        return _error(request_id, exc.code, str(exc), exc.fix)
    except Exception as exc:
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a 3D model")


def main():
    for line in sys.stdin:
        if line.strip():
            REPLIES.write(json.dumps(_reply(line)) + "\n")
            REPLIES.flush()


if __name__ == "__main__":
    main()
