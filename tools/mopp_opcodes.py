"""Extract the Havok MOPP opcode names from a local DDO executable."""

import argparse
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddo_offline.script_schema import _PE  # noqa: E402


def opcode_table(pe: _PE, descriptor: int) -> dict[int, str]:
    """Read the Win64 Havok reflection enum descriptor and its item table."""
    name, items, count = struct.unpack("<QQI", pe.read(descriptor, 20))
    if pe.cstr(name) != "hkpMoppCommands" or not 0 < count <= 256:
        raise ValueError("Expected an hkpMoppCommands enum descriptor")
    raw = pe.read(items, 16 * count)
    if len(raw) != 16 * count:
        raise ValueError("Truncated enum item table")
    result = {}
    for opcode, name_ptr in struct.iter_unpack("<I4xQ", raw):
        name = pe.cstr(name_ptr)
        if opcode > 255 or opcode in result or not name.startswith("HK_MOPP_"):
            raise ValueError("Invalid MOPP enum item")
        result[opcode] = name
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("descriptor", type=lambda value: int(value, 16))
    args = parser.parse_args()
    table = opcode_table(_PE(args.exe.read_bytes()), args.descriptor)
    print(json.dumps({f"0x{code:02X}": name for code, name in sorted(table.items())}, indent=2))


if __name__ == "__main__":
    main()
