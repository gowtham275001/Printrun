"""Assemble the 3D printer model shown by the Stinger web UI.

Run with Blender, not with Python:

  blender --background --factory-startup --disable-autoexec \\
      --python webui/model/build_model.py -- SOURCE_DIR MMU.stl X_AXIS.stl OUTPUT.glb \
      [--preview PREVIEW.png] [--full FOLDER]

SOURCE_DIR holds the Blender files, MMU.stl is the assembled Pico MMU exported
from Fusion, X_AXIS.stl the custom X axis motor end. They are only read.

The web UI needs a light model, so detail is reduced. --full keeps all of it
and also saves the scene, assembled STLs, and an STL of each printed part.

"overall printer.blend" is a stock MK3 and gives the layout. The parts that
differ on the real printer replace the stock ones: Extruder, frame (with the
RAMPS box and PSU), Z Axis, y rod, y Axis, MOSFET, FILAMENT hUB, Pico Frame
and gear. Their offsets below come from fitting each one's surface to the
stock part it replaces.

World frame, in mm: X right, Y to the back, Z up. The nozzle at X0 Y0 Z0 is
the origin, so the web UI moves the parts just by offsetting these nodes:

  gantry    +Z     (contains "carriage", which moves +X)
  bed       -Y     (the bed slides under the nozzle)
  arm_0..3         rotate about their own X to press the filament
  cam, servo       rotate about their own X, lane 1 pressed at 0
  feeder, drive    rotate about their own X
  spool_0..3       rotate about their own X as filament is pulled
"""
import argparse
import math
import os
import struct
import sys

import bpy
import bmesh
from mathutils import Matrix, Vector

parser = argparse.ArgumentParser()
for word in ("source", "mmu", "x_axis", "output", "--preview", "--full"):
    parser.add_argument(word)
parser.add_argument("--detailed", action="store_true")
args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
SRC, MMU_STL, OUT, FULL = args.source, args.mmu, args.output, args.full
DETAILED = FULL or args.detailed        # Every triangle, but --detailed still joins meshes

BED = 250.0              # Bed size
SHEET = Vector((0.7, 0.7, -0.7))         # Top centre of the bed, in the assembly
TABLE = -69.7            # Table below the bed surface. The LCD just clears it.
CENTRE = BED / 2
MMU_AT = Vector((-175, 40, TABLE + 51.4))

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

MATERIALS = {             # Base colour, metallic, roughness
    "printed": ((0.035, 0.038, 0.045), 0.0, 0.62),
    "accent": ((0.98, 0.19, 0.012), 0.0, 0.48),
    "frame": ((0.022, 0.024, 0.028), 0.0, 0.5),
    "steel": ((0.72, 0.74, 0.77), 1.0, 0.24),
    "alu": ((0.42, 0.44, 0.47), 0.9, 0.42),
    "motor": ((0.055, 0.058, 0.065), 0.4, 0.45),
    "bed": ((0.40, 0.33, 0.21), 0.55, 0.5),
    "collar": ((0.07, 0.20, 0.78), 0.0, 0.4),
    "screen": ((0.012, 0.022, 0.075), 0.0, 0.15),
    "rubber": ((0.012, 0.012, 0.014), 0.0, 0.8),
    "brass": ((0.86, 0.60, 0.22), 1.0, 0.3),
    "heater": ((0.55, 0.56, 0.58), 0.9, 0.35),
    "case": ((0.12, 0.13, 0.15), 0.1, 0.6),
}


def material(name):
    mat = bpy.data.materials.get(name)
    if not mat:
        colour, metallic, roughness = MATERIALS[name]
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes["Principled BSDF"]
        bsdf.inputs["Base Color"].default_value = (*colour, 1)
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
        mat.diffuse_color = (*[c ** (1 / 2.2) for c in colour], 1)
    return mat


def node(name, parent=None, at=(0, 0, 0)):
    ob = bpy.data.objects.new(name, None)
    scene.collection.objects.link(ob)
    ob.parent = parent
    ob.location = at
    return ob


static = node("static")
gantry = node("gantry")
carriage = node("carriage", gantry)
bed = node("bed")
mmu = node("mmu", at=MMU_AT)


def add(name, mesh, mat, parent, matrix=None, faces=None):
    """Bake the transform, reduce the mesh, and attach it to a node."""
    mesh = mesh.copy()
    if matrix is not None:
        mesh.transform(matrix)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.01)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.clear()
    mesh.materials.append(material(mat))
    ob = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(ob)
    ob.parent = parent
    bpy.context.view_layer.objects.active = ob
    ob.select_set(True)
    if faces and not DETAILED and len(mesh.polygons) > faces:
        mod = ob.modifiers.new("reduce", "DECIMATE")
        mod.ratio = faces / len(mesh.polygons)
        bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(32))
    ob.select_set(False)
    return ob


