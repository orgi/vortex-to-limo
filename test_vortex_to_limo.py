"""Tests for vortex_to_limo.py — path discovery, state readers, mod extraction."""

import json
from pathlib import Path

import pytest

import vortex_to_limo as vtl


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_vortex_prefix(tmp_path: Path, *, prefix_style: str = "pfx") -> Path:
    """Create a fake Wine/Proton prefix with an empty Vortex AppData dir.

    Returns the Vortex AppData directory.
    """
    if prefix_style == "pfx":
        vortex_dir = (
            tmp_path / "pfx" / "drive_c" / "users" / "steamuser"
            / "AppData" / "Roaming" / "Vortex"
        )
    else:
        vortex_dir = (
            tmp_path / "drive_c" / "users" / "testuser"
            / "AppData" / "Roaming" / "Vortex"
        )
    vortex_dir.mkdir(parents=True)
    return vortex_dir


SAMPLE_STATE = {
    "persistent": {
        "mods": {
            "skyrimse": {
                "mod-001": {
                    "attributes": {
                        "name": "SkyUI",
                        "version": "5.2",
                        "modId": 3863,
                        "fileId": 1000,
                        "source": "nexus",
                    },
                    "installationPath": "SkyUI-5.2",
                    "state": "installed",
                    "rules": [],
                },
                "mod-002": {
                    "attributes": {
                        "name": "USSEP",
                        "version": "4.3.0",
                        "modId": 266,
                        "fileId": 2000,
                        "source": "nexus",
                    },
                    "installationPath": "USSEP-4.3.0",
                    "state": "installed",
                    "rules": [],
                },
            },
        },
        "profiles": {
            "prof-1": {
                "gameId": "skyrimse",
                "name": "My Profile",
                "modState": {
                    "mod-001": {"enabled": True},
                    "mod-002": {"enabled": False},
                },
            },
        },
        "downloads": {
            "files": {
                "dl-1": {
                    "localPath": "SkyUI-5.2.7z",
                    "modInfo": {
                        "nexus": {"ids": {"modId": 3863, "fileId": 1000}},
                    },
                },
            },
        },
        "loadOrder": {
            "skyrimse": [
                {"name": "SkyUI_SE.esp", "enabled": True, "loadOrder": 0},
            ],
        },
    },
}


# ---------------------------------------------------------------------------
# _deep_set
# ---------------------------------------------------------------------------


class TestDeepSet:
    def test_simple(self):
        d: dict = {}
        vtl._deep_set(d, ["a", "b", "c"], 42)
        assert d == {"a": {"b": {"c": 42}}}

    def test_merge(self):
        d: dict = {"a": {"x": 1}}
        vtl._deep_set(d, ["a", "y"], 2)
        assert d == {"a": {"x": 1, "y": 2}}

    def test_empty_keys(self):
        d: dict = {}
        vtl._deep_set(d, [], "nothing")
        assert d == {}

    def test_single_key(self):
        d: dict = {}
        vtl._deep_set(d, ["only"], "value")
        assert d == {"only": "value"}





# ---------------------------------------------------------------------------
# _search_prefix_for_vortex
# ---------------------------------------------------------------------------


class TestSearchPrefixForVortex:
    def test_finds_pfx_style(self, tmp_path):
        vortex_dir = _make_vortex_prefix(tmp_path, prefix_style="pfx")
        results: list = []
        vtl._search_prefix_for_vortex(tmp_path, results)
        assert vortex_dir in results

    def test_finds_plain_wine_style(self, tmp_path):
        vortex_dir = _make_vortex_prefix(tmp_path, prefix_style="plain")
        results: list = []
        vtl._search_prefix_for_vortex(tmp_path, results)
        assert vortex_dir in results

    def test_no_match(self, tmp_path):
        (tmp_path / "something_else").mkdir()
        results: list = []
        vtl._search_prefix_for_vortex(tmp_path, results)
        assert results == []

    def test_no_duplicates(self, tmp_path):
        vortex_dir = _make_vortex_prefix(tmp_path, prefix_style="pfx")
        results: list = [vortex_dir]
        vtl._search_prefix_for_vortex(tmp_path, results)
        assert len(results) == 1


