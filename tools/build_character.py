"""Build "Ibu Warung" -- a middle-aged Indonesian warung vendor -- as a rigged,
animated GLB ready to drop into a Three.js game.

Runs inside Blender 4.2 (background mode) with the MPFB2 / MakeHuman Community
extension enabled. Every body, clothing and hair asset comes from the CC0
makehuman_system_assets pack; the apron geometry and the batik fabric are
generated here.

Usage:
    blender --background --factory-startup --python tools/build_character.py \
            --python-exit-code 1

Environment:
    MH_ASSETS_ZIP   path to makehuman_system_assets_cc0.zip (needed on a cold cache)
    OUT_DIR         output directory, defaults to "dist"
"""

import json
import math
import os
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector

MH_ASSETS_ZIP = os.environ.get("MH_ASSETS_ZIP", "")
OUT_DIR = os.path.abspath(os.environ.get("OUT_DIR", "dist"))
MODEL_PATH = os.path.join(OUT_DIR, "models", "ibu-warung.glb")
FPS = 24
MAX_TEXTURE_SIZE = 1024

MISSING_BONES = set()
REPORT = {"missing_assets": []}


def log(message):
    print("[ibu-warung] " + str(message), flush=True)


# ---------------------------------------------------------------------------
# MPFB2 extension plumbing
# ---------------------------------------------------------------------------

def dynamic_import(absolute_package_str, key):
    """MPFB ships as a Blender extension, so its absolute package name
    (bl_ext.<repo>.<id>) is only known at runtime. Same pattern as MPFB's own
    script_samples."""
    import importlib
    for amod in sys.modules:
        if amod.endswith(absolute_package_str):
            mod = importlib.import_module(amod)
            if not hasattr(mod, key):
                raise AttributeError("Module %s does not have attribute %s" % (amod, key))
            return getattr(mod, key)
    raise ValueError("No module found with name ending in " + absolute_package_str)


def log_repos():
    try:
        for repo in bpy.context.preferences.extensions.repos:
            log("extension repo: name=%r module=%r dir=%r enabled=%s"
                % (repo.name, repo.module, repo.directory, getattr(repo, "enabled", "?")))
    except Exception as exc:  # noqa: BLE001
        log("could not list extension repositories: %r" % (exc,))


def ensure_mpfb_repository():
    """Make sure Blender knows about a user repository whose directory holds the
    MPFB folder. Dropping the folder into the extensions directory is only half
    the job: without a repository entry Blender never builds the
    bl_ext.user_default.mpfb module."""
    try:
        extensions_root = bpy.utils.user_resource('EXTENSIONS')
    except Exception as exc:  # noqa: BLE001
        log("could not resolve the extensions directory: %r" % (exc,))
        return False

    expected = os.environ.get("MPFB_EXT_DIR") or os.path.join(extensions_root, "user_default")
    expected = os.path.abspath(expected)
    if not os.path.isdir(os.path.join(expected, "mpfb")):
        log("no mpfb folder at %s" % expected)
        return False

    repos = bpy.context.preferences.extensions.repos
    for repo in repos:
        if os.path.abspath(repo.directory) != expected:
            continue
        log("repository %r already points at %s" % (repo.name, expected))
        if not repo.enabled:
            repo.enabled = True
        repo.use_cache = False
        return True

    try:
        repo = repos.new(name="User Default", directory=expected, source='USER')
        repo.use_cache = False
        log("registered repository %r -> %r" % (repo.name, repo.module))
        return True
    except Exception as exc:  # noqa: BLE001
        log("could not register a repository for %s: %r" % (expected, exc))
        return False


def enable_mpfb():
    module = "bl_ext.user_default.mpfb"
    if module in sys.modules:
        log("MPFB already loaded")
        return module

    log_repos()

    try:
        bpy.ops.preferences.addon_enable(module=module)
    except Exception as exc:  # noqa: BLE001 - the diagnostics below matter more
        log("addon_enable raised: %r" % (exc,))

    if module not in sys.modules:
        # The workflow drops the extension into the extensions directory, so
        # Blender has to be told to rescan: register the repository, rebuild
        # the module list, then ask again.
        ensure_mpfb_repository()
        log("refreshing the extension repositories")
        import importlib
        import addon_utils
        try:
            bpy.ops.extensions.repo_refresh_all()
        except Exception as exc:  # noqa: BLE001
            log("repo_refresh_all raised: %r" % (exc,))
        importlib.invalidate_caches()
        try:
            addon_utils.modules_refresh()
        except Exception as exc:  # noqa: BLE001
            log("modules_refresh raised: %r" % (exc,))
        try:
            addon_utils.enable(module, default_set=True, persistent=False)
        except Exception as exc:  # noqa: BLE001
            log("addon_utils.enable raised: %r" % (exc,))
        try:
            bpy.ops.preferences.addon_enable(module=module)
        except Exception as exc:  # noqa: BLE001
            log("second addon_enable attempt raised: %r" % (exc,))

    if module not in sys.modules:
        log_repos()
        raise RuntimeError("MPFB2 could not be enabled; see the log above")

    log("MPFB enabled as %s" % module)
    return module


# ---------------------------------------------------------------------------
# Blender helpers
# ---------------------------------------------------------------------------

def clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in (bpy.data.meshes, bpy.data.armatures, bpy.data.materials,
                       bpy.data.cameras, bpy.data.lights, bpy.data.actions):
        for block in list(collection):
            if block.users == 0:
                collection.remove(block)