def load_stl(path):
    bpy.ops.wm.stl_import(filepath=path)
    ob = bpy.context.object
    mesh = ob.data
    bpy.data.objects.remove(ob)
    return mesh


def load_blend(filename, *names):
    with bpy.data.libraries.load(os.path.join(SRC, filename)) as (src, dst):
        missing = set(names) - set(src.objects)
        if missing:
            raise SystemExit(f"{filename} has no {missing}")
        dst.objects = list(names)
    # In the scene, so that modifiers and parents are evaluated
    for ob in dst.objects:
        scene.collection.objects.link(ob)
        ob.hide_viewport = False
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    meshes = []
    for ob in dst.objects:
        evaluated = ob.evaluated_get(graph)
        mesh = bpy.data.meshes.new_from_object(evaluated, depsgraph=graph)
        mesh.transform(evaluated.matrix_world)
        meshes.append(mesh)
    for ob in dst.objects:
        scene.collection.objects.unlink(ob)
    return meshes


def split(mesh, keep):
    """Keep the faces whose centre satisfies a condition."""
    mesh = mesh.copy()
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces
                               if not keep(f.calc_center_median())],
                     context="FACES")
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def box(name, lo, hi, mat, parent, bevel=1.0):
    lo, hi = Vector(lo), Vector(hi)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    bmesh.ops.scale(bm, verts=bm.verts, vec=hi - lo)
    bmesh.ops.translate(bm, verts=bm.verts, vec=(lo + hi) / 2)
    if bevel:
        bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel, segments=2,
                        affect="EDGES", profile=0.5)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    return add(name, mesh, mat, parent)


def rod(name, start, end, radius, mat, parent, segments=20, radius2=None):
    start, end = Vector(start), Vector(end)
    axis = end - start
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=segments, radius1=radius,
                          radius2=radius if radius2 is None else radius2,
                          depth=axis.length)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    matrix = (Matrix.Translation((start + end) / 2)
              @ axis.to_track_quat("Z", "Y").to_matrix().to_4x4())
    return add(name, mesh, mat, parent, matrix)


def ring(name, start, end, inner, outer, mat, parent, segments=64):
    """A tube along an axis, open in the middle."""
    start, end = Vector(start), Vector(end)
    bm = bmesh.new()
    loops = [[bm.verts.new((d * math.cos(a), d * math.sin(a), z))
              for a in (2 * math.pi * i / segments for i in range(segments))]
             for d, z in ((inner, 0), (outer, 0), (outer, (end - start).length),
                          (inner, (end - start).length))]
    for k in range(4):
        a, b = loops[k], loops[(k + 1) % 4]
        for i in range(segments):
            j = (i + 1) % segments
            bm.faces.new((a[i], a[j], b[j], b[i]))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    matrix = Matrix.Translation(start) @ (end - start).to_track_quat("Z", "Y").to_matrix().to_4x4()
    return add(name, mesh, mat, parent, matrix)


def motor(name, lo, hi, axis, parent):
    """A NEMA17: black laminations between two aluminium caps."""
    for part, a, b, mat in (("cap", 0, 0.2, "heater"), ("body", 0.2, 0.8, "motor"),
                            ("cap", 0.8, 1, "heater")):
        l, h = list(lo), list(hi)
        size = hi[axis] - lo[axis]
        l[axis], h[axis] = lo[axis] + size * a, lo[axis] + size * b
        box(f"{name}_{part}", l, h, mat, parent, 3 if part == "cap" else 0.5)


def gear(name, start, end, radius, teeth, mat, parent):
    start, end = Vector(start), Vector(end)
    bm = bmesh.new()
    outline = []
    for i in range(teeth * 4):
        a = 2 * math.pi * i / (teeth * 4)
        d = radius + (1.1 if i % 4 < 2 else -1.1)
        outline.append((d * math.cos(a), d * math.sin(a)))
    ends = [[bm.verts.new((x, y, z)) for x, y in outline] for z in (0, (end - start).length)]
    bm.faces.new(ends[0][::-1])
    bm.faces.new(ends[1])
    for i in range(len(outline)):
        j = (i + 1) % len(outline)
        bm.faces.new((ends[0][i], ends[0][j], ends[1][j], ends[1][i]))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    matrix = Matrix.Translation(start) @ (end - start).to_track_quat("Z", "Y").to_matrix().to_4x4()
    return add(name, mesh, mat, parent, matrix)


def axes(x, y, z, origin=(0, 0, 0), at=(0, 0, 0)):
    """Matrix taking part axes to these world directions, and origin to at."""
    rot = Matrix((x, y, z)).transposed().to_4x4()
    return Matrix.Translation(Vector(at)) @ rot @ Matrix.Translation(-Vector(origin))


