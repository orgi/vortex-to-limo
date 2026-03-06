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
# Limo functions: _find_limo_staging_dirs, _read_limo_config, etc.
# ---------------------------------------------------------------------------


class TestFindLimoStagingDirs:
    def test_finds_dirs_from_conf(self, tmp_path, monkeypatch):
        staging = tmp_path / "staging"
        staging.mkdir()
        conf = tmp_path / ".config" / "Limo.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text(
            "[General]\n"
            "key=value\n"
            "\n"
            "[staging_directories]\n"
            f"size=1\n"
            f"1\\path={staging}\n"
        )
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        dirs = vtl._find_limo_staging_dirs()
        assert staging in dirs

    def test_raises_if_no_conf(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        with pytest.raises(FileNotFoundError, match="Limo config not found"):
            vtl._find_limo_staging_dirs()


class TestReadLimoConfig:
    def test_reads_json(self, tmp_path):
        config = {"name": "TestApp", "installed_mods": [], "deployers": []}
        (tmp_path / "lmm_mods.json").write_text(json.dumps(config))
        result = vtl._read_limo_config(tmp_path)
        assert result["name"] == "TestApp"

    def test_raises_if_missing(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="No lmm_mods.json"):
            vtl._read_limo_config(tmp_path)


class TestFindDeployerIndex:
    def test_finds_by_name(self):
        config = {"deployers": [{"name": "A"}, {"name": "B"}, {"name": "C"}]}
        assert vtl._find_deployer_index(config, "B") == 1

    def test_raises_if_missing(self):
        config = {"deployers": [{"name": "A"}]}
        with pytest.raises(KeyError, match="not found"):
            vtl._find_deployer_index(config, "Z")


class TestNextModId:
    def test_empty(self):
        assert vtl._next_mod_id({"installed_mods": []}) == 0

    def test_existing(self):
        config = {"installed_mods": [{"id": 0}, {"id": 5}, {"id": 3}]}
        assert vtl._next_mod_id(config) == 6


class TestIsModEnabled:
    def test_enabled(self):
        assert vtl._is_mod_enabled("m1", {"m1": {"enabled": True}}) is True

    def test_disabled(self):
        assert vtl._is_mod_enabled("m1", {"m1": {"enabled": False}}) is False

    def test_missing(self):
        assert vtl._is_mod_enabled("m1", {}) is False


class TestBuildLimoModEntry:
    def test_basic_entry(self, tmp_path):
        mod_dir = tmp_path / "SkyUI"
        mod_dir.mkdir()
        (mod_dir / "SkyUI_SE.esp").write_bytes(b"x" * 100)
        vortex_mod = {
            "attributes": {
                "name": "SkyUI",
                "version": "5.2",
                "modId": 3863,
                "fileId": 1000,
                "source": "nexus",
                "downloadGame": "skyrimspecialedition",
                "homepage": "https://www.nexusmods.com/skyrimspecialedition/mods/3863/",
            },
            "state": "installed",
        }
        entry = vtl.build_limo_mod_entry(42, vortex_mod, mod_dir)
        assert entry["id"] == 42
        assert entry["name"] == "SkyUI"
        assert entry["version"] == "5.2"
        assert entry["remote_mod_id"] == 3863
        assert entry["remote_file_id"] == 1000
        assert entry["remote_type"] == 1
        assert entry["remote_source"] == "https://www.nexusmods.com/skyrimspecialedition/mods/3863"
        assert entry["size_on_disk"] == 100
        assert entry["installer"] == "Simple Installer"

    def test_nexus_url_uses_homepage(self, tmp_path):
        """homepage attribute is preferred for Nexus URLs."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "TestMod",
                "modId": 1234,
                "source": "nexus",
                "downloadGame": "skyrimse",
                "homepage": "https://www.nexusmods.com/skyrimspecialedition/mods/1234/",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["remote_source"] == "https://www.nexusmods.com/skyrimspecialedition/mods/1234"

    def test_nexus_url_slug_fallback(self, tmp_path):
        """When homepage is missing, downloadGame is mapped to proper Nexus slug."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "TestMod",
                "modId": 5678,
                "source": "nexus",
                "downloadGame": "skyrimse",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["remote_source"] == "https://www.nexusmods.com/skyrimspecialedition/mods/5678"

    def test_website_url(self, tmp_path):
        """Non-Nexus mods use the url attribute."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "ExternalMod",
                "source": "website",
                "url": "https://www.loverslab.com/files/file/1234-some-mod/",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["remote_source"] == "https://www.loverslab.com/files/file/1234-some-mod/"
        assert entry["remote_type"] == 0

    def test_fomod_installer(self, tmp_path):
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "FomodMod",
                "installerChoices": {"type": "fomod"},
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["installer"] == "Fomod Installer"


class TestTopologicalSortMods:
    def test_no_rules_alphabetical(self):
        mods = {
            "b-mod": {"attributes": {"name": "Beta"}, "rules": []},
            "a-mod": {"attributes": {"name": "Alpha"}, "rules": []},
            "c-mod": {"attributes": {"name": "Charlie"}, "rules": []},
        }
        result = vtl._topological_sort_mods(list(mods.keys()), mods)
        names = [mods[m]["attributes"]["name"] for m in result]
        assert names == ["Alpha", "Beta", "Charlie"]

    def test_before_rule(self):
        """'before' means this mod loads before the reference (earlier in list)."""
        mods = {
            "a": {
                "attributes": {"name": "Alpha"},
                "rules": [{"type": "before", "reference": {"id": "b"}}],
            },
            "b": {"attributes": {"name": "Beta"}, "rules": []},
        }
        result = vtl._topological_sort_mods(["a", "b"], mods)
        assert result.index("a") < result.index("b")

    def test_after_rule(self):
        """'after' means this mod loads after the reference (later in list)."""
        mods = {
            "a": {
                "attributes": {"name": "Alpha"},
                "rules": [{"type": "after", "reference": {"id": "b"}}],
            },
            "b": {"attributes": {"name": "Beta"}, "rules": []},
        }
        result = vtl._topological_sort_mods(["a", "b"], mods)
        assert result.index("a") > result.index("b")

    def test_chain(self):
        """A before B, B before C → A, B, C."""
        mods = {
            "c": {"attributes": {"name": "C"}, "rules": []},
            "a": {
                "attributes": {"name": "A"},
                "rules": [{"type": "before", "reference": {"id": "b"}}],
            },
            "b": {
                "attributes": {"name": "B"},
                "rules": [{"type": "before", "reference": {"id": "c"}}],
            },
        }
        result = vtl._topological_sort_mods(["c", "a", "b"], mods)
        assert result.index("a") < result.index("b") < result.index("c")

    def test_ignores_unknown_references(self):
        """Rules referencing mods not in the list are silently ignored."""
        mods = {
            "a": {
                "attributes": {"name": "Alpha"},
                "rules": [{"type": "after", "reference": {"id": "not-in-list"}}],
            },
        }
        result = vtl._topological_sort_mods(["a"], mods)
        assert result == ["a"]

    def test_cycle_is_handled(self):
        """Circular rules don't crash — remaining mods are appended."""
        mods = {
            "a": {
                "attributes": {"name": "A"},
                "rules": [{"type": "after", "reference": {"id": "b"}}],
            },
            "b": {
                "attributes": {"name": "B"},
                "rules": [{"type": "after", "reference": {"id": "a"}}],
            },
        }
        result = vtl._topological_sort_mods(["a", "b"], mods)
        # Both mods should appear, order doesn't matter as long as no crash
        assert set(result) == {"a", "b"}


class TestWriteLimoDatabase:
    def _make_limo_config(self):
        return {
            "name": "Test Game",
            "profiles": [{"name": "Default"}],
            "installed_mods": [],
            "deployers": [
                {
                    "name": "Data",
                    "type": "Case Matching Deployer",
                    "dest_path": "/tmp/data",
                    "profiles": [{"name": "Default", "loadorder": []}],
                },
                {
                    "name": "Root",
                    "type": "Case Matching Deployer",
                    "dest_path": "/tmp/root",
                    "profiles": [{"name": "Default", "loadorder": []}],
                },
            ],
        }

    def test_dry_run(self, tmp_path):
        config = self._make_limo_config()
        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        mod_dir = vortex_staging / "SkyUI-5.2"
        mod_dir.mkdir()
        (mod_dir / "SkyUI_SE.esp").write_bytes(b"esp")

        mods = {
            "mod-001": {
                "attributes": {"name": "SkyUI", "version": "5.2"},
                "installationPath": "SkyUI-5.2",
                "state": "installed",
                "type": "",
            },
        }
        mod_state = {"mod-001": {"enabled": True}}

        total, data_n, root_n = vtl.write_limo_database(
            config, tmp_path, mods, vortex_staging, mod_state,
            data_deployer_idx=0, root_deployer_idx=1, dry_run=True,
        )
        assert total == 1
        assert data_n == 1
        assert root_n == 0
        # No files written
        assert not (tmp_path / "lmm_mods.json").exists()

    def test_writes_mods_and_symlinks(self, tmp_path):
        limo_staging = tmp_path / "limo"
        limo_staging.mkdir()
        config = self._make_limo_config()
        # Write initial config so _read_limo_config would work
        (limo_staging / "lmm_mods.json").write_text(json.dumps(config))

        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        # Data mod
        data_dir = vortex_staging / "SkyUI-5.2"
        data_dir.mkdir()
        (data_dir / "SkyUI_SE.esp").write_bytes(b"esp")
        # Root mod (dinput type)
        root_dir = vortex_staging / "SKSE64"
        root_dir.mkdir()
        (root_dir / "skse64_loader.exe").write_bytes(b"exe")

        mods = {
            "mod-001": {
                "attributes": {"name": "SkyUI", "version": "5.2"},
                "installationPath": "SkyUI-5.2",
                "state": "installed",
                "type": "",
            },
            "mod-002": {
                "attributes": {"name": "SKSE64", "version": "2.2"},
                "installationPath": "SKSE64",
                "state": "installed",
                "type": "dinput",
            },
        }
        mod_state = {"mod-001": {"enabled": True}, "mod-002": {"enabled": True}}

        total, data_n, root_n = vtl.write_limo_database(
            config, limo_staging, mods, vortex_staging, mod_state,
            data_deployer_idx=0, root_deployer_idx=1, dry_run=False,
        )
        assert total == 2
        assert data_n == 1
        assert root_n == 1

        # Check symlinks created
        assert (limo_staging / "0").is_symlink()
        assert (limo_staging / "1").is_symlink()

        # Check lmm_mods.json was updated
        result = json.loads((limo_staging / "lmm_mods.json").read_text())
        assert len(result["installed_mods"]) == 2

        # Check deployer loadorders
        data_lo = result["deployers"][0]["profiles"][0]["loadorder"]
        root_lo = result["deployers"][1]["profiles"][0]["loadorder"]
        assert any(e["id"] == 0 or e["id"] == 1 for e in data_lo)
        assert any(e["id"] == 0 or e["id"] == 1 for e in root_lo)

    def test_skips_uninstalled_mods(self, tmp_path):
        limo_staging = tmp_path / "limo"
        limo_staging.mkdir()
        config = self._make_limo_config()
        (limo_staging / "lmm_mods.json").write_text(json.dumps(config))

        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        mod_dir = vortex_staging / "SomeDir"
        mod_dir.mkdir()

        mods = {
            "mod-001": {
                "attributes": {"name": "Uninstalled"},
                "installationPath": "SomeDir",
                "state": "downloading",
                "type": "",
            },
        }

        total, _, _ = vtl.write_limo_database(
            config, limo_staging, mods, vortex_staging, {},
            data_deployer_idx=0, root_deployer_idx=1, dry_run=False,
        )
        assert total == 0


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