def activate(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def apply_modifier(obj, modifier_name):
    activate(obj)
    bpy.ops.object.modifier_apply(modifier=modifier_name)


def bone_center(rig, name):
    bone = rig.data.bones.get(name)
    if bone is None:
        return None
    head = rig.matrix_world @ bone.head_local
    tail = rig.matrix_world @ bone.tail_local
    return head, tail, (head.z + tail.z) * 0.5


def set_bone_rot(arm, name, world_rots):
    """Rotate a pose bone about one or more *world* axes.

    Bone roll is whatever MPFB's rig happened to pick, so local-axis euler
    values would be guesswork. Expressing the rotations in world axes and
    converting through the bone's rest matrix keeps the animation readable.
    """
    pose_bone = arm.pose.bones.get(name)
    if pose_bone is None:
        MISSING_BONES.add(name)
        return None
    rot = Matrix.Identity(3)
    for axis, degrees in world_rots:
        rot = Matrix.Rotation(math.radians(degrees), 3, axis) @ rot
    rest = pose_bone.bone.matrix_local.to_3x3()
    pose_bone.rotation_mode = 'QUATERNION'
    pose_bone.rotation_quaternion = (rest.inverted() @ rot @ rest).to_quaternion()
    return pose_bone


def set_bone_loc(arm, name, world_delta):
    pose_bone = arm.pose.bones.get(name)
    if pose_bone is None:
        MISSING_BONES.add(name)
        return None
    basis = pose_bone.bone.matrix_local.to_3x3()
    pose_bone.location = basis.inverted() @ Vector(world_delta)
    return pose_bone


# ---------------------------------------------------------------------------
# Character parameters
# ---------------------------------------------------------------------------

MACRO_DETAILS = {
    "gender": 1.0,        # female
    "age": 0.65,          # middle aged
    "muscle": 0.40,
    "weight": 0.55,
    "proportions": 0.55,
    "height": 0.40,       # a touch short, around 1.55 m
    "cupsize": 0.70,
    "firmness": 0.35,
    "race": {"asian": 1.0, "caucasian": 0.0, "african": 0.0},
}

SKIN_ASSET = "middleage_asian_female.mhmat"


def mhclo_uuid(path):
    """MHCLO files carry a uuid line; MPFB keys alternative materials off it."""
    try:
        with open(path, "r", errors="ignore") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) > 1 and parts[0].strip().lower() == "uuid":
                    return parts[1].strip()
    except OSError as exc:
        log("could not read %s: %r" % (path, exc))
    return None


def add_asset(HumanService, AssetService, basemesh, subdir, filename, asset_type,
              alternative_materials=None):
    """Add an MHCLO asset. A missing asset is logged and skipped, never fatal:
    the character is still worth shipping without a ponytail."""
    path = AssetService.find_asset_absolute_path(filename, asset_subdir=subdir)
    if path is None:
        log("ASSET MISSING: %s/%s (%s) -- skipping" % (subdir, filename, asset_type))
        REPORT["missing_assets"].append("%s/%s" % (subdir, filename))
        return None
    log("adding %-10s <- %s" % (asset_type, os.path.basename(path)))
    try:
        return HumanService.add_mhclo_asset(
            path, basemesh, asset_type=asset_type, subdiv_levels=0,
            material_type="GAMEENGINE", alternative_materials=alternative_materials)
    except Exception as exc:  # noqa: BLE001
        log("ASSET FAILED: %s (%s): %r" % (filename, asset_type, exc))
        REPORT["missing_assets"].append("%s/%s (%r)" % (subdir, filename, exc))
        return None


# ---------------------------------------------------------------------------
# Apron (celemek)
# ---------------------------------------------------------------------------

APRON_MATERIAL = "apron_cotton"
APRON_COLOR = (0.855, 0.835, 0.760, 1.0)   # washed-out cream cotton
APRON_COLS = 17
APRON_ROWS = 19
WEIGHT_CHAIN = ["pelvis", "spine_01", "spine_02", "spine_03", "neck_01"]