# ---------------------------------------------------------------------------
# _bounded_search
# ---------------------------------------------------------------------------


class TestBoundedSearch:
    def test_finds_nested_target(self, tmp_path):
        target = tmp_path / "a" / "b" / "AppData" / "Roaming" / "Vortex"
        target.mkdir(parents=True)
        results: list = []
        vtl._bounded_search(tmp_path, "AppData/Roaming/Vortex", results, max_depth=5)
        assert target in results

    def test_respects_depth_limit(self, tmp_path):
        # Create target at depth 5 but limit to 2
        target = tmp_path / "a" / "b" / "c" / "d" / "AppData" / "Roaming" / "Vortex"
        target.mkdir(parents=True)
        results: list = []
        vtl._bounded_search(tmp_path, "AppData/Roaming/Vortex", results, max_depth=2)
        assert results == []

    def test_skips_symlinks(self, tmp_path):
        real = tmp_path / "real" / "AppData" / "Roaming" / "Vortex"
        real.mkdir(parents=True)
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real")
        results: list = []
        vtl._bounded_search(tmp_path, "AppData/Roaming/Vortex", results, max_depth=5)
        # Should find via 'real' but not follow symlink 'link'
        assert len(results) == 1
        assert results[0] == real



# ---------------------------------------------------------------------------
# extract_mods / extract_profiles / extract_downloads / extract_load_order
# ---------------------------------------------------------------------------


class TestExtractMods:
    def test_exact_game_id(self):
        mods = vtl.extract_mods(SAMPLE_STATE, "skyrimse")
        assert len(mods) == 2
        assert "mod-001" in mods

    def test_case_insensitive(self):
        mods = vtl.extract_mods(SAMPLE_STATE, "SkyrimSE")
        assert len(mods) == 2

    def test_unknown_game(self):
        mods = vtl.extract_mods(SAMPLE_STATE, "nonexistent")
        assert len(mods) == 0


class TestExtractProfiles:
    def test_finds_profile(self):
        profiles = vtl.extract_profiles(SAMPLE_STATE, "skyrimse")
        assert len(profiles) == 1
        assert "prof-1" in profiles

    def test_no_match(self):
        profiles = vtl.extract_profiles(SAMPLE_STATE, "fallout4")
        assert len(profiles) == 0


class TestExtractDownloads:
    def test_finds_downloads(self):
        downloads = vtl.extract_downloads(SAMPLE_STATE)
        assert len(downloads) == 1
        assert "dl-1" in downloads


class TestExtractLoadOrder:
    def test_list_format(self):
        lo = vtl.extract_load_order(SAMPLE_STATE, "skyrimse")
        assert len(lo) == 1
        assert lo[0]["name"] == "SkyUI_SE.esp"

    def test_missing_game(self):
        lo = vtl.extract_load_order(SAMPLE_STATE, "fallout4")
        # Falls back to the whole dict, which is not a list
        assert isinstance(lo, list)


# ---------------------------------------------------------------------------
# build_migration_manifest
# ---------------------------------------------------------------------------


class TestBuildMigrationManifest:
    def test_basic_manifest(self, tmp_path):
        mods = vtl.extract_mods(SAMPLE_STATE, "skyrimse")
        profiles = vtl.extract_profiles(SAMPLE_STATE, "skyrimse")
        downloads = vtl.extract_downloads(SAMPLE_STATE)
        load_order = vtl.extract_load_order(SAMPLE_STATE, "skyrimse")

        manifest = vtl.build_migration_manifest(
            "skyrimse", mods, profiles, downloads, load_order, tmp_path
        )
        assert manifest["gameId"] == "skyrimse"
        assert manifest["totalMods"] == 2
        assert manifest["enabledMods"] == 1
        # SkyUI should be enabled, USSEP disabled
        names = {m["name"]: m["enabled"] for m in manifest["mods"]}
        assert names["SkyUI"] is True
        assert names["USSEP"] is False

    def test_archive_matching(self, tmp_path):
        mods = vtl.extract_mods(SAMPLE_STATE, "skyrimse")
        profiles = vtl.extract_profiles(SAMPLE_STATE, "skyrimse")
        downloads = vtl.extract_downloads(SAMPLE_STATE)
        load_order = vtl.extract_load_order(SAMPLE_STATE, "skyrimse")

        manifest = vtl.build_migration_manifest(
            "skyrimse", mods, profiles, downloads, load_order, tmp_path
        )
        skyui = next(m for m in manifest["mods"] if m["name"] == "SkyUI")
        assert skyui["archivePath"] == "SkyUI-5.2.7z"