X, Y, Z = Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))
UPRIGHT = dict(x=X, y=Z, z=-Y)      # Drawn lying on its back


def cap(count, size):
    """How many triangles a part may keep."""
    if size < 12:
        return min(count, 110)
    if size < 25:
        return min(count, 240)
    return count if count <= 1100 else int(min(1100 + 0.07 * (count - 1100), 3200))


def bounds(mesh):
    co = [v.co for v in mesh.vertices]
    return (Vector([min(c[i] for c in co) for i in range(3)]),
            Vector([max(c[i] for c in co) for i in range(3)]))


def pieces(mesh):
    """Split a mesh into its connected parts."""
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)
    bm.faces.ensure_lookup_table()
    seen, result = set(), []
    for first in bm.faces:
        if first.index in seen:
            continue
        seen.add(first.index)
        stack, faces = [first], []
        while stack:
            face = stack.pop()
            faces.append([v.co.copy() for v in face.verts])
            for edge in face.edges:
                # Parts that only touch share an edge, but with more faces
                for other in edge.link_faces if len(edge.link_faces) == 2 else ():
                    if other.index not in seen:
                        seen.add(other.index)
                        stack.append(other)
        part = bpy.data.meshes.new("part")
        part.from_pydata([v for f in faces for v in f], [],
                         [range(i, i + len(f)) for i, f in
                          zip(starts([len(f) for f in faces]), faces)])
        result.append(part)
    bm.free()
    return result


def starts(sizes):
    at = 0
    for size in sizes:
        yield at
        at += size


# ---------------------------------------------------------------- Printer
with bpy.data.libraries.load(os.path.join(SRC, "overall printer.blend")) as (src, dst):
    names = [n for n in src.objects if n.startswith("prusamk3")]
    dst.objects = list(names)
STOCK = {}
for name, ob in zip(names, dst.objects):
    if ob.type == "MESH" and ob.data.polygons:
        ob.data.transform(ob.matrix_basis)
        STOCK[int(name[9:] or 0)] = ob.data

HOTEND = 165
low = bounds(STOCK[HOTEND])[0].z
tip = [v.co for v in STOCK[HOTEND].vertices if v.co.z < low + 0.05]
NOZZLE = sum(tip, Vector()) / len(tip)
print("MODEL nozzle at", [round(v, 2) for v in NOZZLE])

corner = SHEET - Vector((CENTRE, CENTRE, 0))
TO = {static: Matrix.Translation(-Vector((corner.x, NOZZLE.y, SHEET.z))),
      bed: Matrix.Translation(-corner),
      gantry: Matrix.Translation(-Vector((corner.x, NOZZLE.y, NOZZLE.z))),
      carriage: Matrix.Translation(-NOZZLE)}


def put(name, mesh, mat, parent, at=Matrix(), faces=None):
    lo, hi = bounds(mesh)
    count = len(mesh.polygons)
    return add(name, mesh, mat, parent, TO[parent] @ at, faces or cap(count, max(hi - lo)))


PRINTS = {}


def printed(name, mesh):
    """Note a printed part. Equal parts are counted, not repeated."""
    lo, hi = bounds(mesh)
    key = (name, len(mesh.polygons), *(round(v) for v in sorted(hi - lo)))
    PRINTS.setdefault(key, [mesh, 0])[1] += 1


def place(x, y, z, at):
    return axes(x, y, z, at=at)


def motor_parts(name, mesh, parent, other="accent", at=Matrix()):
    """NEMA17s are black between two silver caps. Anything else is "other"."""
    for part in pieces(mesh):
        lo, hi = bounds(part)
        size = sorted(hi - lo)
        square = size[1] > 41 and size[2] < 43
        mat = ("motor" if size[0] > 20 else "heater") if square else \
            "steel" if size[2] < 40 else other
        if mat != other:                        # The printed mount is custom
            put(name, part, mat, parent, at)


REPLACED = {0, 36, 37, 38, 39, 101, 107, 125, 126, 127, 132, 133, 134, 139, 150, 151, 152, 153,
            154, 155, 189, 191, 214, HOTEND} | set(range(135, 139)) | set(range(140, 144))
ORANGE = {190, 192, 196, 197, 198}
BLACK = {47: "printed", 64: "printed", 105: "printed", 193: "printed", 213: "printed",
         67: "frame", 203: "frame", 187: "motor", 188: "motor", 202: "rubber",
         194: "screen", 195: "rubber", 1: "alu", 2: "alu", 3: "alu", 4: "alu",
         130: "brass", 131: "brass", 156: "printed", 52: "printed", 116: "printed"}
PRINTED = {47: "y_belt_idler", 64: "y_motor_holder", 105: "cable_clip", 190: "nozzle_fan_duct",
           192: "blower_holder", 193: "x_carriage_cable_holder", 198: "lcd_cover", 213: "heatbed_cable_cover"}