def evaluated_world_points(obj):
    """World-space vertex positions with every modifier and shape key applied.

    Nothing here may assume the model's absolute size: MPFB builds the human at
    a scale factor that is only known at runtime, and the macro targets live in
    shape keys that only the dependency graph evaluates.
    """
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        matrix = evaluated.matrix_world
        return [matrix @ vert.co for vert in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def character_height(points):
    if not points:
        raise RuntimeError("the basemesh evaluated to no vertices")
    lo = min(p.z for p in points)
    hi = max(p.z for p in points)
    return hi - lo


# Apron width as a fraction of total body height, measured off a stand-in
# build: chest half width, then the skirt flaring out below the waist.
APRON_CHEST_FRACTION = 0.115
APRON_HEM_FRACTION = 0.155


def _apron_profile(z_top, z_hem, height, rows=APRON_ROWS):
    """Per-row (z, radius) pairs. The radius is driven by body height rather than
    measured off the mesh, because a horizontal slice through the chest also
    catches the upper arms and would make the bib absurdly wide."""
    profile = []
    for index in range(rows):
        t = index / (rows - 1)
        z = z_top + (z_hem - z_top) * t
        fraction = APRON_CHEST_FRACTION + (APRON_HEM_FRACTION - APRON_CHEST_FRACTION) * t
        profile.append((z, height * fraction))
    log("apron profile: chest r=%.3f, hem r=%.3f (body height %.3f m)"
        % (profile[0][1], profile[-1][1], height))
    return profile


def _apron_sheet(name, profile):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    rows = []
    last_index = len(profile) - 1
    for j, (z, radius) in enumerate(profile):
        t = j / last_index
        # narrow bib over the chest, widening to the skirt below the waist
        half_angle = 0.55 + (0.95 - 0.55) * t
        row = []
        for i in range(APRON_COLS):
            s = i / (APRON_COLS - 1)
            angle = (s * 2.0 - 1.0) * half_angle
            row.append(bm.verts.new((radius * 1.04 * math.sin(angle),
                                     -radius * 1.02 * math.cos(angle),
                                     z)))
        rows.append(row)
    for j in range(len(rows) - 1):
        for i in range(APRON_COLS - 1):
            bm.faces.new((rows[j][i], rows[j][i + 1], rows[j + 1][i + 1], rows[j + 1][i]))
    bm.normal_update()
    bm.to_mesh(mesh)
    bm.free()
    for poly in mesh.polygons:
        poly.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _add_tube(bm, points, radius, ring=6):
    """Append a capped tube through the given polyline into an existing bmesh."""
    pts = [Vector(p) for p in points]
    rings = []
    for index, point in enumerate(pts):
        if index == 0:
            direction = pts[1] - pts[0]
        elif index == len(pts) - 1:
            direction = pts[-1] - pts[-2]
        else:
            direction = pts[index + 1] - pts[index - 1]
        if direction.length < 1e-6:
            continue
        direction.normalize()
        reference = Vector((0.0, 0.0, 1.0))
        if abs(direction.dot(reference)) > 0.95:
            reference = Vector((0.0, 1.0, 0.0))
        side = direction.cross(reference).normalized()
        up = side.cross(direction).normalized()
        ring_verts = []
        for k in range(ring):
            angle = 2.0 * math.pi * k / ring
            offset = side * (math.cos(angle) * radius) + up * (math.sin(angle) * radius)
            ring_verts.append(bm.verts.new(point + offset))
        rings.append(ring_verts)
    if len(rings) < 2:
        return
    for index in range(len(rings) - 1):
        for k in range(ring):
            try:
                bm.faces.new((rings[index][k], rings[index][(k + 1) % ring],
                              rings[index + 1][(k + 1) % ring], rings[index + 1][k]))
            except ValueError:
                continue
    for cap in (tuple(reversed(rings[0])), tuple(rings[-1])):
        try:
            bm.faces.new(cap)
        except ValueError:
            continue


def _blend_weights(centres, z):
    """Split a vertex between the two nearest spine bones so the apron follows
    the torso instead of shearing. Deterministic, unlike bone heat, which
    routinely fails on open sheets."""
    centres = sorted(centres, key=lambda item: item[1])
    if z <= centres[0][1]:
        return [(centres[0][0], 1.0)]
    if z >= centres[-1][1]:
        return [(centres[-1][0], 1.0)]
    for index in range(len(centres) - 1):
        low_name, low_z = centres[index]
        high_name, high_z = centres[index + 1]
        if low_z <= z <= high_z:
            t = (z - low_z) / max(high_z - low_z, 1e-5)
            return [(low_name, 1.0 - t), (high_name, t)]
    return [(centres[-1][0], 1.0)]


def _cotton_material():
    mat = bpy.data.materials.get(APRON_MATERIAL)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(APRON_MATERIAL)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    out.location = (400, 0)
    bsdf = tree.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    bsdf.inputs["Base Color"].default_value = APRON_COLOR
    bsdf.inputs["Roughness"].default_value = 0.90
    if "Sheen Weight" in bsdf.inputs:
        bsdf.inputs["Sheen Weight"].default_value = 0.25
    tree.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    mat.diffuse_color = APRON_COLOR
    return mat


def build_apron(basemesh, daster, rig, height):
    centres = []
    for name in WEIGHT_CHAIN:
        found = bone_center(rig, name)
        if found is not None:
            centres.append((name, found[2]))
    if len(centres) < 3:
        raise RuntimeError("could not resolve the spine chain from the rig")

    pelvis = bone_center(rig, "pelvis")
    knee = bone_center(rig, "calf_l")
    neck = bone_center(rig, "neck_01")
    if pelvis is None or knee is None or neck is None:
        raise RuntimeError("could not resolve the pelvis, calf and neck bones")

    waist = centres[1][1]
    z_top = neck[0].z - (neck[0].z - waist) * 0.30     # upper chest, below the collarbone
    z_hem = knee[0].z + (pelvis[0].z - knee[0].z) * 0.55
    log("apron weight centres: %s" % ([("%s" % n, round(z, 3)) for n, z in centres],))
    log("apron spans z=%.3f .. %.3f" % (z_top, z_hem))

    profile = _apron_profile(z_top, z_hem, height)
    apron = _apron_sheet("apron", profile)

    if daster is not None:
        shrink = apron.modifiers.new("shrink", 'SHRINKWRAP')
        shrink.target = daster
        shrink.wrap_method = 'NEAREST_SURFACEPOINT'
        shrink.offset = profile[0][1] * 0.020
        try:
            apply_modifier(apron, shrink.name)
            log("apron shrinkwrapped onto the daster")
        except Exception as exc:  # noqa: BLE001
            log("apron shrinkwrap failed (%r); keeping the measured sheet" % (exc,))
            if apron.modifiers.get("shrink") is not None:
                apron.modifiers.remove(apron.modifiers["shrink"])
    else:
        log("no daster object to shrinkwrap onto; keeping the measured sheet")

    corner_right = apron.data.vertices[0].co.copy()
    corner_left = apron.data.vertices[APRON_COLS - 1].co.copy()

    solidify = apron.modifiers.new("solidify", 'SOLIDIFY')
    solidify.thickness = profile[0][1] * 0.02
    solidify.offset = 0.0
    apply_modifier(apron, solidify.name)

    subsurf = apron.modifiers.new("subdivision", 'SUBSURF')
    subsurf.levels = 1
    subsurf.render_levels = 1
    apply_modifier(apron, subsurf.name)

    # Neck loop and waist tie, added as tubes in the same bmesh.
    chest_radius = profile[0][1]
    neck_radius = height * 0.045
    strap_radius = height * 0.0055
    span = abs(z_top - z_hem)

    bm = bmesh.new()
    bm.from_mesh(apron.data)
    for corner in (corner_left, corner_right):
        sign = 1.0 if corner.x >= 0 else -1.0
        chest_y = corner.y - chest_radius * 0.02
        _add_tube(bm, [
            corner,
            Vector((corner.x * 0.94, chest_y, z_top - span * 0.09)),
            Vector((sign * neck_radius * 0.85, chest_y * 0.55, neck[0].z - height * 0.035)),
            Vector((sign * neck_radius * 0.50, chest_y * 0.10, neck[0].z)),
        ], radius=strap_radius)
    # Waist tie: round the sides and knot behind the back.
    tie_z = waist + span * 0.03
    side_radius = chest_radius * 1.15
    for sign in (-1.0, 1.0):
        _add_tube(bm, [
            Vector((sign * side_radius * 0.86, -side_radius * 0.50, tie_z)),
            Vector((sign * side_radius * 1.02, side_radius * 0.10, tie_z)),
            Vector((sign * side_radius * 0.50, side_radius * 0.78, tie_z - strap_radius)),
        ], radius=strap_radius * 1.2)
    bm.normal_update()
    bm.to_mesh(apron.data)
    bm.free()
    for poly in apron.data.polygons:
        poly.use_smooth = True

    apron.data.materials.clear()
    apron.data.materials.append(_cotton_material())

    groups = {}
    for vert in apron.data.vertices:
        z = (apron.matrix_world @ vert.co).z
        for name, weight in _blend_weights(centres, z):
            if name not in groups:
                groups[name] = apron.vertex_groups.new(name=name)
            groups[name].add([vert.index], weight, 'REPLACE')

    # Parent to the rig, not the basemesh: MPFB's export staging walks the
    # armature's direct children and would otherwise drop the apron.
    apron.parent = rig
    apron.matrix_parent_inverse = rig.matrix_world.inverted()
    modifier = apron.modifiers.new("Armature", 'ARMATURE')
    modifier.object = rig

    log("apron built: %d verts, %d vertex groups"
        % (len(apron.data.vertices), len(apron.vertex_groups)))
    return apron


# ---------------------------------------------------------------------------
# Batik daster material
# ---------------------------------------------------------------------------

BATIK_TEXTURE_SIZE = 1024


def _batik_color_node(tree, x=0, y=0):
    """A batik-ish motif: cream ground with brown crackle outlines and dots.
    Built procedurally, so no licensed fabric texture is involved."""
    nodes, links = tree.nodes, tree.links

    coord = nodes.new("ShaderNodeTexCoord")
    coord.location = (x - 900, y)

    edges = nodes.new("ShaderNodeTexVoronoi")
    edges.location = (x - 700, y + 200)
    edges.feature = 'DISTANCE_TO_EDGE'
    edges.inputs["Scale"].default_value = 9.0
    links.new(coord.outputs["Object"], edges.inputs["Vector"])

    edge_ramp = nodes.new("ShaderNodeValToRGB")
    edge_ramp.location = (x - 500, y + 200)
    edge_ramp.color_ramp.interpolation = 'EASE'
    edge_ramp.color_ramp.elements[0].position = 0.0
    edge_ramp.color_ramp.elements[0].color = (1, 1, 1, 1)
    edge_ramp.color_ramp.elements[1].position = 0.055
    edge_ramp.color_ramp.elements[1].color = (0, 0, 0, 1)
    links.new(edges.outputs["Distance"], edge_ramp.inputs["Fac"])

    dots = nodes.new("ShaderNodeTexVoronoi")
    dots.location = (x - 700, y - 60)
    dots.feature = 'F1'
    dots.inputs["Scale"].default_value = 26.0
    links.new(coord.outputs["Object"], dots.inputs["Vector"])

    dot_ramp = nodes.new("ShaderNodeValToRGB")
    dot_ramp.location = (x - 500, y - 60)
    dot_ramp.color_ramp.interpolation = 'EASE'
    dot_ramp.color_ramp.elements[0].position = 0.0
    dot_ramp.color_ramp.elements[0].color = (0.55, 0.55, 0.55, 1)
    dot_ramp.color_ramp.elements[1].position = 0.18
    dot_ramp.color_ramp.elements[1].color = (0, 0, 0, 1)
    links.new(dots.outputs["Distance"], dot_ramp.inputs["Fac"])

    noise = nodes.new("ShaderNodeTexNoise")
    noise.location = (x - 700, y - 320)
    noise.inputs["Scale"].default_value = 34.0
    noise.inputs["Detail"].default_value = 6.0
    links.new(coord.outputs["Object"], noise.inputs["Vector"])

    noise_ramp = nodes.new("ShaderNodeValToRGB")
    noise_ramp.location = (x - 500, y - 320)
    noise_ramp.color_ramp.elements[0].position = 0.40
    noise_ramp.color_ramp.elements[0].color = (0, 0, 0, 1)
    noise_ramp.color_ramp.elements[1].position = 0.62
    noise_ramp.color_ramp.elements[1].color = (0.30, 0.30, 0.30, 1)
    links.new(noise.outputs["Fac"], noise_ramp.inputs["Fac"])

    combined = nodes.new("ShaderNodeMixRGB")
    combined.location = (x - 300, y + 100)
    combined.blend_type = 'SCREEN'
    combined.inputs["Fac"].default_value = 1.0
    links.new(edge_ramp.outputs["Color"], combined.inputs["Color1"])
    links.new(dot_ramp.outputs["Color"], combined.inputs["Color2"])

    combined2 = nodes.new("ShaderNodeMixRGB")
    combined2.location = (x - 120, y + 20)
    combined2.blend_type = 'SCREEN'
    combined2.inputs["Fac"].default_value = 1.0
    links.new(combined.outputs["Color"], combined2.inputs["Color1"])
    links.new(noise_ramp.outputs["Color"], combined2.inputs["Color2"])

    mix = nodes.new("ShaderNodeMixRGB")
    mix.location = (x + 100, y)
    mix.inputs["Color1"].default_value = (0.88, 0.83, 0.69, 1.0)     # cream
    mix.inputs["Color2"].default_value = (0.29, 0.145, 0.065, 1.0)   # dark brown
    links.new(combined2.outputs["Color"], mix.inputs["Fac"])
    return mix.outputs["Color"]


def build_daster_material(daster):
    """Bake the procedural batik into a 1024 px texture: glTF carries images,
    not shader graphs."""
    if daster is None:
        log("no daster object; skipping the batik material")
        return None

    image = bpy.data.images.get("daster_batik")
    if image is None:
        image = bpy.data.images.new("daster_batik", BATIK_TEXTURE_SIZE, BATIK_TEXTURE_SIZE, alpha=False)
        image.colorspace_settings.name = 'sRGB'

    if not daster.data.uv_layers:
        log("daster has no UV map; unwrapping")
        try:
            activate(daster)
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=0.01)
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception as exc:  # noqa: BLE001
            log("could not unwrap the daster: %r" % (exc,))
            return None

    bake_mat = bpy.data.materials.new("daster_batik_source")
    bake_mat.use_nodes = True
    tree = bake_mat.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    out.location = (400, 0)
    emission = tree.nodes.new("ShaderNodeEmission")
    emission.location = (100, 0)
    emission.inputs["Strength"].default_value = 1.0
    tree.links.new(_batik_color_node(tree), emission.inputs["Color"])
    tree.links.new(emission.outputs["Emission"], out.inputs["Surface"])

    target = tree.nodes.new("ShaderNodeTexImage")
    target.location = (100, -320)
    target.image = image
    tree.nodes.active = target
    target.select = True

    previous = [slot.material for slot in daster.material_slots]
    daster.data.materials.clear()
    daster.data.materials.append(bake_mat)

    scene = bpy.context.scene
    previous_engine = scene.render.engine
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False

    baked = False
    try:
        activate(daster)
        scene.render.bake.use_clear = True
        scene.render.bake.margin = 8
        bpy.ops.object.bake(type='EMIT')
        image.pack()
        baked = True
        log("baked the batik pattern into a %dx%d texture"
            % (BATIK_TEXTURE_SIZE, BATIK_TEXTURE_SIZE))
    except Exception as exc:  # noqa: BLE001
        log("batik bake failed (%r); falling back to a flat daster" % (exc,))
    finally:
        scene.render.engine = previous_engine

    final = bpy.data.materials.new("daster_batik")
    final.use_nodes = True
    final_tree = final.node_tree
    final_tree.nodes.clear()
    final_out = final_tree.nodes.new("ShaderNodeOutputMaterial")
    final_out.location = (400, 0)
    bsdf = final_tree.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    bsdf.inputs["Roughness"].default_value = 0.80
    final_tree.links.new(bsdf.outputs["BSDF"], final_out.inputs["Surface"])
    if baked:
        texture = final_tree.nodes.new("ShaderNodeTexImage")
        texture.location = (-200, 0)
        texture.image = image
        uv_map = final_tree.nodes.new("ShaderNodeUVMap")
        uv_map.location = (-450, -150)
        uv_map.uv_map = daster.data.uv_layers[0].name
        final_tree.links.new(uv_map.outputs["UV"], texture.inputs["Vector"])
        final_tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        bsdf.inputs["Base Color"].default_value = (0.55, 0.34, 0.22, 1.0)
    final.diffuse_color = (0.55, 0.34, 0.22, 1.0)

    daster.data.materials.clear()
    daster.data.materials.append(final)
    if previous and previous[0] is not None:
        bpy.data.materials.remove(previous[0])
    bpy.data.materials.remove(bake_mat)
    return final


