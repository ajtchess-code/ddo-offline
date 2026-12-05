"""Reader for the client's node-graph scripts (0x07 effects/sound, 0x0c dialogue/logic).

Layout (December 2026, from the client's reflection and the data; see GAMELOGIC.md):

    graph   := u8 root count, node * count, u32 dependency count, u32 dependency DID * count
    node    := u8 type (enum 0x230000D7), own fields, parent-class fields, ScriptNode fields,
               then one or more port lists: u32 count, port * count
    ScriptNode fields := bundle DrivenProperties, bundle ScriptletDrivenProperties,
               u8 ScriptletParameters (0), u8 UseParentIntensity, f32 IntensityMultiplier,
               f32 IntensityMultiplierVariance, f32 Probability, string Comment, u32 node id
    bundle  := u8 version, varint count, (u32 field property, u32 driving property) * count
    port    := u8 port kind (1 plain, 2 game-callback value, 4 target, 0x1A response ...),
               the port class's fields and a u32 equal to the kind -- a node's generic ports
               (kind 1 on Conversation / GameCallback nodes) have neither --,
               then its targets: u8 count, node * count (the graph is stored as a tree)

Field types follow `script_schema` (reflection type) and the property definitions. Values inside
graphs use the template codecs except 64-bit bit fields (data type 22), which are stored as
u8 length + bytes. About 83% of the 21,524 dialogue/logic graphs parse completely; the rest use
port layouts not pinned down yet (switch transitions, some game-callback target ports).
"""

from __future__ import annotations

import struct
from typing import Any, Optional

from .weenie_reader import _decode_string_info, _read_varint
from .weenie_reader import decode_property_value as _template_value

NODE_PORTS = {
    "TimerScriptNode": ["TimerScriptPort"],
    "RandomScriptNode": ["RandomScriptPort"],
    "SequenceScriptNode": ["SequenceScriptPort"],
    "CollectionScriptNode": ["SequenceScriptPort"],
    "LabelScriptNode": ["SequenceScriptPort"],
    "SwitchScriptNode": ["PropertyCheckScriptPort", "SwitchScriptValuePort", "SwitchScriptTransitionPort"],
    "WhenScriptNode": ["WhenScriptNodePort", "PropertyCheckScriptPort", "PropertyCheckTransitionScriptPort"],
    "PropertyCheckScriptNode": ["PropertyCheckScriptPort", "PropertyCheckTransitionScriptPort"],
    "DistanceCheckScriptNode": ["DistanceCheckScriptPort"],
    "HeadingCheckScriptNode": ["HeadingCheckScriptPort"],
    "ScriptletScriptNode": ["ScriptletScriptPort"],
    "MoveToScriptNode": ["MoveToStateScriptPort"],
    "GameCallbackScriptNode": ["GameCallbackScriptPort", "GameCallbackTargetPort"],
    "ExecuteScriptNode": ["ExecuteScriptPort", "ExecuteTargetPort"],
    "ConversationScriptNode": ["ResponseScriptPort"],
    "ScalarBlendScriptNode": ["ScalarBlendPort"],
    "RunScriptNode": ["RunScriptResultPort", "RunScriptParameterPort"],
}
GENERIC_KIND1 = ("ConversationScriptNode", "GameCallbackScriptNode", "ExecuteScriptNode")


class Bad(Exception):
    pass