E_MOTOR = set(range(156, 165))
BLOWER_UP = Matrix.Translation((0, 0, 2.5))      # Drawn below the nozzle tip
E_MOTOR_UP = Matrix.Translation((0, 0, 4.1))     # The custom extruder is taller

for number, mesh in STOCK.items():
    lo, hi = bounds(mesh)
    size = max(hi - lo)
    electronics = lo.x > 135 and lo.y > 100 and lo.z > -30
    supply = hi.x < -110 and lo.y > 100 and lo.z > -35
    if number in REPLACED or electronics or supply or size < 2:
        continue
    if lo.z > 205:
        on_head = hi.x < -60 and lo.x > -147 and size < 100
        parent = carriage if on_head else gantry
    elif number in (67, 68, 69, 70, 102, 103, 104, 203, 213) or 204 <= number <= 212:
        parent = bed
    else:
        parent = static
    at = E_MOTOR_UP if number in E_MOTOR else BLOWER_UP if number in (188, 190, 192) else Matrix()
    name = PRINTED.get(number, f"stock_{number}")
    if number in PRINTED:
        printed(name, mesh)
    if number in (53, 106, 157):
        motor_parts(name, mesh, parent, at=at)
    elif number in (10, 30):                    # End plates, with their screws
        for part in pieces(mesh):
            a, b = bounds(part)
            put(name, part, "frame" if max(b - a) > 60 else "steel", parent)
    elif number in (144, 145):                  # Z motors with their screws
        for low_z, high_z, mat in ((-99, -33.5, "heater"), (-33.5, -17, "motor"),
                                   (-17, -4, "heater"), (-4, 999, "steel")):
            part = split(mesh, lambda c: low_z <= c.z < high_z)
            if part.polygons:
                put(name, part, mat, parent)
    else:
        put(name, mesh, "accent" if number in ORANGE else BLACK.get(number, "steel"), parent, at)

sheet = put("heatbed", STOCK[214], "bed", bed,
            Matrix.Translation(SHEET) @ Matrix.Diagonal((1, 252 / 241, 1, 1)) @ Matrix.Translation(-SHEET))

hotend = STOCK[HOTEND]
for name, a, b, mat in (("nozzle", -1, 5, "brass"), ("heater_block", 5, 17.5, "heater"),
                        ("heatsink", 17.5, 99, "alu")):
    put(name, split(hotend, lambda c: a <= c.z - low < b), mat, carriage)

# ------------------------------------------------ The printer's own parts
UPRIGHT = (X, Z, -Y)                 # Drawn lying on its back
at_frame = place(*UPRIGHT, (187.18, 100.72, -62.56))
frame, psu, ramps, doors = load_blend(
    "frame.blend", "mk3_frame", "PSU", "Prusa-Ramps-base.001", "Prusa_Ramps-doors_v2.001")
put("frame_plate", frame, "frame", static, at_frame)
at_psu = place(*UPRIGHT, (183.28, 151.67, -63.1))
put("psu_cover", split(psu, lambda c: c.y < 105), "printed", static, at_psu)
put("psu", split(psu, lambda c: c.y >= 105), "alu", static, at_psu)
put("ramps_box", ramps, "printed", static, at_frame)
put("ramps_door", doors, "printed", static, at_frame)

# On the inner side of the left rear profile
mosfet, = load_blend("MOSFET.blend", "Cube.001")
put("mosfet_box", mosfet, "printed", static, place(-Y, -X, -Z, (-6.1, 220.6, -21.4)))

# Each of these prints as a pair. Keep the half that fits each side.
bottoms, tops = load_blend("Z Axis.blend", "z-axis-bottom", "z-axis-top")
for name, mesh, left, right in (
        ("z_bottom", bottoms, (-192.08, 94.63, -10.76), (196.44, 94.63, -10.76)),
        ("z_top", tops, (-196.06, 51.22, 307.24), (197.94, 51.22, 307.24))):
    for side, at in ((-1, left), (1, right)):
        matrix = place(-Y, -X, -Z, at)
        half = split(mesh, lambda c: 132 < side * (matrix @ c).x < 194)
        put(name, half, "accent", static, matrix)

holder, = load_blend("y rod.blend", "y-rod-holder.001")
for x in (-82.81, 87.19):
    put("y_rod_holder", holder, "printed", static, place(X, -Z, Y, (x, -107.37, -30.9)))
    put("y_rod_holder", holder, "printed", static, place(-X, -Z, -Y, (x, 217.88, -30.9)))
belt_holder, = load_blend("y Axis.blend", "y_belt-holder_Jacks Filament")
put("y_belt_holder", belt_holder, "printed", bed, place(X, -Y, -Z, (3.79, 2.53, -14.97)))