# ---------------------------------------------------------------------------
# Animation
# ---------------------------------------------------------------------------

ANIMATED_BONES = [
    "pelvis", "spine_01", "spine_02", "spine_03", "neck_01", "head",
    "thigh_l", "thigh_r", "calf_l", "calf_r", "foot_l", "foot_r", "ball_l", "ball_r",
    "upperarm_l", "upperarm_r", "lowerarm_l", "lowerarm_r", "hand_l", "hand_r",
]

# Resting offsets: arms brought down from MPFB's A-pose, elbows softened.
BASE_POSE = {
    "upperarm_l": [("Y", 30.0), ("X", 4.0)],
    "upperarm_r": [("Y", -30.0), ("X", 4.0)],
    "lowerarm_l": [("X", -12.0)],
    "lowerarm_r": [("X", -12.0)],
    "hand_l": [("Z", -4.0)],
    "hand_r": [("Z", 4.0)],
    "thigh_l": [("Y", -1.5)],
    "thigh_r": [("Y", 1.5)],
}

# The character faces -Y, so a positive world-X rotation swings a limb backwards.
WALK_KEYS = [
    (1, {
        "thigh_l": [("X", -24)], "calf_l": [("X", 8)], "foot_l": [("X", -6)], "ball_l": [("X", 2)],
        "thigh_r": [("X", 20)], "calf_r": [("X", 16)], "foot_r": [("X", 18)], "ball_r": [("X", 20)],
        "upperarm_l": [("X", 22)], "upperarm_r": [("X", -22)],
        "lowerarm_l": [("X", -8)], "lowerarm_r": [("X", -24)],
        "pelvis": [("Y", 3.0), ("Z", -5.0)],
        "spine_02": [("Z", -4.0)], "spine_03": [("Z", 2.5)],
        "neck_01": [("Z", 1.5)], "head": [("Z", 2.5)],
    }),
    (7, {
        "thigh_l": [("X", -4)], "calf_l": [("X", 6)], "foot_l": [("X", 2)], "ball_l": [("X", 0)],
        "thigh_r": [("X", -8)], "calf_r": [("X", 40)], "foot_r": [("X", -14)], "ball_r": [("X", 0)],
        "upperarm_l": [("X", 4)], "upperarm_r": [("X", -4)],
        "lowerarm_l": [("X", -14)], "lowerarm_r": [("X", -14)],
        "pelvis": [("Y", 0.0), ("Z", 0.0)],
        "spine_02": [("Z", 0.0)], "spine_03": [("Z", 8.0)],
        "neck_01": [("Z", -1.0)], "head": [("Z", -1.0)],
    }),
    (13, {
        "thigh_l": [("X", 20)], "calf_l": [("X", 16)], "foot_l": [("X", 18)], "ball_l": [("X", 20)],
        "thigh_r": [("X", -24)], "calf_r": [("X", 8)], "foot_r": [("X", -6)], "ball_r": [("X", 2)],
        "upperarm_l": [("X", -22)], "upperarm_r": [("X", 22)],
        "lowerarm_l": [("X", -24)], "lowerarm_r": [("X", -8)],
        "pelvis": [("Y", -3.0), ("Z", 5.0)],
        "spine_02": [("Z", 4.0)], "spine_03": [("Z", -2.5)],
        "neck_01": [("Z", -1.5)], "head": [("Z", -2.5)],
    }),
    (19, {
        "thigh_l": [("X", -8)], "calf_l": [("X", 40)], "foot_l": [("X", -14)], "ball_l": [("X", 0)],
        "thigh_r": [("X", -4)], "calf_r": [("X", 6)], "foot_r": [("X", 2)], "ball_r": [("X", 0)],
        "upperarm_l": [("X", -4)], "upperarm_r": [("X", 4)],
        "lowerarm_l": [("X", -14)], "lowerarm_r": [("X", -14)],
        "pelvis": [("Y", 0.0), ("Z", 0.0)],
        "spine_02": [("Z", 0.0)], "spine_03": [("Z", 8.0)],
        "neck_01": [("Z", -1.0)], "head": [("Z", -1.0)],
    }),
]

