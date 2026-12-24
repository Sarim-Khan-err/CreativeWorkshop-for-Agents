"""trimesh provider: speaks provider-protocol@1 for 3D mesh inspection, measurement, repair, and transform."""
import json
import math
import os
import sys

import numpy as np
import trimesh

PROVIDER = "trimesh"


def _triangle_colors(mesh):
    """Use the PLY reader's triangulation order, including interleaved triangles and polygons."""
    painted = mesh.visual.face_colors
    if len(painted) == len(mesh.faces):
        return painted

    # The PLY reader retains the original polygons, but the colours still index those
    # polygons after triangulation. Feed the same triangulator the face ID at every corner.
    data = mesh.metadata.get("_ply_raw", {}).get("face", {}).get("data", {})
    fields = data.dtype.names if isinstance(data, np.ndarray) else data
    for key in ("vertex_indices", "vertex_index"):
        if fields and key in fields:
            polygons = data[key]
            if "f1" in (polygons.dtype.names or ()):
                polygons = polygons["f1"]  # binary PLY list records store (count, indices)
            if len(polygons) != len(painted):
                break
            if polygons.ndim == 2 and polygons.shape[1] == 4 and len(mesh.faces) == 2 * len(painted):
                return np.tile(painted, (2, 1))
            labels = [[i] * len(polygon) for i, polygon in enumerate(polygons)]
            triangles = trimesh.geometry.triangulate_quads(labels)
            if len(triangles) == len(mesh.faces):
                return painted[triangles[:, 0]]
            break
    raise ValueError("cannot match face colours to triangles. Triangulate the painted mesh before exporting")


def _color_corners(mesh):
    """Average incident triangle colours at each vertex without requiring SciPy."""
    faces, painted = mesh.faces, _triangle_colors(mesh)
    corners = faces.ravel()
    colors = np.zeros((len(mesh.vertices), 4))
    np.add.at(colors, corners, np.repeat(painted, 3, axis=0))
    colors /= np.maximum(np.bincount(corners, minlength=len(colors)), 1)[:, None]
    mesh.visual = trimesh.visual.ColorVisuals(mesh, vertex_colors=np.rint(colors).astype(np.uint8))


def _paint_as_texture(mesh):
    """Move the colours of a mesh into a picture, so it can join textured parts without either losing its look."""
    skin = mesh.visual.to_texture()
    mesh.visual = trimesh.visual.TextureVisuals(uv=skin.uv, material=trimesh.visual.material.PBRMaterial(
        baseColorTexture=skin.material.image, metallicFactor=0.0))


def _load_mesh(path):
    scene = trimesh.load_scene(path)
    parts = [part for part in scene.geometry.values() if isinstance(part, trimesh.Trimesh) and len(part.faces)]
    for part in parts:
        if part.visual.kind == "face":
            _color_corners(part)
    if any(part.visual.kind == "texture" for part in parts):
        for part in parts:
            if part.visual.kind != "texture":
                _paint_as_texture(part)
    loaded = scene.to_mesh()
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        if not geoms:
            raise ValueError("3D scene contains no mesh geometry")
        loaded = trimesh.util.concatenate(geoms)
    if len(loaded.faces) == 0:
        raise ValueError("no faces found: the file is empty or holds only points")
    return loaded


def _welded(mesh):
    """A copy joined by position alone. Files repeat a vertex wherever the texture or shading has a seam,
    and those seams are not gaps in the shape."""
    shape = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces, process=False)
    shape.merge_vertices()
    return shape


def _export_mesh(mesh, out_dir, fmt):
    out = os.path.join(out_dir, f"mesh.{fmt}")
    options = {"embed_buffers": True} if fmt == "gltf" else {}
    if fmt == "ply" and mesh.visual.kind == "texture":      # PLY holds no picture: give each corner its colour
        mesh.visual = mesh.visual.to_color()
    mesh.export(out, file_type=fmt, **options)
    return {"mesh": {"path": out, "format": fmt,
                     "props": {"vertices": int(len(mesh.vertices)), "faces": int(len(mesh.faces)),
                               "watertight": bool(_welded(mesh).is_watertight), "format": fmt,
                               "bytes": os.path.getsize(out)}}}