class _R:
    def __init__(self, b: bytes, p: int, defs: dict) -> None:
        self.b, self.p, self.defs = b, p, defs

    def u8(self) -> int:
        if self.p >= len(self.b):
            raise Bad("eof")
        self.p += 1
        return self.b[self.p - 1]

    def u32(self) -> int:
        if self.p + 4 > len(self.b):
            raise Bad("eof")
        self.p += 4
        return struct.unpack_from("<I", self.b, self.p - 4)[0]

    def f32(self) -> float:
        return struct.unpack("<f", struct.pack("<I", self.u32()))[0]

    WAVE_TYPES = {1: "None", 2: "Speed", 3: "Noise", 4: "Sine", 5: "Square", 6: "Bounce", 7: "Perlin",
                  8: "Fractal", 9: "FrameLoop", 10: "Keyframe"}

    def waveform(self) -> dict:
        """u32 wave type; type 1 (None) is just the base value, the others carry base, amplitude,
        phase, frequency and roughness, each followed by its velocity (10 floats)."""
        t = self.u32()
        if t <= 1:
            return {"type": self.WAVE_TYPES.get(t, t), "base": self.f32()}
        if t not in self.WAVE_TYPES:
            raise Bad("waveform type")
        names = ("base", "base_velocity", "amplitude", "amplitude_velocity", "phase", "phase_velocity",
                 "frequency", "frequency_velocity", "roughness", "roughness_velocity")
        w = {"type": self.WAVE_TYPES[t], **{n: self.f32() for n in names}}
        if t == 10:  # keyframed: time length, (time, value) pairs, looping flag
            w["time_length"] = self.u32()
            n = self.u32()
            if n > 256:
                raise Bad("keyframes")
            w["keyframes"] = [(self.f32(), self.f32()) for _ in range(n)]
            w["looping"] = self.u8()
        return w

    def f64(self) -> float:
        if self.p + 8 > len(self.b):
            raise Bad("eof")
        self.p += 8
        return struct.unpack_from("<d", self.b, self.p - 8)[0]

    def string(self) -> str:
        n, self.p = _read_varint(self.b, self.p)
        if self.p + n > len(self.b):
            raise Bad("string")
        self.p += n
        return self.b[self.p - n : self.p].decode("latin1")

    def string_info(self) -> Any:
        v, self.p = _decode_string_info(self.b, self.p)
        if v is None:
            raise Bad("StringInfo")
        return v

    def value(self, pid: int) -> Any:
        d = self.defs.get(pid)
        if d is None:
            raise Bad(f"property 0x{pid:x}")
        if d.data_type == 10:
            return self.waveform()
        if d.data_type == 13:  # time (cooldown timers, *_Time): an f64 in script graphs
            return self.f64()
        if d.data_type == 22:
            n = self.u8()
            self.p += n
            return int.from_bytes(self.b[self.p - n : self.p], "little")
        v, self.p = _template_value(self.b, self.p, d, self.defs)
        if self.p > len(self.b):
            raise Bad("eof")
        return v

    def typed(self) -> tuple[str, Any]:
        pid = self.u32()
        if pid == 0:  # no property: no value follows (GameCallback without a default)
            return ("", None)
        return self.defs[pid].name if pid in self.defs else hex(pid), self.value(pid)

    def collection(self, parameters: bool = False) -> dict:
        """u8 version, varint count, entries (u32 pid, u32 pid, value). Script parameters
        (`Parameters` fields, version 1) add a u32 between the two ids, and a second id of 0
        declares the parameter without a value."""
        ver = self.u8() if not parameters else (self.u8() and 1)
        n, self.p = _read_varint(self.b, self.p)
        out = {}
        for _ in range(n):
            a = self.u32()
            if parameters and ver == 1:
                self.u32()
            second = self.u32()
            name = self.defs[a].name if a in self.defs else hex(a)
            if parameters and ver == 1 and second == 0:  # parameter declared without a value
                out[name] = None
                continue
            if second != a:
                raise Bad("collection entry")
            out[name] = self.value(a)
        return out


def _field(r: _R, name: str, rtype: Optional[int], pid: Optional[int]) -> Any:
    if rtype in (1, 2, 4, 5, 13, 17, 20):
        return r.u32()
    if rtype == 3:
        return r.u8()
    if rtype == 10:
        return r.f32()
    if rtype == 12:
        return (r.f32(), r.f32(), r.f32())
    if rtype == 18:  # optional position: u8 present, then x, y, z
        return (r.f32(), r.f32(), r.f32()) if r.u8() else None
    if rtype == 14:
        return r.string()
    if rtype == 15:
        return r.string_info()
    if rtype == 16:
        return r.value(pid) if pid else None
    if rtype in (None, 0):
        if name in ("DefaultValue", "Value", "PropertyValue"):
            return r.typed()
        if name in ("Values", "ValueFrom", "ValueTo"):  # u8 count, typed values (While, Switch)
            return [r.typed() for _ in range(r.u8())]
        if name == "Names":  # u8 count, strings
            return [r.string() for _ in range(r.u8())]
        if name == "Scripts":  # u8 count, script DIDs (WhenRunning)
            return [r.u32() for _ in range(r.u8())]
        if name == "UNIQUEID":  # a 16-byte GUID (PlayerPhysics controllers)
            r.p += 16
            if r.p > len(r.b):
                raise Bad("eof")
            return r.b[r.p - 16 : r.p].hex()
        return r.collection(parameters=name == "Parameters")
    raise Bad(f"reflection type {rtype}")


BYTE_AFTER_ID = {"ParticleScriptNode"}
# fields missing from older saves of some node classes
OPTIONAL_FIELDS: dict[str, tuple] = {}
BEAM = 24  # distinct end offsets kept per step