# Pelvis bob: lowest at the two contacts, highest at the two passing poses.
WALK_PELVIS_Z = {1: -0.010, 7: 0.012, 13: -0.010, 19: 0.012, 25: -0.010}


def _merged_pose(extra):
    pose = {name: list(rots) for name, rots in BASE_POSE.items()}
    for name, rots in extra.items():
        pose[name] = list(pose.get(name, [])) + list(rots)
    return pose


def _apply_and_key(arm, pose, frame):
    for bone_name in ANIMATED_BONES:
        rots = pose.get(bone_name)
        if rots:
            pose_bone = set_bone_rot(arm, bone_name, rots)
        else:
            pose_bone = arm.pose.bones.get(bone_name)
            if pose_bone is None:
                MISSING_BONES.add(bone_name)
                continue
            pose_bone.rotation_mode = 'QUATERNION'
            pose_bone.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        if pose_bone is not None:
            pose_bone.keyframe_insert("rotation_quaternion", frame=frame)


def _new_action(arm, name):
    if arm.animation_data is None:
        arm.animation_data_create()
    existing = bpy.data.actions.get(name)
    if existing is not None:
        arm.animation_data.action = None
        bpy.data.actions.remove(existing)
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    arm.animation_data.action = action
    return action


def _smooth_curves(action):
    for fcurve in action.fcurves:
        for key in fcurve.keyframe_points:
            key.interpolation = 'BEZIER'
            key.handle_left_type = 'AUTO_CLAMPED'
            key.handle_right_type = 'AUTO_CLAMPED'


