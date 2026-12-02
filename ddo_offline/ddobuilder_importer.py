"""Importer for Maetrim/DDOBuilderV2 external XML game data files.

DDOBuilderV2 stores feats, spells, classes, races, items, enhancements, and
destinies as structured XML files (e.g., under `DataFiles/`). This importer
walks a DDOBuilderV2 directory, normalizes each definition into clean JSON
attributes, and stores them in the local SQLite rules database.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .rules_db import OfflineRulesDB

# Mapping of known DDOBuilderV2 XML element tags -> normalized DB category
TAG_CATEGORY_MAP = {
    "feat": "feat",
    "spell": "spell",
    "item": "item",
    "race": "race",
    "class": "class",
    "enhancementtree": "enhancement_tree",
    "enhancementtreeitem": "enhancement",
    "setbonus": "set_bonus",
    "augment": "augment",
    "filigree": "filigree",
    "skill": "skill",
    "quest": "quest",
    "patron": "patron",
    "challenge": "challenge",
    "stance": "stance",
}

SUPPORTED_EXTENSIONS = {".xml", ".item", ".feat", ".spell", ".race", ".class", ".tree"}


@dataclass
class ImportReport:
    files_scanned: int = 0
    files_failed: int = 0
    entities_imported: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _element_to_dict(elem: ET.Element) -> dict[str, Any]:
    """Convert an XML element's immediate children and attributes into a compact dict."""
    out: dict[str, Any] = {}
    if elem.attrib:
        out["_attrib"] = dict(elem.attrib)
    for child in elem:
        tag = child.tag.split("}", 1)[-1]
        if len(child) == 0:
            val: Any = (child.text or "").strip()
        else:
            val = _element_to_dict(child)
        if tag in out:
            if not isinstance(out[tag], list):
                out[tag] = [out[tag]]
            out[tag].append(val)
        else:
            out[tag] = val
    return out


def _extract_name(elem: ET.Element) -> str:
    for tag in ("Name", "name", "Title"):
        child = elem.find(tag)
        if child is not None and child.text and child.text.strip():
            return child.text.strip()
    return (elem.attrib.get("Name") or elem.attrib.get("name") or "").strip()


def _extract_description(elem: ET.Element) -> str:
    for tag in ("Description", "description", "ShortDescription"):
        child = elem.find(tag)
        if child is not None and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _iter_entity_elements(root: ET.Element) -> list[tuple[str, ET.Element]]:
    """Extract normalized (category, element) pairs from a DDOBuilderV2 XML root."""
    results: list[tuple[str, ET.Element]] = []
    root_tag = root.tag.split("}", 1)[-1].lower()
    if root_tag in TAG_CATEGORY_MAP:
        results.append((TAG_CATEGORY_MAP[root_tag], root))
        # Also harvest nested EnhancementTreeItem definitions inside a tree
        if root_tag == "enhancementtree":
            for child in root.iter():
                ctag = child.tag.split("}", 1)[-1].lower()
                if ctag == "enhancementtreeitem":
                    results.append(("enhancement", child))
        return results

    # Container files like <Feats><Feat>...</Feat></Feats> or <Spells><Spell>...
    for child in root:
        ctag = child.tag.split("}", 1)[-1].lower()
        if ctag in TAG_CATEGORY_MAP:
            results.append((TAG_CATEGORY_MAP[ctag], child))
            if ctag == "enhancementtree":
                for sub in child.iter():
                    if sub.tag.split("}", 1)[-1].lower() == "enhancementtreeitem":
                        results.append(("enhancement", sub))
    return results


def import_ddobuilder_directory(
    source_dir: str | Path,
    db: OfflineRulesDB,
) -> ImportReport:
    """Walk `source_dir` (e.g., DDOBuilderV2/DataFiles) and import XML definitions."""
    root_path = Path(source_dir)
    if not root_path.exists():
        raise FileNotFoundError(f"DDOBuilderV2 data directory not found: {root_path}")

    report = ImportReport()

    for path in sorted(root_path.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        report.files_scanned += 1
        try:
            tree = ET.parse(path)
            xml_root = tree.getroot()
        except ET.ParseError as exc:
            report.files_failed += 1
            report.errors.append(f"{path.name}: {exc}")
            continue

        rel_source = str(path.relative_to(root_path))
        for category, elem in _iter_entity_elements(xml_root):
            name = _extract_name(elem)
            if not name:
                continue
            description = _extract_description(elem)
            attrs = _element_to_dict(elem)
            db.upsert_entity(
                category=category,
                name=name,
                source_file=rel_source,
                description=description,
                attributes=attrs,
            )
            report.entities_imported += 1
            report.by_category[category] = report.by_category.get(category, 0) + 1

    db.commit()
    return report
