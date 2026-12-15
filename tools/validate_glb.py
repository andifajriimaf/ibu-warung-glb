#!/usr/bin/env python3
"""Validate the exported GLB without Blender.

Checks the binary GLB header, walks the JSON chunk and asserts the two clip
names the game matches on (/^idle/i and /walk/i) are present and spelled
exactly right. Prints a summary and exits non-zero on any problem.
"""

import json
import os
import struct
import sys

GLB_MAGIC = b"glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
EXPECTED_ANIMATIONS = ["Idle", "Walk"]


def read_glb(path):
    with open(path, "rb") as handle:
        data = handle.read()

    if len(data) < 12:
        raise ValueError("file is shorter than a GLB header")

    magic, version, declared_length = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC:
        raise ValueError("not a GLB file (magic = %r)" % (magic,))
    if version != 2:
        raise ValueError("unexpected glTF version %d" % version)
    if declared_length != len(data):
        raise ValueError("header says %d bytes but the file is %d" % (declared_length, len(data)))

    offset = 12
    document = None
    binary_length = 0
    while offset + 8 <= len(data):
        chunk_length, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        payload = data[offset:offset + chunk_length]
        offset += chunk_length
        if chunk_type == CHUNK_JSON:
            document = json.loads(payload.decode("utf-8"))
        elif chunk_type == CHUNK_BIN:
            binary_length = chunk_length

    if document is None:
        raise ValueError("no JSON chunk found")
    return document, len(data), binary_length


def check(path):
    problems = []
    document, total_bytes, binary_bytes = read_glb(path)

    animations = [entry.get("name", "") for entry in document.get("animations", [])]
    nodes = document.get("nodes", [])
    meshes = document.get("meshes", [])
    skins = document.get("skins", [])
    materials = document.get("materials", [])
    images = document.get("images", [])

    joint_count = sum(len(skin.get("joints", [])) for skin in skins)
    primitive_count = sum(len(mesh.get("primitives", [])) for mesh in meshes)
    vertex_attributes = 0
    for mesh in meshes:
        for primitive in mesh.get("primitives", []):
            if "JOINTS_0" in primitive.get("attributes", {}):
                vertex_attributes += 1

    print("file       : %s" % path)
    print("size       : %d bytes (%.2f MB)" % (total_bytes, total_bytes / (1024 * 1024)))
    print("bin chunk  : %.2f MB" % (binary_bytes / (1024 * 1024)))
    print("meshes     : %d (%d primitives, %d skinned)" % (len(meshes), primitive_count, vertex_attributes))
    print("nodes      : %d" % len(nodes))
    print("skins      : %d (%d joints)" % (len(skins), joint_count))
    print("materials  : %d, images: %d" % (len(materials), len(images)))
    print("animations : %s" % (animations,))

    if not animations:
        problems.append("no animations in the GLB")
    for wanted in EXPECTED_ANIMATIONS:
        if wanted not in animations:
            problems.append("animation %r is missing (found %s)" % (wanted, animations))

    for animation in document.get("animations", []):
        if not animation.get("channels"):
            problems.append("animation %r has no channels" % animation.get("name"))

    if not skins:
        problems.append("no skin in the GLB: the mesh would not be rigged")
    if not vertex_attributes:
        problems.append("no primitive carries JOINTS_0")

    for image in images:
        if "bufferView" not in image and "uri" in image:
            problems.append("image %r is an external URI, so the GLB is not self-contained"
                            % image.get("name"))

    limit = 6 * 1024 * 1024
    if total_bytes > limit:
        problems.append("file is %.2f MB, above the 6 MB budget" % (total_bytes / (1024 * 1024)))

    if problems:
        print("\nFAILED:")
        for problem in problems:
            print("  - " + problem)
        return 1

    print("\nOK: %s present, %.2f MB" % (", ".join(EXPECTED_ANIMATIONS), total_bytes / (1024 * 1024)))
    return 0


def main(argv):
    if len(argv) < 2:
        print("usage: validate_glb.py <path-to.glb>", file=sys.stderr)
        return 2
    path = argv[1]
    if not os.path.isfile(path):
        print("no such file: %s" % path, file=sys.stderr)
        return 2
    return check(path)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