idler, = load_blend("Extruder.blend", "X Axis2")
put("x_end_idler", idler, "accent", gantry, place(X, -Z, Y, (-169.06, 92.79, 369.32)))
bpy.ops.wm.stl_import(filepath=args.x_axis)
x_motor = bpy.context.object.data
bpy.data.objects.remove(bpy.context.object)
put("x_end_motor", x_motor, "accent", gantry, place(-Y, -X, -Z, (184.2, 65.31, 295.74)))

at_carriage = place(*UPRIGHT, (-221.9, 68.2, 164.4))
names = ("extruder_manifld1", "extruder-cover", "extruder-idler", "x-carriage", "x-carriage-back",
         "Cube.001")
EXTRUDER = dict(zip(names, load_blend("Extruder.blend", *names)))
for name, mesh in EXTRUDER.items():
    put("ext_" + name, mesh, "printed", carriage, at_carriage)
node("filament_in", carriage, TO[carriage] @ at_carriage @ Vector((110.2, 169.5, 17)))

# Parts the assembly lacks
rod("y_rod", TO[static] @ Vector((87.2, -110, -20.6)), TO[static] @ Vector((87.2, 219.5, -20.6)),
    4, "steel", static)
for z in (259, 273.5):
    box("x_belt", TO[gantry] @ Vector((-165, 77.3, z)), TO[gantry] @ Vector((216, 83.3, z + 1.4)),
        "rubber", gantry, 0)
box("y_belt", TO[static] @ Vector((-1, -98, -29.5)), TO[static] @ Vector((5, 199, -28.1)),
    "rubber", static, 0)

# ---------------------------------------------------------------- MMU
# The feeder shaft is the origin, half way between lanes 2 and 3
PITCH, LANE_1 = 16.18, -35.35
FEEDER = Vector((LANE_1 + 1.5 * PITCH, -4.35, 9.75))
CAM = Vector((FEEDER.x, 4.2, 30.2))
PIVOT = Vector((FEEDER.x, 11.65, 9.75))
DRIVE = Vector((FEEDER.x, -4.35, -20.55))
SERVO = Vector((FEEDER.x, 30.45, -12.55))
WIDER = 3.07                         # The custom top bar is this much longer

arms = [node(f"arm_{lane}", mmu, PIVOT + X * (PITCH * (lane - 1.5)) - FEEDER) for lane in range(4)]
cam, feeder = node("cam", mmu, CAM - FEEDER), node("feeder", mmu)
drive, servo = node("drive", mmu, DRIVE - FEEDER), node("servo", mmu, SERVO - FEEDER)


def fit(name, mesh, mat, parent=mmu, at=Matrix(), faces=None):
    home = FEEDER + (parent.location if parent is not mmu else Vector())
    lo, hi = bounds(mesh)
    add(name, mesh, mat, parent, Matrix.Translation(-home) @ at,
        faces or cap(len(mesh.polygons), max(hi - lo)))


def near(centre, axis, limit):
    return math.hypot(centre.y - axis.y, centre.z - axis.z) < limit


MMU_PRINTED = {                      # By triangle count, as the STL has no names
    15672: "camshaft", 4520: "filament_guide", 2092: "motor_plate", 3474: "deck", 4512: "press_arm",
    894: "end_spacer", 268: "spacer", 726: "servo_bracket", 71798: "drive_gear",
    48972: "servo_pulley", 48878: "servo_pulley", 1718: "servo_pulley_flange"}

for part in pieces(load_stl(MMU_STL)):
    lo, hi = bounds(part)
    size, centre, count = hi - lo, (lo + hi) / 2, len(part.polygons)
    if max(size) < (2.5 if DETAILED else 4.4) or size.y > 100 or (abs(size.x - 4) < 0.1 and abs(size.z - 4) < 0.1
                                           and size.y > 20):
        continue                     # Specks, and the filament and tubes: drawn live
    if size.z > 51 and size.y > 44 and 5 < size.x < 25 or size.x > 80 and size.z > 10:
        continue                     # Side plates and top bar: the custom ones follow
    lane = round((centre.x - LANE_1) / PITCH)
    mat, parent, shift, faces = "steel", mmu, Vector(), None
    if near(centre, CAM, 1.5) and size.x > 5:
        parent = cam
        mat = "accent" if max(size.y, size.z) > 12 else "steel"
    elif near(centre, FEEDER, 1.5) and not (size.x < 5 and size.y > 8):
        parent = feeder
        faces = 900 if count > 50000 else None
        mat = "accent" if size.y > 12 else "steel"
        if size.y > 30:
            continue                 # The custom gear follows
    elif near(centre, DRIVE, 1.5) and size.y > 20:
        parent, mat = drive, "accent"
    elif near(centre, SERVO, 1.5) and size.x < 7:
        parent, mat = servo, "accent" if size.y > 12 else "steel"
    elif 0 <= lane <= 3 and abs(centre.x - LANE_1 - lane * PITCH) < 4 and lo.y > -14 \
            and hi.y < 16.5 and centre.z > 14 and hi.z < 27:
        parent = arms[lane]
        mat = "accent" if size.y > 25 else "steel"
    elif max(size) > 60 and size.x > 60 and size.z > 40:
        mat = "motor"
    elif size.x > 28 and size.z > 35:
        mat = "motor"                # The servo
    elif size.z > 60:
        mat = "rubber"               # The belt
    elif count == 4046:
        mat = "collar"
    elif max(size) > 13.5 and min(size) > 4.3 and not (size.y < 6 and size.z < 6) \
            and not (size.x < 6 and size.y < 6):
        mat = "accent"
    if centre.x < -57:
        shift = Vector((-WIDER, 0, 0))
    name = MMU_PRINTED.get(count)
    if name:
        printed("mmu_" + name, part)
    elif FULL and count > 15000 and max(size) > 14:
        print("MODEL unnamed", count, [round(v, 1) for v in size])
    fit(f"mmu_{name or 'part'}", part, mat, parent, Matrix.Translation(shift), faces)

