"""Unit tests for the GitHub auto-updater and zone catalog seed loader."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from ddo_offline.updater import apply_zip_update, load_install_meta
from ddo_offline.zone_importer import list_imported_zones, list_zone_portals, seed_zone_catalog_if_empty


class TestUpdaterAndSeed(unittest.TestCase):
    def test_seed_renames_legacy_collaborator_and_keeps_both_routes(self) -> None:
        import gzip
        from contextlib import closing

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "ddo_offline.db"
            source = Path(__file__).resolve().parents[1] / "data" / "zone_catalog.json.gz"
            payload = json.loads(gzip.decompress(source.read_bytes()))
            legacy = json.dumps(payload).replace("the_collaborator", "redemption")
            legacy_path = Path(td) / "legacy.json.gz"
            legacy_path.write_bytes(gzip.compress(legacy.encode()))
            seed_zone_catalog_if_empty(db_path=db_path, seed_path=legacy_path)
            seed_zone_catalog_if_empty(db_path=db_path, seed_path=source)
            with closing(sqlite3.connect(db_path)) as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM imported_zones WHERE slug = 'redemption'").fetchone())
                self.assertEqual(conn.execute(
                    "SELECT name FROM imported_zones WHERE slug = 'the_collaborator'"
                ).fetchone(), ("The Collaborator",))
                for route in (
                    ("the_wavecrest_tavern", "c2eab3b104002a03", "the_collaborator"),
                    ("the_collaborator", "2b24b3b104002a03", "the_wavecrest_tavern"),
                ):
                    self.assertIn(route, list_zone_portals(db_path))
                self.assertGreater(conn.execute(
                    "SELECT COUNT(*) FROM zone_spawns WHERE zone_slug = 'the_collaborator'"
                ).fetchone()[0], 0)
            self.assertEqual(seed_zone_catalog_if_empty(db_path=db_path, seed_path=source)["zones"], 0)

    def test_zone_catalog_seeds_clean_database(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "ddo_offline.db"
            res = seed_zone_catalog_if_empty(db_path=db_path)
            self.assertEqual(res["zones"], 23)
            self.assertEqual(res["portals"], 40)
            self.assertGreater(res["spawns"], 1000)

            zones = list_imported_zones(db_path=db_path)
            self.assertEqual(len(zones), 23)
            slugs = {z.slug for z in zones}
            for new in ("the_cannith_crystal", "stopping_the_sahuagin", "the_wavecrest_tavern", "the_collaborator", "korthos_island"):
                self.assertIn(new, slugs)
            portals = list_zone_portals(db_path=db_path)
            self.assertEqual(len(portals), 40)

            # Second call is a no-op unless force=True
            res2 = seed_zone_catalog_if_empty(db_path=db_path)
            self.assertEqual(res2["zones"], 0)

    def test_newer_catalog_adds_zones_to_an_existing_database(self) -> None:
        import gzip
        import json
        import sqlite3
        from contextlib import closing

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "ddo_offline.db"
            src = Path(__file__).resolve().parents[1] / "data" / "zone_catalog.json.gz"
            payload = json.loads(gzip.decompress(src.read_bytes()))
            old = dict(payload)
            old["imported_zones"] = [z for z in payload["imported_zones"] if z["slug"] != "the_collaborator"]
            old["zone_portals"] = [p for p in payload["zone_portals"] if "the_collaborator" not in (p["source_zone"], p["dest_zone"])]
            old_path = Path(td) / "old.json.gz"
            old_path.write_bytes(gzip.compress(json.dumps(old).encode()))
            seed_zone_catalog_if_empty(db_path=db_path, seed_path=old_path)
            # closing(): `with sqlite3.connect()` only commits; an open handle blocks cleanup on Windows
            with closing(sqlite3.connect(db_path)) as c, c:
                c.execute("UPDATE imported_zones SET name = 'kept' WHERE slug = 'the_grotto'")
            res = seed_zone_catalog_if_empty(db_path=db_path, seed_path=src)
            self.assertEqual(res["zones"], 1)
            self.assertEqual(res["portals"], 2)
            with closing(sqlite3.connect(db_path)) as c:
                self.assertEqual(c.execute("SELECT name FROM imported_zones WHERE slug='the_grotto'").fetchone()[0], "kept")

    def test_apply_zip_update_preserves_player_saves_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ddo_offline").mkdir(parents=True)
            (root / "ddo_offline" / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
            (root / "ddo_offline" / "obsolete_old.py").write_text("# old\n", encoding="utf-8")
            (root / "data").mkdir(parents=True)
            (root / "captures").mkdir(parents=True)
            (root / "captures" / "my_capture.jsonl").write_text("keep-me\n", encoding="utf-8")

            # Player custom config & saved character DB
            (root / "config.json").write_text(
                json.dumps({"ddo_install_dir": "D:/Games/DDO", "world_name": "My Eberron"}),
                encoding="utf-8",
            )
            db_path = root / "data" / "ddo_offline.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE offline_roster (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execute("INSERT INTO offline_roster (name) VALUES ('MySavedHero')")
            conn.commit()
            conn.close()

            # Build a fake GitHub zipball containing a new version + attempted overwrite of config/db
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                prefix = "ajtchess-code-ddo-offline-abc1234/"
                zf.writestr(prefix + "ddo_offline/__init__.py", '__version__ = "0.3.0"\n')
                zf.writestr(prefix + "ddo_offline/cli.py", "def main(): return 0\n")
                zf.writestr(prefix + "data/starter_weapons.json", '{"weapons": {}}\n')
                zf.writestr(prefix + "config.json", '{"ddo_install_dir": "SHOULD_NOT_OVERWRITE"}')
                zf.writestr(prefix + "data/ddo_offline.db", b"CORRUPT_IF_WRITTEN")
                zf.writestr(prefix + "README.md", "# Updated README\n")

            res = apply_zip_update(
                buf.getvalue(),
                app_root=root,
                remote_version="0.3.0",
                remote_commit="abc1234567890",
                repo="ajtchess-code/ddo-offline",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["version"], "0.3.0")
            self.assertEqual(res["commit_sha"], "abc1234567890")
            self.assertFalse((root / "ddo_offline" / "obsolete_old.py").exists())
            self.assertTrue((root / "ddo_offline" / "cli.py").is_file())
            self.assertIn("Updated README", (root / "README.md").read_text(encoding="utf-8"))

            # Verify player config, saves, and captures were NEVER touched!
            cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["ddo_install_dir"], "D:/Games/DDO")
            self.assertEqual((root / "captures" / "my_capture.jsonl").read_text(encoding="utf-8"), "keep-me\n")
            conn = sqlite3.connect(str(db_path))
            names = [r[0] for r in conn.execute("SELECT name FROM offline_roster").fetchall()]
            conn.close()
            self.assertEqual(names, ["MySavedHero"])

            meta = load_install_meta(root)
            self.assertEqual(meta["commit_sha"], "abc1234567890")

    def test_utf8_bom_config_and_meta_load_cleanly(self) -> None:
        from ddo_offline.config import OfflineConfig

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_p = root / "config.json"
            cfg_p.write_bytes(b'\xef\xbb\xbf{"world_name": "Test Eberron"}')
            cfg = OfflineConfig.load(cfg_p)
            self.assertEqual(cfg.world_name, "Test Eberron")

            meta_p = root / "data" / "install_meta.json"
            meta_p.parent.mkdir(parents=True)
            meta_p.write_bytes(b'\xef\xbb\xbf{"version": "0.2.1", "commit_sha": "deadbeef"}')
            meta = load_install_meta(root)
            self.assertEqual(meta["commit_sha"], "deadbeef")


if __name__ == "__main__":
    unittest.main()


class TestUpdateRollback(unittest.TestCase):
    def test_failed_copy_restores_previous_version(self) -> None:
        from unittest import mock

        import ddo_offline.updater as upd

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ddo_offline").mkdir()
            (root / "ddo_offline" / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
            (root / "ddo_offline" / "a.py").write_text("OLD_A\n", encoding="utf-8")
            (root / "ddo_offline" / "z.py").write_text("OLD_Z\n", encoding="utf-8")

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                pre = "owner-repo-sha/"
                zf.writestr(pre + "ddo_offline/__init__.py", '__version__ = "0.2.0"\n')
                zf.writestr(pre + "ddo_offline/a.py", "NEW_A\n")
                zf.writestr(pre + "ddo_offline/new_file.py", "NEW\n")
                zf.writestr(pre + "ddo_offline/z.py", "NEW_Z\n")

            real_copy = upd.shutil.copy2

            def flaky_copy(src, dst, *a, **kw):
                if Path(dst).name == "z.py" and "backup_" not in str(dst):
                    raise PermissionError("file is locked")
                return real_copy(src, dst, *a, **kw)

            with mock.patch.object(upd.shutil, "copy2", side_effect=flaky_copy):
                res = apply_zip_update(buf.getvalue(), app_root=root, remote_commit="sha")

            self.assertFalse(res["ok"])
            self.assertIn("previous version restored", res["error"])
            self.assertEqual((root / "ddo_offline" / "a.py").read_text(encoding="utf-8"), "OLD_A\n")
            self.assertEqual((root / "ddo_offline" / "z.py").read_text(encoding="utf-8"), "OLD_Z\n")
            self.assertIn("0.1.0", (root / "ddo_offline" / "__init__.py").read_text(encoding="utf-8"))
            self.assertFalse((root / "ddo_offline" / "new_file.py").exists())
            self.assertFalse((root / ".update_staging").exists())

    def test_corrupt_archive_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = apply_zip_update(b"not a zip", app_root=Path(td))
            self.assertFalse(res["ok"])
