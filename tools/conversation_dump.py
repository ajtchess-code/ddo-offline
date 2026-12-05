"""Print the conversations stored in the client's dialogue graphs (0x0c records).

    python tools/conversation_dump.py "C:/.../Dungeons & Dragons Online" [0x0c00215e ...]

Without ids it lists every 0x0c graph that holds NPC lines. Reads the player's own files
(client_gamelogic.dat, client_general.dat, client_local_English.dat, x64/dndclient64.exe);
output stays on your machine.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.setrecursionlimit(20000)

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.enum_reader import iter_enum_entries  # noqa: E402
from ddo_offline.property_schema import MASTER_PROPERTY_LIST_DID, parse_property_definitions_bytes  # noqa: E402
from ddo_offline.script_graphs import GraphReader, conversation_lines  # noqa: E402
from ddo_offline.script_schema import extract_schema  # noqa: E402
from ddo_offline.starter_weapons import _LocalStrings  # noqa: E402

NODE_TYPE_ENUM = 0x230000D7


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("ids", nargs="*", type=lambda s: int(s, 16))
    args = ap.parse_args()

    schema = extract_schema(args.ddo_dir / "x64" / "dndclient64.exe")
    node_types = {v: n for e, v, n in iter_enum_entries(args.ddo_dir / "client_general.dat") if e == NODE_TYPE_ENUM}
    with TurbineDatArchive(args.ddo_dir / "client_gamelogic.dat") as logic, _LocalStrings(
        args.ddo_dir / "client_local_English.dat"
    ) as strings:
        defs = parse_property_definitions_bytes(logic.read_entry_data(logic.find_entry(MASTER_PROPERTY_LIST_DID)))
        reader = GraphReader(schema, defs, node_types)

        def text(si) -> str:
            if not isinstance(si, dict):
                return str(si)
            return strings.resolve(int(si["table_did"], 16), int(si["token_id"], 16)) or "?"

        ids = args.ids or [e.did for e in logic.iter_entries() if (e.did >> 24) == 0x0C]
        for did in ids:
            entry = logic.find_entry(did)
            if entry is None:
                continue
            data = logic.read_entry_data(entry)
            if b"\x34\xba\x04\x00\x00" not in data and not args.ids:
                continue
            try:
                graph = reader.parse(data)
            except RecursionError:
                graph = None
            if graph is None:
                print(f"0x{did:08x}: not readable yet")
                continue
            lines = conversation_lines(graph, text)
            if not lines:
                continue
            print(f"0x{did:08x}:")
            for depth, who, line in lines:
                print("  " * (depth + 1) + f"{who}: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
