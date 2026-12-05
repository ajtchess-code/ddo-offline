"""Enhancements and action points, from the game's own data.

What the client data says (client_gamelogic.dat):

- Every enhancement rank is a feat template (0x79xxxxxx, `Feat_Category` 8) with a name,
  `Benefit_Cost` (action points), a level requirement, and `Feat_AcquisitionCounter`: the name of a
  character property such as `Enh_Dwarf_StalwartDefender_1`. There are 6,495 of those counter
  properties, one per enhancement rank; owning the rank is that property on the character.
- Action points are character properties too: `Advancement_TotalActionPoints`,
  `Advancement_ActionPointsSpent` (and the `Bonus...` pair for racial points).
- Each tree is a 0x70 record listing its cells: (enhancement, cell location) pairs.

What isn't known yet is which request the enhancement window sends and exactly what the live server
answers. Until a capture shows it, the server answers any client request that names an enhancement
by granting that rank the way the data describes, and logs it (`[ENH]`), so a test session shows the
request and whether the window accepts the answer.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

AP_PER_LEVEL = 4  # heroic levels: 4 action points per character level


@dataclass(frozen=True)
class Enhancement:
    did: int
    name: str
    counter: str  # character property owning this rank, e.g. Enh_Dwarf_StalwartDefender_1
    counter_id: int
    cost: int
    level_required: int

    @property
    def rank(self) -> int:
        m = re.search(r"_(\d+)$", self.counter)
        return int(m.group(1)) if m else 1


_STRINGS = None


def _name_of(props: dict) -> str:
    """The rank's display name from client_local_English.dat (next to client_gamelogic.dat)."""
    global _STRINGS
    si = props.get("Action@Action.m_siName")
    if not isinstance(si, dict):
        return ""
    try:
        from . import templates
        from .starter_weapons import _LocalStrings

        if _STRINGS is None:
            reader = templates._READER
            if reader is None:
                return ""
            _STRINGS = _LocalStrings(reader.path.parent / "client_local_English.dat").__enter__()
        text = _STRINGS.resolve(int(si["table_did"], 16), int(si["token_id"], 16))
        return re.sub(r"\[[^\]]*\]", "", text or "").strip()
    except Exception:
        return ""


@lru_cache(maxsize=4096)
def enhancement_for(did: int) -> Optional[Enhancement]:
    """The enhancement rank whose template is `did` (a 0x70 id), if it is one."""
    if did >> 24 != 0x70:
        return None
    from .templates import property_definitions, template_properties

    props = template_properties(did)
    if not props:
        return None
    if str(props.get("Feat_Category", "")).lower() not in ("0x00000008", "8"):
        return None
    counter = props.get("Feat_AcquisitionCounter")
    if not isinstance(counter, str) or not counter.startswith("Enh_"):
        return None
    defs = property_definitions()
    counter_id = next((pid for pid, d in defs.items() if d.name == counter), 0)
    if not counter_id:
        return None
    return Enhancement(
        did=did,
        name=_name_of(props) or counter,
        counter=counter,
        counter_id=counter_id,
        cost=int(props.get("Benefit_Cost") or 1),
        level_required=int(props.get("Feat_Prerequisite_Required_CharacterLevel") or 0),
    )


def enhancements_in(payload: bytes) -> list[Enhancement]:
    """Enhancement ranks named anywhere in a request payload (4-byte 0x70 ids)."""
    out: list[Enhancement] = []
    seen: set[int] = set()
    for k in range(0, max(0, len(payload) - 3)):
        if payload[k + 3] != 0x70:
            continue
        did = struct.unpack_from("<I", payload, k)[0]
        if did in seen:
            continue
        seen.add(did)
        enh = enhancement_for(did)
        if enh is not None:
            out.append(enh)
    return out


@lru_cache(maxsize=256)
def property_id(name: str) -> int:
    from .templates import property_definitions

    return next((pid for pid, d in property_definitions().items() if d.name == name), 0)


def total_action_points(level: int) -> int:
    return AP_PER_LEVEL * max(1, min(int(level), 20))