plate, side, bar = load_blend("Pico Frame.blend", "Stinger Pico MMU_14.001",
                              "Stinger Pico MMU_14", "Stinger Pico MMU_12")
flat = (Y, -Z, -X)
fit("mmu_left", plate, "accent", at=place(*flat, (-5.38 - WIDER, -67.38, 168.4)))
fit("mmu_right", side, "accent", at=place(*flat, (28.49, -67.37, 168.23)))
fit("mmu_bar", bar, "accent", at=place(*flat, (31.56, -67.58, 166.96)))
gear, = load_blend("gear.blend", "Stinger Pico MMU_21.001")
fit("feeder_gear", gear, "accent", feeder, place(-Z, Y, X, (-53.84, -145.53, 129.19)), 5000)

hub, = load_blend("FILAMENT hUB.blend", "Cube")
HUB = Vector((0, -175, TABLE + 11.6 - MMU_AT.z))
add("hub", hub, "printed", mmu, Matrix.Translation(HUB - Vector((0, 25.5, 0))), 2500)
for lane in range(4):
    x = PITCH * (lane - 1.5)
    node(f"lane_{lane}_out", mmu, (x, -44.7 - FEEDER.y, 18.6 - FEEDER.z))
    node(f"lane_{lane}_mid", mmu, (x, 0, 5.6))
    node(f"lane_{lane}_in", mmu, (x, 37.8 - FEEDER.y, 14.3 - FEEDER.z))
    hx, hz = ((-5.6, 5.6), (5.6, 5.6), (-5.6, -5.6), (5.6, -5.6))[lane]
    port = HUB + Vector((hx, 25, hz))
    rod("collar", port, port + Y * 4.5, 4.6, "collar", mmu, 24)
    node(f"hub_in_{lane}", mmu, port + Y * 4.5)
rod("collar", HUB - Y * 30, HUB - Y * 26, 4.6, "collar", mmu, 24)
node("hub_out", mmu, HUB - Y * 30)

def supply_cover(mesh):
    """The drawing has the power supply inside its cover. Leave it out."""
    bm = bmesh.new()
    for part in pieces(mesh):
        lo, hi = bounds(part)
        if hi.y < 128 and max(hi - lo) > 60 and min(hi - lo) > 5:
            bm.from_mesh(part)
    cover = bpy.data.meshes.new("cover")
    bm.to_mesh(cover)
    bm.free()
    return cover


for name, mesh, copies in (
        ("power_supply_cover", supply_cover(psu), 1), ("ramps_box", ramps, 1), ("ramps_door", doors, 1),
        ("mosfet_box", mosfet, 1), ("z_axis_bottom_pair", bottoms, 1), ("z_axis_top_pair", tops, 1),
        ("y_rod_holder", holder, 4), ("y_belt_holder", belt_holder, 1), ("x_end_idler", idler, 1),
        ("x_end_motor", x_motor, 1),
        *((n.lower().replace("-", "_").replace("cube.001", "filament_sensor_cover"), m, 1)
          for n, m in EXTRUDER.items()),
        ("mmu_side_left", plate, 1), ("mmu_side_right", side, 1), ("mmu_top_bar", bar, 1),
        ("mmu_feeder_gear", gear, 1), ("mmu_hub", hub, 1)):
    for _ in range(copies):
        printed("custom_" + name, mesh)

