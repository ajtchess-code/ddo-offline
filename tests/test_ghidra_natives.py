import json

from tools.ghidra_natives import parse_antigravity_export, parse_export


def test_antigravity_import_keeps_only_supported_return_counts():
    report = {
        "nid_to_addr": {"0x10001": "0x1000", "0x10002": "2000", "0x10003": "0x1000",
                        "0x10004": "0x3000", "0x10005": "0x4000", "0x10006": "0x5000"},
        "stub_decomp": {
            "1000": "*result = CONCAT44(2,value);\n*param_1 = *param_1 + 8;",
            "0x2000": "*result = CONCAT44(0x82,value);\n*param_1 = *param_1 + 0x10;",
            "0x3000": "return 0;",
            "0x4000": "*param_1 = *param_1 + 8;\n*param_1 = *param_1 + 0x10;",
        },
    }
    signatures, unresolved = parse_antigravity_export(json.dumps(report))

    assert signatures == {
        0x10001: {"cells": 1, "type": "int", "address": "0x1000"},
        0x10002: {"cells": 2, "type": "int64", "address": "0x2000"},
        0x10003: {"cells": 1, "type": "int", "address": "0x1000"},
    }
    assert unresolved == 3


def test_named_exports_keep_existing_void_and_return_behavior():
    signatures = parse_export(
        "// ==== native_0001_0001 @ 140001000\nreturn 0;\n"
        "// ==== native_0001_0002 @ 140002000\n*result = CONCAT44(3,y);\n*param_1 = *param_1 + 8;\n"
    )
    assert signatures == {
        0x10001: {"cells": 0, "type": None, "address": "140001000"},
        0x10002: {"cells": 1, "type": "float", "address": "140002000"},
    }