def build_walk(arm):
    """24 frame walk cycle. Frame 25 repeats frame 1 so the loop is seamless."""
    action = _new_action(arm, "Walk")
    for frame, extra in list(WALK_KEYS) + [(25, WALK_KEYS[0][1])]:
        _apply_and_key(arm, _merged_pose(extra), frame)
        pelvis = set_bone_loc(arm, "pelvis", (0.0, 0.0, WALK_PELVIS_Z.get(frame, 0.0)))
        if pelvis is not None:
            pelvis.keyframe_insert("location", frame=frame)
    _smooth_curves(action)
    log("Walk action: frames %s" % (tuple(action.frame_range),))
    return action


def build_idle(arm, length=96):
    """A relaxed four second idle: soft breathing, small head drift and a
    weight shift, the way someone stands behind a stall."""
    action = _new_action(arm, "Idle")
    two_pi = 2.0 * math.pi
    for frame in range(1, length + 2, 4):
        t = (frame - 1) / float(length)
        breathe = math.sin(two_pi * 2.0 * t)
        sway = math.sin(two_pi * 1.0 * t)
        sway_late = math.sin(two_pi * 1.0 * t + 1.1)
        pose = _merged_pose({
            "spine_01": [("X", -0.4 * breathe)],
            "spine_02": [("X", -1.3 * breathe), ("Y", 0.7 * sway)],
            "spine_03": [("X", -0.8 * breathe), ("Y", 0.5 * sway)],
            "neck_01": [("X", 0.9 * breathe)],
            "head": [("X", 1.1 * math.sin(two_pi * 2.0 * t + 0.9)),
                     ("Z", 1.4 * sway_late),
                     ("Y", 1.4 * sway)],
            "pelvis": [("Y", -1.4 * sway), ("Z", 1.0 * sway_late)],
            "thigh_l": [("X", 1.6 * sway)], "thigh_r": [("X", -1.6 * sway)],
            "calf_l": [("X", 1.2 + 1.0 * sway)], "calf_r": [("X", 1.2 - 1.0 * sway)],
            "upperarm_l": [("X", 2.0 * math.sin(two_pi * 2.0 * t + 0.4)), ("Y", 1.2 * sway)],
            "upperarm_r": [("X", 2.0 * math.sin(two_pi * 2.0 * t + 0.9)), ("Y", -1.2 * sway)],
            "lowerarm_l": [("X", -2.0 * breathe)], "lowerarm_r": [("X", -2.0 * breathe)],
        })
        _apply_and_key(arm, pose, frame)
        pelvis = set_bone_loc(arm, "pelvis", (0.009 * sway, 0.0, -0.004 + 0.004 * breathe))
        if pelvis is not None:
            pelvis.keyframe_insert("location", frame=frame)
    _smooth_curves(action)
    log("Idle action: frames %s" % (tuple(action.frame_range),))
    return action


def stash_actions(arm):
    """Put each action on its own single-strip NLA track. In 'ACTIONS' export
    mode one track becomes exactly one glTF animation, named after the track --
    which is how the clip names stay precisely Idle and Walk."""
    if arm.animation_data is None:
        arm.animation_data_create()
    for track in list(arm.animation_data.nla_tracks):
        arm.animation_data.nla_tracks.remove(track)
    arm.animation_data.action = None
    for name in ("Idle", "Walk"):
        action = bpy.data.actions.get(name)
        if action is None:
            log("action %r is missing; it cannot be stashed" % name)
            continue
        track = arm.animation_data.nla_tracks.new()
        track.name = name
        strip = track.strips.new(name, int(action.frame_range[0]), action)
        strip.name = name
        track.mute = False
    log("stashed actions on %r: %s"
        % (arm.name, [track.name for track in arm.animation_data.nla_tracks]))


def limit_textures(max_size=MAX_TEXTURE_SIZE):
    for image in bpy.data.images:
        if image.name in ("Render Result", "Viewer Node"):
            continue
        try:
            width, height = image.size
        except Exception:  # noqa: BLE001
            continue
        if width == 0 or height == 0:
            continue
        if width <= max_size and height <= max_size:
            continue
        factor = max_size / float(max(width, height))
        new_width = max(4, int(round(width * factor)))
        new_height = max(4, int(round(height * factor)))
        try:
            image.scale(new_width, new_height)
            image.pack()
            log("downscaled texture %r from %dx%d to %dx%d"
                % (image.name, width, height, new_width, new_height))
        except Exception as exc:  # noqa: BLE001
            log("could not downscale %r: %r" % (image.name, exc))