# ---------------------------------------------------------------- Spools
# Not in the photos: four 1 kg spools on a rack behind the MMU, lane 1 on the
# left. The rack is a placeholder, SPOOLS moves all of it.
SPOOLS = Vector((-275, 310, TABLE + 118))
SPOOL_R, SPOOL_W, SPOOL_PITCH = 100, 58, 68
rack = node("rack", at=SPOOLS)
half = SPOOL_PITCH * 2 + 8
rod("rack_shaft", (-half - 8, 0, 0), (half + 8, 0, 0), 8, "steel", rack, 24)
for x in (-half, half):
    for y in (-70, 70):              # A-frame
        a, b = Vector((x, y, -115)), Vector((x, 0, 2))
        rod("rack_leg", a, b, 6, "frame", rack, 12)
    box("rack_foot", (x - 8, -85, -118), (x + 8, 85, -110), "frame", rack, 2)
for y in (-70, 70):
    rod("rack_bar", (-half, y, -112), (half, y, -112), 5, "frame", rack, 12)
for lane in range(4):
    spool = node(f"spool_{lane}", rack, X * (SPOOL_PITCH * (lane - 1.5)))
    ring("spool_core", X * (-SPOOL_W / 2), X * (SPOOL_W / 2), 27, 40, "printed", spool, 40)
    ring(f"spool_pack_{lane}", X * (-SPOOL_W / 2 + 3), X * (SPOOL_W / 2 - 3), 40, 84, "alu", spool)
    for side in (-1, 1):
        x = side * (SPOOL_W / 2 - 1.5)
        ring("spool_rim", X * (x - 1.5), X * (x + 1.5), 86, SPOOL_R, "printed", spool)
        ring("spool_hub", X * (x - 1.5), X * (x + 1.5), 27, 46, "printed", spool, 40)
        for i in range(5):
            a = 2 * math.pi * i / 5
            way = Vector((0, math.cos(a), math.sin(a)))
            bm = bmesh.new()
            bmesh.ops.create_cube(bm, size=1)
            bmesh.ops.scale(bm, verts=bm.verts, vec=(3, 46, 14))
            web = bpy.data.meshes.new("spool_web")
            bm.to_mesh(web)
            bm.free()
            add("spool_web", web, "printed", spool, axes(X, way, X.cross(way), at=X * x + way * 66))

# ---------------------------------------------------------------- Export
# One mesh per moving part and material draws much faster than hundreds
groups = {}
for ob in [] if FULL else scene.objects:
    if ob.type == "MESH" and not ob.name.startswith(("heatbed", "heater_block", "nozzle", "spool_pack")):
        groups.setdefault((ob.parent, ob.data.materials[0]), []).append(ob)
for (parent, mat), obs in groups.items():
    bpy.ops.object.select_all(action="DESELECT")
    for ob in obs:
        ob.select_set(True)
    bpy.context.view_layer.objects.active = obs[0]
    if len(obs) > 1:
        bpy.ops.object.join()
    obs[0].name = f"{parent.name}_{mat.name}"
tris = sum(len(p.vertices) - 2 for o in scene.objects if o.type == "MESH" for p in o.data.polygons)
print(f"MODEL {len(scene.objects)} nodes, {tris} triangles")
os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
bpy.ops.export_scene.gltf(filepath=OUT, export_format="GLB", export_yup=False,
                          export_apply=True, export_texcoords=False,
                          export_animations=False)

if args.preview:
    carriage.location.x, gantry.location.z, bed.location.y = 125, 60, -125
    bpy.context.view_layer.update()
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.show_cavity = True
    scene.view_settings.view_transform = "Standard"
    scene.world = bpy.data.worlds.new("w")
    scene.render.resolution_x, scene.render.resolution_y = 960, 720
    lens = bpy.data.objects.new("lens", bpy.data.cameras.new("lens"))
    scene.collection.objects.link(lens)
    lens.data.type, lens.data.clip_end = "ORTHO", 9000
    scene.camera = lens
    for tag, target, view, scale in (
            ("iso", (-10, 20, 90), (-0.45, -1, 0.5), 980),
            ("front", (125, 0, 120), (0, -1, 0), 560),
            ("side", (125, 120, 90), (-0.8, 0.9, 0.35), 700),
            ("head", (125, 0, 90), (-0.55, -1, 0.3), 170),
            ("mmuback", MMU_AT, (0.5, 1, 0.5), 170),
            ("mmu", MMU_AT + Vector((0, -10, 0)), (-0.45, -1, 0.75), 170)):
        view = Vector(view).normalized()
        lens.data.ortho_scale = scale
        lens.location = Vector(target) + view * 3000
        lens.rotation_euler = (-view).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = f"{os.path.splitext(args.preview)[0]}_{tag}.png"
        bpy.ops.render.render(write_still=True)


def sound(bm):
    return all(len(e.link_faces) == 2 for e in bm.edges)