def _uniq(paths: list) -> list:
    """Keep the first parse reaching each end offset: later ones only crowd the beam."""
    seen: set = set()
    out = []
    for q, v in paths:
        if q not in seen:
            seen.add(q)
            out.append((q, v))
    if len(out) > BEAM:
        # over the cap, keep the longest parses: a short one usually stopped inside a node
        out = sorted(out, key=lambda x: -x[0])[:BEAM]
    return out


class GraphReader:
    def __init__(self, schema: dict, defs: dict, node_types: dict[int, str]) -> None:
        self.schema, self.defs = schema, defs
        self.types = {k: v + "ScriptNode" for k, v in node_types.items() if v + "ScriptNode" in schema}

    def _fields(self, r: _R, cls: str, skip: tuple = ()) -> dict:
        vals: dict[str, Any] = {}
        c: Optional[str] = cls
        while c and c in self.schema:
            for name, rtype, pid in self.schema[c]["fields"]:
                if name in skip:
                    continue
                vals[name] = _field(r, name, rtype, pid)
            c = self.schema[c].get("parent")
        return vals

    TARGET_TYPES = {1: "Child", 2: "Link", 4: "Initiator", 5: "Property", 6: "This", 7: "Monitor", 8: "Filter",
                    9: "Random", 10: "Fit", 11: "Sequence", 12: "Combination", 13: "DistanceFit",
                    14: "ThePlayer", 15: "Parameter"}  # enum 0x230000D8

    def _target(self, r: _R, depth: int = 0) -> dict:
        """ScriptTarget: u8 type (enum 0x230000D8), the class's fields, u32 child count, children."""
        t = r.u8()
        cls = self.TARGET_TYPES.get(t)
        if cls is None or depth > 8:
            raise Bad("target type")
        fields = self._fields(r, cls + "ScriptTarget")
        n = r.u32()
        if n > 16:
            raise Bad("target children")
        return {"target": cls, "fields": fields, "children": [self._target(r, depth + 1) for _ in range(n)]}

    def _node_head(self, b: bytes, p: int, skip: tuple = ()) -> tuple[str, dict, dict, int]:
        r = _R(b, p, self.defs)
        cls = self.types.get(r.u8())
        if cls is None:
            raise Bad("node type")
        vals = self._fields(r, cls, skip)
        bundles = []
        for _ in range(2):
            r.u8()
            n, r.p = _read_varint(b, r.p)
            bundles.append([(r.u32(), r.u32()) for _ in range(n)])
        if r.u8():
            raise Bad("scriptlet parameters")
        r.u8()
        r.f32(), r.f32(), r.f32()
        comment = r.string()
        node_id = r.u32()
        return cls, vals, {"id": node_id, "comment": comment, "driven": bundles[0]}, r.p

    def parse(self, b: bytes) -> Optional[dict]:
        memo: dict = {}

        def nodes(p: int) -> list:
            if ("L", p) in memo:
                return memo[("L", p)]
            res: list = []
            if p < len(b):
                cur = [(p + 1, [])]
                for _ in range(b[p]):
                    cur = _uniq([(e, acc + [nd]) for q, acc in cur for e, nd in node(q)])[:BEAM]
                    if not cur:
                        break
                res = cur
            memo[("L", p)] = res
            return res

        def node(p: int) -> list:
            if ("N", p) in memo:
                return memo[("N", p)]
            heads = []
            for skip in ((), OPTIONAL_FIELDS.get(self.types.get(b[p]) if p < len(b) else None)):
                if skip is None:
                    continue
                try:
                    heads.append(self._node_head(b, p, skip))
                except (Bad, KeyError, struct.error, IndexError, ValueError, TypeError):
                    pass
            if not heads:
                memo[("N", p)] = []
                return []
            cls, vals, head, e = heads[0]
            done, frontier = [], [(h[3], []) for h in heads]
            if (BYTE_AFTER_ID is None or cls in BYTE_AFTER_ID) and e < len(b) and b[e] in (0, 1):
                frontier.append((e + 1, []))  # Particle nodes carry one more byte (0 or 1) after the id
            for li in range(5):
                nxt = []
                for q, ports in frontier:
                    if q + 4 > len(b):
                        continue
                    n = struct.unpack_from("<I", b, q)[0]
                    if n > 64:
                        continue
                    cur = [(q + 4, ports)]
                    for _ in range(n):
                        cur = _uniq([(e2, pp + [pt]) for q2, pp in cur for e2, pt in port(q2, cls)])[:BEAM]
                        if not cur:
                            break
                    nxt += cur
                frontier = _uniq(nxt)[:BEAM]
                if li >= 1:
                    done.append(frontier)
            res = [
                (q, dict(cls=cls, fields=vals, ports=pp, **head))
                for k in range(len(done))
                for q, pp in done[k]
            ][:12]
            # some nodes (Particle under a timed Animation port) end with one extra 00
            res += [(q + 1, nd) for q, nd in res if q < len(b) and b[q] == 0][:6]
            memo[("N", p)] = res
            return res

        def port(p: int, cls: str) -> list:
            if ("P", p, cls) in memo:
                return memo[("P", p, cls)]
            res: list = []
            if p < len(b):
                k = b[p]
                own = [] if (k == 1 and cls in GENERIC_KIND1) else list(NODE_PORTS.get(cls, []))
                if k == 0x1A:
                    own = ["ResponseScriptPort"]
                bodies = []
                if cls == "RunScriptNode" and k == 1 and p + 2 <= len(b):
                    # result port: u8 count, count x 13 bytes (result value, ..., the event run next)
                    n_res = b[p + 1]
                    end = p + 2 + 13 * n_res
                    if end <= len(b):
                        bodies.append((end, ("RunScriptResultPort", {"results": b[p + 2 : end].hex()})))
                if k == 1 and cls not in GENERIC_KIND1 and p + 9 <= len(b) and b[p + 5 : p + 9] == b"\x01\x00\x00\x00":
                    # timed / weighted / ordered port: one 4-byte value (f32 time or u32), then the kind
                    bodies.append((p + 9, ("ValuePort", {"value": b[p + 1 : p + 5].hex()})))
                if k == 1 and (cls in GENERIC_KIND1 or cls not in NODE_PORTS):
                    bodies.append((p + 1, ("ScriptPort", {})))
                for pc in own + [c for c in self.schema if c.endswith("Port") and c not in own]:
                    r = _R(b, p + 1, self.defs)
                    try:
                        if pc == "SwitchScriptValuePort":
                            v = {"Values": [r.typed() for _ in range(r.u8())]}
                            save = r.p
                            # three layouts: RampOut, Delay; Names (u8), Value (u32), Operator, ...;
                            # Names (u8), Value (u8 count + typed values), Operator, ...
                            for long_form in (0, 1, 2):
                                r.p = save
                                if long_form == 1:  # Names: u8 count + name ids, then a u32 value
                                    v["Names"] = [r.u32() for _ in range(r.u8())]
                                    v["Value"] = r.u32()
                                    v["Operator"] = r.u32()
                                elif long_form:  # Names (u8), Value (u8 count + typed values)
                                    v["Names"] = r.u8()
                                    v["Value"] = [r.typed() for _ in range(r.u8())]
                                    v["Operator"] = r.u32()
                                v["RampOut"], v["Delay"] = r.f32(), r.f32()
                                if r.p + 4 <= len(b) and struct.unpack_from("<I", b, r.p)[0] == k:
                                    break
                        else:
                            v = self._fields(r, pc)
                        if r.u32() != k:
                            continue
                        bodies.append((r.p, (pc, v)))
                    except (Bad, KeyError, struct.error, IndexError, ValueError, TypeError):
                        pass
                if k in (4, 0x13):
                    # target ports hold ScriptTargets, not nodes: kind 4 = Name, kind, u8 count,
                    # targets; kind 0x13 = u8 count, targets
                    for named in ((True, False) if k == 4 else (False,)):
                        r = _R(b, p + 1, self.defs)
                        try:
                            fields = {}
                            if named:  # game-callback / execute target ports carry a Name and the kind
                                fields["Name"] = r.u32()
                                if r.u32() != 4:
                                    raise Bad("kind")
                            tg = [self._target(r) for _ in range(r.u8())]
                            res.append((r.p, dict(kind=k, cls="TargetPort", fields=fields, targets=[], script_targets=tg)))
                        except (Bad, KeyError, struct.error, IndexError, ValueError, TypeError):
                            pass
                    if res:
                        memo[("P", p, cls)] = res
                        return res
                bodies.append((p + 1, ("ScriptPort", {})))
                for q, (pc, v) in bodies:
                    for e, targets in nodes(q):
                        res.append((e, dict(kind=k, cls=pc, fields=v, targets=targets)))
                        if e < len(b) and b[e] == 0:  # some ports end with an extra 00
                            res.append((e + 1, dict(kind=k, cls=pc, fields=v, targets=targets)))
                    if res:
                        break
                if not res or cls == "RunScriptNode":  # run-script ports may hold targets only
                    # ports of any kind can hold script targets instead of nodes (scalar blends,
                    # run-script results): u8 count, targets, then optionally u32 + u32 kind
                    r = _R(b, p + 1, self.defs)
                    try:
                        tg = [self._target(r) for _ in range(r.u8())]
                        base_p = r.p
                        for tail in (8, 4, 0):
                            q = base_p + tail
                            if tail and (q > len(b) or struct.unpack_from("<I", b, q - 4)[0] != k):
                                continue
                            res.append((q, dict(kind=k, cls="TargetPort", fields={}, targets=[], script_targets=tg)))
                    except (Bad, KeyError, struct.error, IndexError, ValueError, TypeError):
                        pass
            if not res and p > self._fail[0]:
                self._fail = (p, cls)
            memo[("P", p, cls)] = res
            return res

        self._fail = (-1, "")
        self._debug = (nodes, node, port)
        for e, roots in nodes(0):
            if e + 4 <= len(b):
                n = struct.unpack_from("<I", b, e)[0]
                if e + 4 + 4 * n == len(b):
                    return {"roots": roots, "dependencies": list(struct.unpack_from(f"<{n}I", b, e + 4))}
        return None


