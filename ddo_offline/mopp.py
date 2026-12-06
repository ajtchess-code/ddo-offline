"""Inspect root cuts and verify triangle terminals in DDO mesh MOPP payloads."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class RootCut:
    axis: str
    lower: int
    upper: int

    def mesh_interval(self, origin: tuple[float, float, float], scale: float) -> tuple[float, float]:
        """Convert root cut coordinates to the mesh's coordinate system."""
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError("MOPP scale must be positive and finite")
        axis_origin = origin["XYZ".index(self.axis)]
        step = 65536.0 / scale
        return axis_origin + self.lower * step, axis_origin + self.upper * step


def read_root_cuts(code: bytes) -> tuple[tuple[RootCut, ...], int]:
    """Read consecutive axis double cuts and return the next instruction offset."""
    cuts = []
    offset = 0
    while offset < len(code) and 0x26 <= code[offset] <= 0x28:
        if offset + 3 > len(code):
            raise ValueError("Truncated MOPP root cut")
        opcode, lower, upper = code[offset:offset + 3]
        cuts.append(RootCut("XYZ"[opcode - 0x26], lower, upper))
        offset += 3
    return tuple(cuts), offset


def verified_triangle_terminals(
    code: bytes, face_count: int, *, group_face_counts: tuple[int, ...] = (),
    require_complete: bool = True,
) -> tuple[int, ...] | None:
    """Return triangle indices when the reachable leaves agree with the face table.

    A terminal may index the welded face table directly or use a section
    group ordinal in its upper bits and a 20-bit group-local triangle index.
    Grouped keys require independent render-group face counts.
    By default every face must appear. With require_complete=False, verify only
    the reachable terminal references and allow holes in the face table.
    """
    if face_count <= 0:
        return None
    terminals = _walk_terminals(code)
    if not terminals:
        return None
    ordered = tuple(sorted(terminals))
    grouped = ordered[-1] >= 1 << 20
    if not grouped:
        if ordered[-1] >= face_count or (require_complete and len(ordered) != face_count):
            return None
        return ordered
    if not group_face_counts or (require_complete and (sum(group_face_counts) != face_count
                                                       or len(ordered) != face_count)):
        return None
    for key in ordered:
        group, face = key >> 20, key & 0xFFFFF
        if group >= len(group_face_counts) or face >= group_face_counts[group]:
            return None
    return ordered


def _walk_terminals(code: bytes, *, trace: bool = False) -> dict[int, tuple[tuple[int, int], ...]] | None:
    """Walk reachable terminals and optionally retain the splits on each path."""
    pending = [(0, 0, ())]
    visited = set()
    terminals = {}
    while pending:
        offset, base, path = pending.pop()
        if (offset, base) in visited:
            continue
        visited.add((offset, base))
        if offset >= len(code) or len(visited) > len(code):
            return None
        opcode = code[offset]
        if opcode == 0:
            continue
        if 0x30 <= opcode <= 0x53:
            size = max(0, opcode - 0x4F)
            end = offset + 1 + size
            if end > len(code):
                return None
            index = int.from_bytes(code[offset + 1:end], "big") if size else opcode - 0x30
            terminal = base + index
            if terminal in terminals:
                return None
            terminals[terminal] = path
            continue
        if 1 <= opcode <= 4 or 0x26 <= opcode <= 0x28:
            pending.append((offset + (4 if opcode <= 4 else 3), base, path))
            continue
        if 5 <= opcode <= 0x0B:
            size = opcode - 4 if opcode <= 8 else (1, 2, 4)[opcode - 9]
            end = offset + 1 + size
            if end > len(code):
                return None
            operand = int.from_bytes(code[offset + 1:end], "big")
            pending.append((end + operand, base, path) if opcode <= 8 else (end, base + operand, path))
            continue
        if 0x10 <= opcode <= 0x1C or 0x20 <= opcode <= 0x22:
            end = offset + (4 if opcode <= 0x1C else 3)
            if end > len(code):
                return None
            branches = (end, end + code[end - 1])
        elif 0x23 <= opcode <= 0x25:
            end = offset + 7
            if end > len(code):
                return None
            branches = tuple(end + int.from_bytes(code[i:i + 2], "big")
                             for i in (offset + 3, offset + 5))
        else:
            return None
        pending.extend(
            (target, base, path + ((offset, branch),) if trace else path)
            for branch, target in enumerate(branches)
        )
    return terminals


def terminal_pair_splits(code: bytes, face_count: int) -> tuple[tuple[int, int], ...] | None:
    """Return the first separating opcode and even terminal's branch for each pair."""
    if face_count <= 0 or face_count % 2:
        return None
    paths = _walk_terminals(code, trace=True)
    if paths is None or paths.keys() != set(range(face_count)):
        return None
    splits = []
    for even in range(0, face_count, 2):
        for left, right in zip(paths[even], paths[even + 1]):
            if left != right:
                if left[0] != right[0]:
                    return None
                splits.append((code[left[0]], left[1]))
                break
        else:
            return None
    return tuple(splits)