def analyze_inspect(inp, s, out_dir):
    mesh = _load_mesh(inp)
    shape = _welded(mesh)
    bounds = [[round(float(x), 6) for x in row] for row in mesh.bounds.tolist()]
    extents = [round(float(x), 6) for x in mesh.extents.tolist()]
    report = {
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "edges": len(shape.edges_unique),
        "is_watertight": bool(shape.is_watertight),
        "is_winding_consistent": bool(shape.is_winding_consistent),
        "euler_number": int(shape.euler_number),
        "bounds_min": bounds[0],
        "bounds_max": bounds[1],
        "extents": extents,
    }
    out = os.path.join(out_dir, "inspect.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"report": {"path": out, "format": "json",
                       "props": {"vertices": report["vertices"], "faces": report["faces"],
                                 "is_watertight": report["is_watertight"]}}}


def analyze_measure(inp, s, out_dir):
    mesh = _welded(_load_mesh(inp))
    if mesh.is_watertight and mesh.is_winding_consistent and mesh.volume < 0:
        mesh.invert()       # a closed shape written inside out still has a size
    extents = [round(float(x), 6) for x in mesh.extents.tolist()]
    com = [round(float(x), 6) for x in mesh.center_mass.tolist()] if mesh.is_volume else [
        round(float(x), 6) for x in mesh.centroid.tolist()
    ]
    data = {
        "surface_area": round(float(mesh.area), 6),
        "volume": round(float(mesh.volume), 6) if mesh.is_volume else None,
        "extents": {"x": extents[0], "y": extents[1], "z": extents[2]},
        "center_of_mass": com,
        "is_volume": bool(mesh.is_volume),
    }
    out = os.path.join(out_dir, "measurements.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"measurements": {"path": out, "format": "json",
                             "props": {"surface_area": data["surface_area"], "volume": data["volume"]}}}


def mesh_repair(inp, s, out_dir):
    fmt = s.get("format", "glb")
    mesh = _load_mesh(inp)
    mesh.merge_vertices()
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.update_faces(mesh.unique_faces())
    # Repair the joined shape, then copy the result back, so texture seams are neither lost nor filled as holes.
    shape = _welded(mesh)
    whole = (np.diff(np.sort(shape.faces, axis=1), axis=1) > 0).all(axis=1)
    mesh.update_faces(whole)
    shape.update_faces(whole)
    before = shape.faces.copy()
    seamed = np.zeros(len(shape.vertices), dtype=np.int64)
    seamed[before] = mesh.faces
    trimesh.repair.fill_holes(shape)
    # Each body needs its own outward check, or an inside-out part stays that way.
    trimesh.repair.fix_normals(shape, multibody=True)
    kept, added = shape.faces[:len(before)], shape.faces[len(before):]
    order = (kept[:, :, None] == before[:, None, :]).argmax(axis=2)      # a flipped face lists its corners in reverse
    mesh.faces = np.vstack((np.take_along_axis(np.asarray(mesh.faces), order, axis=1), seamed[added]))
    return _export_mesh(mesh, out_dir, fmt)


def mesh_transform(inp, s, out_dir):
    fmt = s.get("format", "glb")
    mesh = _load_mesh(inp)
    if s.get("center", True):
        mesh.apply_translation(-mesh.bounding_box.centroid)
    scale = float(s.get("scale", 1.0))
    if scale != 1.0:
        mesh.apply_scale(scale)
    for axis_name, vec in (("rotate_x", [1, 0, 0]), ("rotate_y", [0, 1, 0]), ("rotate_z", [0, 0, 1])):
        deg = float(s.get(axis_name, 0))
        if deg != 0:
            mat = trimesh.transformations.rotation_matrix(math.radians(deg), vec)
            mesh.apply_transform(mat)
    if s.get("floor", False):
        min_y = float(mesh.bounds[0][1])
        mesh.apply_translation([0.0, -min_y, 0.0])
    return _export_mesh(mesh, out_dir, fmt)


def format_convert(inp, s, out_dir):
    fmt = str(s.get("format", "glb")).lower()
    mesh = _load_mesh(inp)
    return _export_mesh(mesh, out_dir, fmt)


HANDLERS = {
    "3d.analyze.inspect": analyze_inspect,
    "3d.analyze.measure": analyze_measure,
    "3d.format.convert": format_convert,
    "3d.mesh.repair": mesh_repair,
    "3d.mesh.transform": mesh_transform,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["mesh"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": trimesh.__version__,
            "bindings": [f"{k}@1" for k in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = METHODS.get(req.get("method"))
        try:
            if method is None:
                resp = _error(rid, "protocol.unknown-method", f"unknown method {req.get('method')!r}", "use describe or invoke")
            else:
                resp = {"jsonrpc": "2.0", "id": rid, "result": method(req.get("params") or {})}
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"trimesh does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid 3D mesh")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