# ---------------------------------------------------------------------------
# Preview render
# ---------------------------------------------------------------------------

def look_at(obj, target):
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()


def setup_stage(height):
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 80
    scene.cycles.use_denoising = True
    scene.render.resolution_x = 720
    scene.render.resolution_y = 900
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.film_transparent = False

    world = bpy.data.worlds.get("ibu-world") or bpy.data.worlds.new("ibu-world")
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.055, 0.058, 0.062, 1.0)
    background.inputs["Strength"].default_value = 1.0
    scene.world = world

    backdrop = bpy.data.materials.new("stage_grey")
    backdrop.use_nodes = True
    bsdf = backdrop.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (0.22, 0.225, 0.23, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.85

    bpy.ops.mesh.primitive_plane_add(size=height * 6.0, location=(0, 0, 0))
    floor = bpy.context.active_object
    floor.name = "stage_floor"
    floor.data.materials.append(backdrop)

    bpy.ops.mesh.primitive_plane_add(size=height * 6.0, location=(0, height * 1.35, 0.0001))
    wall = bpy.context.active_object
    wall.name = "stage_backdrop"
    wall.rotation_euler = (math.radians(90), 0, 0)
    wall.data.materials.append(backdrop)

    # Three point lighting, positioned and powered relative to the model so the
    # exposure stays right whatever size MPFB produced.
    scale = height / 1.55
    for name, offset, energy, size in [
        ("key_light", (-1.25, -1.45, 1.68), 480.0, 1.45),
        ("fill_light", (1.58, -1.25, 0.95), 150.0, 1.70),
        ("rim_light", (0.40, 1.50, 1.70), 300.0, 1.20),
    ]:
        data = bpy.data.lights.new(name, 'AREA')
        data.energy = energy * scale * scale
        data.size = size * scale
        obj = bpy.data.objects.new(name, data)
        obj.location = tuple(value * scale for value in offset)
        bpy.context.scene.collection.objects.link(obj)
        look_at(obj, (0, 0, height * 0.62))

    camera_data = bpy.data.cameras.new("camera")
    camera_data.lens = 55.0
    camera_data.sensor_fit = 'VERTICAL'
    camera_data.sensor_height = 24.0
    camera = bpy.data.objects.new("camera", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    scene.camera = camera
    return camera


def render_shot(camera, path, location, target, lens=55.0):
    scene = bpy.context.scene
    camera.data.lens = lens
    camera.location = location
    look_at(camera, target)
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    log("rendered %s" % os.path.basename(path))


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

EXPORT_KWARGS = dict(
    export_format='GLB',
    use_selection=True,
    export_animations=True,
    export_animation_mode='ACTIONS',
    export_bake_animation=True,
    export_anim_single_armature=True,
    export_anim_slide_to_zero=True,
    export_frame_range=False,
    export_skins=True,
    export_yup=True,
    export_apply=True,
    export_image_format='AUTO',
    export_morph=False,
)


def export_glb(export_root, children):
    bpy.ops.object.select_all(action='DESELECT')
    export_root.select_set(True)
    for child in children:
        child.select_set(True)
    bpy.context.view_layer.objects.active = export_root

    kwargs = dict(EXPORT_KWARGS)
    while True:
        try:
            bpy.ops.export_scene.gltf(filepath=MODEL_PATH, **kwargs)
            return
        except TypeError as exc:
            # An operator property this Blender build does not know about: drop the
            # optional ones and try again rather than failing the whole build.
            optional = ["export_anim_single_armature", "export_anim_slide_to_zero",
                        "export_frame_range", "export_morph"]
            dropped = False
            for key in optional:
                if key in kwargs:
                    log("export option %r rejected (%r); dropping it" % (key, exc))
                    kwargs.pop(key)
                    dropped = True
                    break
            if not dropped:
                raise


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
    log("output directory: %s" % OUT_DIR)

    clear_scene()
    enable_mpfb()

    HumanService = dynamic_import("mpfb.services.humanservice", "HumanService")
    AssetService = dynamic_import("mpfb.services.assetservice", "AssetService")
    ExportService = dynamic_import("mpfb.services.exportservice", "ExportService")
    ObjectService = dynamic_import("mpfb.services.objectservice", "ObjectService")
    LocationService = dynamic_import("mpfb.services.locationservice", "LocationService")
    TargetService = dynamic_import("mpfb.services.targetservice", "TargetService")

    scene = bpy.context.scene
    scene.render.fps = FPS
    scene.frame_start = 1
    scene.frame_end = 96
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 1.0

    # --- CC0 system assets --------------------------------------------------
    user_data = LocationService.get_user_data()
    pack_json = os.path.join(user_data, "packs", "makehuman_system_assets.json")
    if not os.path.exists(pack_json):
        if not MH_ASSETS_ZIP or not os.path.isfile(MH_ASSETS_ZIP):
            raise RuntimeError("MakeHuman system assets are not installed and MH_ASSETS_ZIP is unset")
        log("installing CC0 system assets from %s" % MH_ASSETS_ZIP)
        ok, status, fixed, details = AssetService.install_asset_pack_zip(MH_ASSETS_ZIP, user_data, "FIX")
        if not ok:
            raise RuntimeError("asset pack install failed: %s" % status)
        log("asset pack installed (fixed=%s, details=%s)" % (fixed, details))
    else:
        log("CC0 system assets already installed at %s" % user_data)
    try:
        AssetService.update_all_asset_lists()
    except Exception as exc:  # noqa: BLE001
        log("update_all_asset_lists failed (continuing): %r" % (exc,))

    # --- Body ---------------------------------------------------------------
    basemesh = HumanService.create_human(macro_detail_dict=MACRO_DETAILS)
    basemesh.name = "IbuWarung.body"
    key_count = len(basemesh.data.shape_keys.key_blocks) if basemesh.data.shape_keys else 0
    log("basemesh created: %d verts, %d shape keys" % (len(basemesh.data.vertices), key_count))

    skin_path = AssetService.find_asset_absolute_path(SKIN_ASSET, asset_subdir="skins")
    if skin_path is None:
        raise RuntimeError("skin asset %s is missing from the system assets" % SKIN_ASSET)
    HumanService.set_character_skin(skin_path, basemesh, skin_type="GAMEENGINE")
    log("skin: %s" % os.path.basename(skin_path))

    rig = HumanService.add_builtin_rig(basemesh, "game_engine")
    if rig is None:
        raise RuntimeError("could not create the game_engine rig")
    REPORT["bones"] = len(rig.data.bones)
    log("rig: %s (%d bones)" % (rig.name, REPORT["bones"]))

    # --- Body parts and clothes; every one of these is optional -------------
    eyes_path = AssetService.find_asset_absolute_path("low-poly.mhclo", asset_subdir="eyes")
    eyes_alt = None
    if eyes_path:
        uuid = mhclo_uuid(eyes_path)
        if uuid:
            eyes_alt = {uuid: "materials/brown.mhmat"}
    add_asset(HumanService, AssetService, basemesh, "eyes", "low-poly.mhclo", "Eyes",
              alternative_materials=eyes_alt)
    add_asset(HumanService, AssetService, basemesh, "eyebrows", "eyebrow003.mhclo", "Eyebrows")
    add_asset(HumanService, AssetService, basemesh, "eyelashes", "eyelashes01.mhclo", "Eyelashes")
    add_asset(HumanService, AssetService, basemesh, "tongue", "tongue01.mhclo", "Tongue")
    add_asset(HumanService, AssetService, basemesh, "teeth", "teeth_base.mhclo", "Teeth")
    add_asset(HumanService, AssetService, basemesh, "hair", "ponytail01.mhclo", "Hair")
    daster = add_asset(HumanService, AssetService, basemesh, "clothes",
                       "female_casualsuit02.mhclo", "Clothes")
    add_asset(HumanService, AssetService, basemesh, "clothes", "shoes05.mhclo", "Clothes")

    # Everything below is sized off the real model, because MPFB's scale factor
    # is only known once the body exists.
    points = evaluated_world_points(basemesh)
    height = character_height(points)
    REPORT["height_m"] = round(height, 3)
    log("measured character height: %.3f m" % height)
    if not (0.9 < height < 2.2):
        log("WARNING: height %.3f m does not look like a human in metres" % height)

    # --- Apron and batik ----------------------------------------------------
    try:
        build_apron(basemesh, daster, rig, height)
    except Exception as exc:  # noqa: BLE001
        log("APRON FAILED: %r" % (exc,))
        REPORT["apron_error"] = repr(exc)

    build_daster_material(daster)

    # --- Animation ----------------------------------------------------------
    build_walk(rig)
    build_idle(rig, 96)
    rig.animation_data.action = bpy.data.actions["Idle"]
    scene.frame_set(37)
    if MISSING_BONES:
        log("bones referenced but absent from the rig: %s" % sorted(MISSING_BONES))

    # --- Preview renders ----------------------------------------------------
    camera = setup_stage(height)
    render_shot(camera, os.path.join(OUT_DIR, "preview-front.png"),
                (0.0, -2.05 * height, 0.62 * height), (0.0, 0.0, 0.50 * height))
    render_shot(camera, os.path.join(OUT_DIR, "preview-three-quarter.png"),
                (1.25 * height, -1.65 * height, 0.80 * height), (0.0, 0.0, 0.49 * height),
                lens=62.0)
    render_shot(camera, os.path.join(OUT_DIR, "preview-closeup.png"),
                (0.34 * height, -0.68 * height, 0.88 * height), (0.0, 0.0, 0.79 * height),
                lens=85.0)

    # --- Export staging -----------------------------------------------------
    stash_actions(rig)

    export_root = ExportService.create_character_copy(basemesh, name_suffix="_export")
    export_basemesh = ObjectService.find_object_of_type_amongst_nearest_relatives(export_root, "Basemesh")
    if export_basemesh is None:
        raise RuntimeError("could not find the basemesh in the export copy")

    # Bake the macro shape keys first: with none left, bake_modifiers_remove_helpers
    # takes its fast path instead of duplicating the mesh once per shape key.
    if TargetService.has_any_shapekey(export_basemesh):
        TargetService.bake_targets(export_basemesh)
        log("baked and removed the shape keys on the export copy")

    ExportService.bake_modifiers_remove_helpers(
        export_basemesh, bake_masks=True, bake_subdiv=True,
        remove_helpers=True, also_proxy=True)

    export_rig = export_root if export_root.type == 'ARMATURE' else export_basemesh.parent
    if export_rig is None or export_rig.type != 'ARMATURE':
        raise RuntimeError("could not find the armature in the export copy")
    if not export_rig.animation_data or not export_rig.animation_data.nla_tracks:
        log("the copied rig lost its NLA tracks; stashing again")
        stash_actions(export_rig)

    children = list(ObjectService.get_list_of_children(export_root))
    names = sorted(obj.name for obj in children)
    log("export hierarchy (%d): %s" % (len(names), names))
    if not any("apron" in name for name in names):
        raise RuntimeError("the apron is missing from the export copy: %s" % (names,))

    meshes = [obj for obj in children if obj.type == 'MESH']
    REPORT["mesh_objects"] = len(meshes)
    REPORT["vertices"] = sum(len(obj.data.vertices) for obj in meshes if obj.data)
    log("exporting %d mesh objects, %d vertices" % (REPORT["mesh_objects"], REPORT["vertices"]))

    limit_textures()
    export_glb(export_root, children)

    size = os.path.getsize(MODEL_PATH)
    REPORT["glb_bytes"] = size
    log("wrote %s (%.2f MB)" % (MODEL_PATH, size / (1024.0 * 1024.0)))

    with open(os.path.join(OUT_DIR, "build-report.json"), "w", encoding="utf-8") as handle:
        json.dump(REPORT, handle, indent=2, sort_keys=True)
    log("build report: %s" % REPORT)


if __name__ == "__main__":
    main()