# ---------------------------------------------------------------------------
# detect_games
# ---------------------------------------------------------------------------


class TestDetectGames:
    def test_finds_games(self):
        games = vtl.detect_games(SAMPLE_STATE)
        assert len(games) == 1
        assert games[0][0] == "skyrimse"
        assert games[0][2] == 2  # 2 mods

    def test_empty_state(self):
        games = vtl.detect_games({})
        assert games == []


# ---------------------------------------------------------------------------
# find_vortex_dirs — STL path detection
# ---------------------------------------------------------------------------


class TestFindVortexDirsSTL:
    """Verify SteamTinkerLaunch paths are searched."""

    def test_stl_path_searched(self, tmp_path, monkeypatch):
        """Patch Path.home() so STL compatdata is found."""
        stl_compat = tmp_path / ".config" / "steamtinkerlaunch" / "vortex" / "compatdata"
        vortex_dir = (
            stl_compat / "pfx" / "drive_c" / "users" / "steamuser"
            / "AppData" / "Roaming" / "Vortex"
        )
        vortex_dir.mkdir(parents=True)

        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

        results = vtl.find_vortex_dirs()
        assert vortex_dir in results


# ---------------------------------------------------------------------------
# Integration: load_vortex_state with LevelDB
# ---------------------------------------------------------------------------


class TestLoadVortexState:
    def test_full_pipeline(self, tmp_path):
        import plyvel

        db_dir = tmp_path / "state.v2"
        db = plyvel.DB(str(db_dir), create_if_missing=True)
        for key, val in [
            (b"persistent###mods###skyrimse###mod-1",
             json.dumps({"attributes": {"name": "SkyUI"}, "state": "installed"}).encode()),
            (b"persistent###profiles###prof-1",
             json.dumps({"gameId": "skyrimse", "name": "Default",
                          "modState": {"mod-1": {"enabled": True}}}).encode()),
        ]:
            db.put(key, val)
        db.close()

        state = vtl.load_vortex_state(tmp_path)
        mods = vtl.extract_mods(state, "skyrimse")
        assert len(mods) == 1
        assert "mod-1" in mods

    def test_raises_on_missing_dir(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            vtl.load_vortex_state(tmp_path / "nonexistent")

    def test_raises_on_no_leveldb(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            vtl.load_vortex_state(tmp_path)


# ---------------------------------------------------------------------------
# _read_leveldb (plyvel-based reader)
# ---------------------------------------------------------------------------


class TestReadLeveldb:
    def test_reads_leveldb_state(self, tmp_path):
        """Write key/value pairs into a real LevelDB via plyvel, then read."""
        import plyvel

        db_dir = tmp_path / "state.v2"
        db = plyvel.DB(str(db_dir), create_if_missing=True)
        db.put(
            b"persistent###mods###skyrimse###mod-1",
            json.dumps({"attributes": {"name": "TestMod"}}).encode(),
        )
        db.close()

        result = vtl._read_leveldb(tmp_path)
        assert "persistent" in result
        assert result["persistent"]["mods"]["skyrimse"]["mod-1"]["attributes"]["name"] == "TestMod"

    def test_raises_if_no_leveldb_dir(self, tmp_path):
        """Error when no LevelDB directory exists."""
        with pytest.raises(FileNotFoundError):
            vtl._read_leveldb(tmp_path)
