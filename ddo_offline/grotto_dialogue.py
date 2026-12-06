"""Cellimas's dialogue tokens and choice edges from the December 6 live Grotto capture."""

from .dialogue_builder import Option, build_show_dialogue_body

TABLE = 0x25007FFC
NAME = (0x0DA44875, 0x25007E48)
READY = 0x0E5BEBB2
BACK = 0x0A71F783
SAHUAGIN = 0x09B56933

# (NPC line, [(choice value, label token, next node)]). Closing replies use dialog 7.
# "advance" starts the adventure. "close" leaves the conversation available to reopen.
INTRO = {
    "identify": (0x0E5E4B6F, (
        (0, 0x0EE46A51, "questions"), (1, 0x0EE46A52, "questions"),
        (-1, 0x05F8D0DE, "close"),
    )),
    "questions": (0x06170EB2, (
        (0, 0x06348883, "mission"), (1, 0x0AC57043, "jeets"), (2, 0x0774C143, "talbron"),
        (-1, 0x00EE5BE5, "advance"),
    )),
    "mission": (0x00EE6342, (
        (0, SAHUAGIN, "sahuagin"), (1, 0x08A631B3, "employer"), (2, BACK, "questions"),
        (-1, READY, "advance"),
    )),
    "jeets": (0x0E62AC53, ((0, BACK, "questions"), (-1, READY, "advance"))),
    "talbron": (0x0872773E, ((0, SAHUAGIN, "sahuagin"), (1, BACK, "questions"), (-1, READY, "advance"))),
    "sahuagin": (0x06F59B4E, ((0, BACK, "questions"), (-1, READY, "advance"))),
    "employer": (0x057D8A62, ((0, BACK, "questions"), (-1, READY, "advance"))),
    "farewell": (0x0C4E7C55, ((-1, 0x0EA84571, "blessing"),)),
    "blessing": (0x0E7C5712, ((-1, 0x084579F2, "reward"),)),
}


def body_for(npc_iid: bytes, node: str, serial: int) -> bytes:
    line, edges = INTRO[node]
    options = [
        Option(label, 0x250002F9 if target == "close" else TABLE, value, closes=value == -1)
        for value, label, target in edges
    ]
    first_id = 0x00610000 + serial * 64
    return build_show_dialogue_body(npc_iid, NAME, (line, TABLE), options, ids=iter(range(first_id, first_id + 64)))
