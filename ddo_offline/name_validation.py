"""Character name validation and chat filtering backed by the player's own DAT files.

Loads:
- `0x0E200000` (`graphics_records.parse_name_rules`) from `client_general.dat` for language
  character-name validation rules.
- `0x0EBADA55` (`graphics_records.parse_taboo_filter`) from `client_local_English.dat` for
  the client's chargen / chat taboo word lists (`vulgar_chargen.txt`, `vulgar_chat.txt`,
  `vulgar_all.txt`).

Falls back cleanly to standard ASCII DDO name rules when no client DAT folder is configured.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .dat_reader import TurbineDatArchive
from .graphics_records import (
    NameRules,
    TabooFilter,
    parse_name_rules,
    parse_taboo_filter,
)

MIN_NAME_LEN = 3
MAX_NAME_LEN = 16
_BASIC_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z'\- ]{1,14}[A-Za-z]$")


@dataclass(frozen=True)
class NameCheckResult:
    valid: bool
    reason: str = ""


class _TabooMatcher:
    """Fast glob-aware matcher matching DDO's 0x0EBADA55 `*` wildcard semantics."""

    def __init__(self, patterns: set[str]) -> None:
        exact: set[str] = set()
        prefixes: list[str] = []
        suffixes: list[str] = []
        substrings: list[str] = []
        for raw in patterns:
            p = raw.lower()
            if not p or p == "*":
                continue
            lead = p.startswith("*")
            trail = p.endswith("*")
            core = p.strip("*")
            if not core:
                continue
            if lead and trail:
                substrings.append(core)
            elif lead:
                suffixes.append(core)
            elif trail:
                prefixes.append(core)
            else:
                exact.add(core)
        self.exact = frozenset(exact)
        self.prefixes = tuple(prefixes)
        self.suffixes = tuple(suffixes)
        self.substrings = tuple(substrings)

    def matches(self, token: str) -> bool:
        low = token.lower()
        if low in self.exact:
            return True
        if any(low.startswith(p) for p in self.prefixes):
            return True
        if any(low.endswith(s) for s in self.suffixes):
            return True
        return any(sub in low for sub in self.substrings)


class NameValidator:
    """Validates character names and filters chat text using DDO's own DAT rule tables."""

    def __init__(
        self,
        name_rules: Optional[NameRules] = None,
        taboo_filter: Optional[TabooFilter] = None,
    ) -> None:
        self.name_rules = name_rules
        self.taboo_filter = taboo_filter
        self._chargen_matcher = _TabooMatcher(set())
        self._chat_matcher = _TabooMatcher(set())
        self._allowed_extra_chars: set[str] = {"'", "-"}

        if name_rules is not None and name_rules.sections:
            for rule in name_rules.sections[0].rules:
                for ch in rule.allowed_chars:
                    if ch not in ("\r", "\n"):
                        self._allowed_extra_chars.add(ch)

        if taboo_filter is not None:
            by_name = {sec_name.lower(): {w.lower() for w in words if w} for sec_name, words in taboo_filter.sections}
            all_words = by_name.get("vulgar_all.txt", set())
            self._chargen_matcher = _TabooMatcher(all_words | by_name.get("vulgar_chargen.txt", set()))
            self._chat_matcher = _TabooMatcher(all_words | by_name.get("vulgar_chat.txt", set()))

    @classmethod
    def from_ddo_dir(cls, ddo_dir: str | Path) -> "NameValidator":
        """Load 0x0E200000 and 0x0EBADA55 from a local DDO installation directory."""
        root = Path(ddo_dir)
        nr: Optional[NameRules] = None
        tf: Optional[TabooFilter] = None
        gen_path = root / "client_general.dat"
        loc_path = root / "client_local_English.dat"
        if gen_path.exists():
            try:
                with TurbineDatArchive(gen_path) as gen:
                    entry = gen.find_entry(0x0E200000)
                    if entry is not None:
                        nr = parse_name_rules(gen.read_entry_data(entry, decompress=True))
            except Exception:
                nr = None
        if loc_path.exists():
            try:
                with TurbineDatArchive(loc_path) as loc:
                    entry = loc.find_entry(0x0EBADA55)
                    if entry is not None:
                        tf = parse_taboo_filter(loc.read_entry_data(entry, decompress=True))
            except Exception:
                tf = None
        return cls(name_rules=nr, taboo_filter=tf)

    def validate_character_name(self, name: str) -> NameCheckResult:
        """Check length, allowed characters, and chargen taboo list."""
        cleaned = (name or "").strip()
        if len(cleaned) < MIN_NAME_LEN:
            return NameCheckResult(False, f"Name must be at least {MIN_NAME_LEN} characters.")
        if len(cleaned) > MAX_NAME_LEN:
            return NameCheckResult(False, f"Name must be at most {MAX_NAME_LEN} characters.")
        if not cleaned[0].isalpha():
            return NameCheckResult(False, "Name must start with a letter.")
        for ch in cleaned:
            if not (ch.isalpha() or ch in self._allowed_extra_chars):
                return NameCheckResult(False, f"Character {ch!r} is not allowed in character names.")
        for part in cleaned.split():
            if self._chargen_matcher.matches(part):
                return NameCheckResult(False, "Name contains a restricted word.")
        if self._chargen_matcher.matches(cleaned):
            return NameCheckResult(False, "Name contains a restricted word.")
        if not self.name_rules and not _BASIC_NAME_RE.match(cleaned):
            return NameCheckResult(False, "Name contains invalid formatting.")
        return NameCheckResult(True)

    def filter_chat_text(self, text: str) -> str:
        """Mask matching tokens from the chat taboo list with asterisks."""
        if not text:
            return text
        tokens = re.split(r"(\W+)", text)
        for i, tok in enumerate(tokens):
            if tok and tok.isalnum() and self._chat_matcher.matches(tok):
                tokens[i] = "*" * len(tok)
        return "".join(tokens)