def _parse_v4_table(b: bytes) -> Optional[dict]:
    """Version 4: no graphs, a property table. u8 include count + DIDs, u32 0, u8 flag,
    u8 count, then (u32 property, u32 n, n x u32 value) -- values are template or script DIDs."""
    try:
        p = 4
        ni = b[p]
        includes = list(struct.unpack_from(f"<{ni}I", b, p + 1))
        p += 1 + 4 * ni + 4
        flag = b[p]
        n = b[p + 1]
        p += 2
        props = {}
        for _ in range(n):
            pid, cnt = struct.unpack_from("<II", b, p)
            p += 8
            props[pid] = list(struct.unpack_from(f"<{cnt}I", b, p))
            p += 4 * cnt
        if p != len(b):
            return None
        return {"includes": includes, "entries": [], "flag": flag, "properties": props, "dependencies": []}
    except (IndexError, struct.error):
        return None


def parse_script_table(reader: GraphReader, b: bytes) -> Optional[dict]:
    """0x07 script table: u32 version (1 or 2), u8 include count, included table DIDs, packed entry
    count, a packed key, entries (u32 event property, node list), trailing tables, then the
    dependency list (u32 count + DIDs) at the end. Returns None when it doesn't read cleanly."""
    if len(b) >= 4 and struct.unpack_from("<I", b, 0)[0] == 4:
        return _parse_v4_table(b)
    if len(b) < 6 or struct.unpack_from("<I", b, 0)[0] not in (1, 2):
        return None
    reader.parse(b)  # primes the memoised node reader for this buffer
    nodes = reader._debug[0]
    p = 4
    ni = b[p]
    p += 1
    if p + 4 * ni > len(b):
        return None
    includes = list(struct.unpack_from(f"<{ni}I", b, p))
    p += 4 * ni
    n, p = _read_varint(b, p)
    # The key is one varint read before the first entry; later entries are event + node list.
    key, p = _read_varint(b, p) if p < len(b) else (0, p)
    states: list[tuple[int, list]] = [(p, [])]
    for _ in range(n):
        nxt = []
        for q, acc in states:
            if q + 4 > len(b):
                continue
            event = struct.unpack_from("<I", b, q)[0]
            q2 = q + 4
            found = nodes(q2) if q2 < len(b) else [(q2, [])]
            for e, roots in found:
                nxt.append((e, acc + [{"key": key, "event": event, "roots": roots}]))
        states = _uniq(nxt)
        if not states:
            return None
    for q, entries in states:
        if q == len(b):  # nothing after the entries: no trailing tables, no dependencies
            return {"includes": includes, "entries": entries, "dependencies": []}
        for k in range(200):
            t = len(b) - 4 - 4 * k
            if t < q:
                break
            if struct.unpack_from("<I", b, t)[0] == k:
                return {"includes": includes, "entries": entries, "dependencies": list(struct.unpack_from(f"<{k}I", b, t + 4))}
    return None


def conversation_lines(graph: dict, resolve) -> list[tuple[int, str, str]]:
    """(depth, 'npc' | 'player', text) for every Conversation node and response port, in tree
    order. `resolve(stringinfo)` turns a StringInfo into text."""
    out: list[tuple[int, str, str]] = []

    def walk(nd: dict, depth: int) -> None:
        if nd["cls"] == "ConversationScriptNode":
            out.append((depth, "npc", resolve(nd["fields"].get("DialogText"))))
        for pt in nd["ports"]:
            if pt["cls"] == "ResponseScriptPort":
                out.append((depth + 1, "player", resolve(pt["fields"].get("ResponseText"))))
            for t in pt["targets"]:
                walk(t, depth + 2 if pt["cls"] == "ResponseScriptPort" else depth + 1)

    for root in graph["roots"]:
        walk(root, 0)
    return out
