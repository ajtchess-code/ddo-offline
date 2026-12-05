import struct
import unittest

from ddo_offline.graphics_records import MeshGeometry, MeshGroup, mesh_vertex_attributes, parse_map_block
from ddo_offline.graphics_records import parse_mesh_geometry, parse_mesh_header, parse_mesh_sections


class DatGraphicsLayoutTests(unittest.TestCase):
    def test_topology_decodes_boundary_edges_and_rejects_wrong_adjacency(self):
        group = MeshGroup(0x31000001, 0x112, ((0, 0, 0), (1, 0, 0), (0, 1, 0)),
                          (0, 0, 0, 1, 1, 0), (), ((0, 1, 2),), 0, 32)
        mesh = MeshGeometry(0x06000002, (group,), 0)
        data = struct.pack("<3IB3IBI", 1, 1, 1, 4, 0, 0, 0, 1, 3)
        data += b"".join(struct.pack("<BH", 0, i) for i in range(3))
        data += struct.pack("<I6HI", 1, 0, 0, 1, 1, 2, 2, 3)
        data += b"".join(struct.pack("<4H", i, 0, (i + 1) % 3, 0xFFFF) for i in range(3))
        sections = parse_mesh_sections(data + b"\x00unknown", mesh)
        topology = sections.sections[0].topology
        self.assertEqual(topology.vertex_references, ((0, 0), (0, 1), (0, 2)))
        self.assertEqual(topology.edges[2], (2, 0, 0, 0xFFFF))
        self.assertEqual(sections.trailing_bytes, b"unknown")
        self.assertIsNone(parse_mesh_sections(data[:-8] + struct.pack("<4H", 2, 0, 1, 0xFFFF) + b"\x00", mesh))

    def test_sections_decode_optional_spatial_payload_and_preserve_markers(self):
        group = MeshGroup(0x31000001, 0x112, ((0, 0, 0),), (0, 0, 0, 0, 0, 0), (), (), 0, 32)
        mesh = MeshGeometry(0x06000002, (group,), 0)
        section = struct.pack("<2IB3IB", 2, 1, 4, 0, 0, 0, 0)
        spatial = b"\x01\x01" + struct.pack("<4fI", -1, -2, -3, 100, 3) + b"abc"
        data = struct.pack("<I", 2) + section + spatial + b"\x01" + section + b"\x00\x01"
        result = parse_mesh_sections(data, mesh)
        self.assertEqual(result.sections[0].spatial_payload.code, b"abc")
        self.assertEqual(result.sections[0].spatial_payload.origin, (-1, -2, -3))
        self.assertTrue(result.sections[1].prefix_marker)
        self.assertEqual(result.trailing_bytes, b"\x01")

    def test_korthos_village_map_block_wrapper(self):
        values = (0x8011678B, 16, 0, 565, 100753664, 1376256)
        data = struct.pack("<6I", *values)
        block = parse_map_block(data)
        self.assertEqual((block.did, block.region, block.landblock), (0x8011678B, 1, (0x67, 0x8B)))
        self.assertEqual(block.metadata_words, values[2:])
        self.assertIsNone(parse_map_block(data[:-1]))
        self.assertIsNone(parse_map_block(struct.pack("<6I", values[0], 12, *values[2:])))

    def test_mesh_material_table_leaves_the_body_untouched(self):
        data = struct.pack("<5I", 0x06000000, 2, 2, 0x31000012, 0x31000013)
        mesh = parse_mesh_header(data + b"mesh body")
        self.assertEqual(mesh.material_instances, (0x31000012, 0x31000013))
        self.assertEqual(mesh.body_offset, len(data))
        self.assertIsNone(parse_mesh_header(data[:-1]))
        self.assertIsNone(parse_mesh_header(struct.pack("<4I", 0x06000000, 2, 1, 0x41000012)))

    def test_geometry_decodes_standard_vertex_strides_and_checks_index_bounds(self):
        positions = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        bounds = struct.pack("<6fI", 0, 0, 0, 1, 1, 0, 0)
        for modifier, stride in ((0x112, 32), (0x30000112, 56), (0x30000152, 60), (0x30040112, 76)):
            with self.subTest(stride=stride):
                header = struct.pack("<7I", 0x06000002, 2, 1, 0x3100000C, 1, modifier, 3)
                vertices = b"".join(struct.pack("<3f", *p) + bytes(stride - 12) for p in positions)
                index_table = struct.pack("<II3H", 1, 3, 0, 2, 1)
                data = header + vertices + bounds + index_table
                mesh = parse_mesh_geometry(data + b"unparsed tail")
                self.assertEqual((mesh.vertex_stride, mesh.tail_offset), (stride, len(data)))
                group, = mesh.groups
                self.assertEqual(group.positions, positions)
                self.assertEqual(group.triangles, ((0, 2, 1),))
                self.assertIsNone(parse_mesh_geometry(data[:-2] + b"\x03\x00"))

    def test_extended_group_keeps_metadata_before_index_table(self):
        positions = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        data = struct.pack("<7I", 0x0600000A, 0x1000000C, 1, 0x3100020A, 1, 0x30020112, 3)
        attributes = struct.pack("<11f", 0, 0, 1, .25, .75, 1, 0, 0, 0, 1, 0)
        data += b"".join(struct.pack("<3f", *p) + attributes + struct.pack("<2B2f", 2, 5, .25, .75) for p in positions)
        data += struct.pack("<6f7I", 0, 0, 0, 1, 1, 0, 6, 2, 5, 2, 5, 2, 5)
        data += struct.pack("<II3H", 1, 3, 0, 1, 2)
        mesh = parse_mesh_geometry(data)
        self.assertEqual(mesh.vertex_stride, 66)
        self.assertEqual(mesh.groups[0].extra_words, (2, 5, 2, 5, 2, 5))
        self.assertEqual(mesh.groups[0].triangles, ((0, 1, 2),))
        vertex = next(mesh_vertex_attributes(data, mesh.groups[0]))
        self.assertEqual((vertex.normal, vertex.uv, vertex.tangent, vertex.bitangent),
                         ((0, 0, 1), (.25, .75), (1, 0, 0), (0, 1, 0)))
        self.assertEqual(vertex.influences, ((2, .25), (5, .75)))

    def test_vertex_color_precedes_uv_values(self):
        positions = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        header = struct.pack("<7I", 0x0600170D, 2, 1, 0x3100000C, 1, 0x30000152, 3)
        color = bytes.fromhex("cacebaff")
        vertices = b"".join(
            struct.pack("<6f", *pos, 0, 0, 1) + color + struct.pack("<8f", .25, .75, 1, 0, 0, 0, 1, 0)
            for pos in positions
        )
        data = header + vertices + struct.pack("<6f3I3H", 0, 0, 0, 1, 1, 0, 0, 1, 3, 0, 1, 2)
        mesh = parse_mesh_geometry(data)
        vertex = next(mesh_vertex_attributes(data, mesh.groups[0]))
        self.assertEqual((mesh.vertex_stride, vertex.color_bytes, vertex.uv), (60, color, (.25, .75)))
        self.assertEqual(vertex.influences, ())

    def test_mesh_can_mix_compact_and_tangent_groups(self):
        positions = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
        data = struct.pack("<6I", 0x06000045, 2, 2, 0x3100000C, 0x31000012, 2)
        for modifier, stride in ((0x30000112, 56), (0x112, 32)):
            data += struct.pack("<2I", modifier, 3)
            data += b"".join(struct.pack("<3f", *p) + bytes(stride - 12) for p in positions)
            data += struct.pack("<6fI", 0, 0, 0, 1, 1, 0, 0)
        data += struct.pack("<II3HI3H", 2, 3, 0, 1, 2, 3, 2, 1, 0)
        mesh = parse_mesh_geometry(data)
        self.assertIsNone(mesh.vertex_stride)
        self.assertEqual([g.vertex_stride for g in mesh.groups], [56, 32])
        self.assertEqual(mesh.groups[1].triangles, ((2, 1, 0),))
        self.assertIsNone(next(mesh_vertex_attributes(data, mesh.groups[1])).tangent)