def mend(bm):
    """Cut out the places where faces overlap or don't meet, and close them."""
    for _ in range(12):
        if sound(bm):
            return
        bad = {f for e in bm.edges if len(e.link_faces) > 2 for f in e.link_faces if f.calc_area() < 4}
        bmesh.ops.delete(bm, geom=list(bad), context="FACES")
        seen = set()                 # Then the crumbs
        for face in list(bm.faces):
            if face in seen:
                continue
            island, stack = [], [face]
            seen.add(face)
            while stack:
                island.append(stack.pop())
                for other in {f for e in island[-1].edges for f in e.link_faces} - seen:
                    seen.add(other)
                    stack.append(other)
            if sum(f.calc_area() for f in island) < 20:
                bmesh.ops.delete(bm, geom=island, context="FACES")
        bmesh.ops.holes_fill(bm, edges=[e for e in bm.edges if e.is_boundary], sides=0)
        bmesh.ops.triangulate(bm, faces=bm.faces)
        bmesh.ops.dissolve_degenerate(bm, dist=0.01, edges=bm.edges)
        bmesh.ops.delete(bm, geom=[e for e in bm.edges if not e.link_faces], context="EDGES")


def export_print(path, mesh):
    """Close small gaps, lay the part on its best face, and write it."""
    for gap in (0, 1e-5, 1e-4, 1e-3, 1e-2, 3e-2):
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=max(gap, 1e-6))
        if gap:
            bmesh.ops.dissolve_degenerate(bm, dist=gap, edges=bm.edges)
            bmesh.ops.holes_fill(bm, edges=[e for e in bm.edges if e.is_boundary], sides=0)
        if gap == 3e-2:
            mend(bm)
        if sound(bm) or gap == 3e-2:
            break
        bm.free()
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    good = sound(bm)

    def contact(down):
        lowest = max(v.co.dot(down) for v in bm.verts)
        return sum(f.calc_area() for f in bm.faces if f.normal.dot(down) > 0.999
                   and f.calc_center_median().dot(down) > lowest - 0.05)
    options = {tuple(d): contact(d) for d in (-Z, Z, X, -X, Y, -Y)}
    best = max(options, key=options.get)
    if options[tuple(-Z)] > 0.5 * options[best]:     # Leave it as it was drawn
        best = tuple(-Z)
    bmesh.ops.transform(bm, matrix=Vector(best).rotation_difference(-Z).to_matrix().to_4x4(), verts=bm.verts)
    lo = Vector([min(v.co[i] for v in bm.verts) for i in range(3)])
    hi = Vector([max(v.co[i] for v in bm.verts) for i in range(3)])
    bmesh.ops.translate(bm, vec=-Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z)), verts=bm.verts)
    out = bpy.data.meshes.new("print")
    bm.to_mesh(out)
    bm.free()
    write_stl(path, [(out, Matrix())])
    print("PRINT", os.path.basename(path), [round(v, 1) for v in hi - lo], "ok" if good else "HAS GAPS")


def write_stl(path, items):
    with open(path, "wb") as f:
        f.write(b"Stinger".ljust(80))
        f.write(struct.pack("<I", sum(len(m.loop_triangles) or m.calc_loop_triangles() or
                                      len(m.loop_triangles) for m, _ in items)))
        for mesh, matrix in items:
            co = [matrix @ v.co for v in mesh.vertices]
            for tri in mesh.loop_triangles:
                a, b, c = (co[i] for i in tri.vertices)
                f.write(struct.pack("<12fH", *(b - a).cross(c - a).normalized(), *a, *b, *c, 0))


if FULL:
    carriage.location.x, gantry.location.z, bed.location.y = 125, 60, -125
    bpy.context.view_layer.update()
    folder = os.path.join(FULL, "Printable parts")
    os.makedirs(folder, exist_ok=True)
    for (name, *_), (mesh, copies) in sorted(PRINTS.items(), key=lambda p: p[0]):
        export_print(os.path.join(folder, name + (f" x{copies}" if copies > 1 else "") + ".stl"), mesh)
    export_print(os.path.join(folder, "lcd_supports_pair.stl"), load_stl(os.path.join(
        SRC, "Original-Prusa-i3-MK3", "Original-Prusa-i3-MK3", "Printed-Parts", "stl", "lcd-supports.stl")))
    of_mmu, of_printer = [], []
    for ob in scene.objects:
        if ob.type == "MESH":
            up = ob
            while up.parent:
                up = up.parent
            (of_mmu if up == mmu else of_printer if up != rack else []).append((ob.data, ob.matrix_world.copy()))
    write_stl(os.path.join(FULL, "Assembled MMU.stl"), of_mmu)
    write_stl(os.path.join(FULL, "Assembled printer.stl"), of_printer)
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(FULL, "Stinger printer and MMU.blend"), compress=True)
