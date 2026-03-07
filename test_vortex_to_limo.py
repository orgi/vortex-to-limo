"""Tests for vortex_to_limo.py — path discovery, state readers, mod extraction."""

import json
from pathlib import Path
from unittest.mock import patch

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
# extract_tools, _wine_path_to_linux, build_limo_tools
# ---------------------------------------------------------------------------


SAMPLE_STATE_WITH_TOOLS = {
    "settings": {
        "gameMode": {
            "discovered": {
                "skyrimse": {
                    "environment": {"SteamAPPId": "489830"},
                    "tools": {
                        "skse64": {
                            "name": "SKSE64",
                            "path": "Z:\\home\\user\\Games\\Skyrim\\skse64_loader.exe",
                            "parameters": [],
                        },
                        "bodyslide": {
                            "name": "BodySlide",
                            "path": "Z:\\home\\user\\Games\\Skyrim\\Data\\CalienteTools\\BodySlide x64.exe",
                            "parameters": ["-arg1", "-arg2"],
                            "workingDirectory": "Z:\\home\\user\\Games\\Skyrim\\Data\\CalienteTools",
                        },
                    },
                },
            },
        },
    },
}


class TestExtractTools:
    def test_finds_tools(self):
        tools = vtl.extract_tools(SAMPLE_STATE_WITH_TOOLS, "skyrimse")
        assert len(tools) == 2
        assert "skse64" in tools
        assert "bodyslide" in tools

    def test_no_tools(self):
        tools = vtl.extract_tools(SAMPLE_STATE, "skyrimse")
        assert tools == {}

    def test_wrong_game(self):
        tools = vtl.extract_tools(SAMPLE_STATE_WITH_TOOLS, "fallout4")
        assert tools == {}


class TestWinePathToLinux:
    def test_z_drive(self):
        assert vtl._wine_path_to_linux(
            "Z:\\home\\user\\Games\\Skyrim\\skse64.exe"
        ) == "/home/user/Games/Skyrim/skse64.exe"

    def test_lowercase_z(self):
        assert vtl._wine_path_to_linux(
            "z:\\tmp\\test.exe"
        ) == "/tmp/test.exe"

    def test_no_drive_letter(self):
        assert vtl._wine_path_to_linux("/already/linux") == "/already/linux"


class TestResolveCaseInsensitive:
    def test_exact_match(self, tmp_path):
        """Path components already have the correct case."""
        d = tmp_path / "CalienteTools" / "Bodyslide"
        d.mkdir(parents=True)
        exe = d / "BodySlide.exe"
        exe.touch()
        result = vtl._resolve_case_insensitive(str(exe))
        assert result == str(exe)

    def test_directory_case_mismatch(self, tmp_path):
        """Directory name differs in case (common Wine issue)."""
        d = tmp_path / "CalienteTools" / "Bodyslide"
        d.mkdir(parents=True)
        exe = d / "BodySlide x64.exe"
        exe.touch()
        # Ask for 'BodySlide' (capital S) — should resolve to 'Bodyslide'
        wrong_case = str(tmp_path / "CalienteTools" / "BodySlide" / "BodySlide x64.exe")
        result = vtl._resolve_case_insensitive(wrong_case)
        assert result == str(exe)

    def test_multiple_case_mismatches(self, tmp_path):
        """Several components need case correction."""
        d = tmp_path / "data" / "calientetools" / "bodyslide"
        d.mkdir(parents=True)
        exe = d / "bodyslide.exe"
        exe.touch()
        wrong = str(tmp_path / "Data" / "CalienteTools" / "BodySlide" / "BodySlide.exe")
        result = vtl._resolve_case_insensitive(wrong)
        assert result == str(exe)

    def test_no_match_raises(self, tmp_path):
        """Completely missing component raises FileNotFoundError."""
        d = tmp_path / "subdir"
        d.mkdir()
        with pytest.raises(FileNotFoundError, match="no match for"):
            vtl._resolve_case_insensitive(str(tmp_path / "nosuch" / "file.exe"))

    def test_ambiguous_match_raises(self, tmp_path):
        """Two directories matching the same pattern (different cases) raises."""
        (tmp_path / "Foo").mkdir()
        (tmp_path / "foo").mkdir()
        target = str(tmp_path / "FOO" / "bar.exe")
        with pytest.raises(FileNotFoundError, match="Ambiguous"):
            vtl._resolve_case_insensitive(target)

    def test_empty_path_raises(self):
        with pytest.raises(FileNotFoundError, match="Empty path"):
            vtl._resolve_case_insensitive("")


class TestExtractSteamAppId:
    def test_found(self):
        assert vtl._extract_steam_app_id(SAMPLE_STATE_WITH_TOOLS, "skyrimse") == 489830

    def test_missing(self):
        assert vtl._extract_steam_app_id(SAMPLE_STATE, "skyrimse") == 0


class TestBuildLimoTools:
    @patch("vortex_to_limo._resolve_case_insensitive", side_effect=lambda p: p)
    def test_converts_tools(self, _mock_resolve):
        vortex_tools = SAMPLE_STATE_WITH_TOOLS["settings"]["gameMode"]["discovered"]["skyrimse"]["tools"]
        limo_tools = vtl.build_limo_tools(vortex_tools, 489830)
        assert len(limo_tools) == 2

        by_name = {t["name"]: t for t in limo_tools}
        skse = by_name["SKSE64"]
        assert skse["executable_path"] == "/home/user/Games/Skyrim/skse64_loader.exe"
        assert skse["runtime"] == 2  # protontricks
        assert skse["steam_app_id"] == 489830
        assert skse["arguments"] == ""
        assert skse["environment_variables"] == []

        bs = by_name["BodySlide"]
        assert bs["executable_path"] == "/home/user/Games/Skyrim/Data/CalienteTools/BodySlide x64.exe"
        assert bs["arguments"] == "-arg1 -arg2"
        assert bs["working_directory"] == "/home/user/Games/Skyrim/Data/CalienteTools"

    @patch("vortex_to_limo._resolve_case_insensitive", side_effect=lambda p: p)
    def test_proton_version_env_var(self, _mock_resolve):
        vortex_tools = SAMPLE_STATE_WITH_TOOLS["settings"]["gameMode"]["discovered"]["skyrimse"]["tools"]
        limo_tools = vtl.build_limo_tools(vortex_tools, 489830, proton_version="Proton Experimental")
        for t in limo_tools:
            assert t["environment_variables"] == [
                {"variable": "PROTON_VERSION", "value": "Proton Experimental"}
            ]

    @patch("vortex_to_limo._resolve_case_insensitive", side_effect=lambda p: p)
    def test_empty_tools(self, _mock_resolve):
        assert vtl.build_limo_tools({}, 489830) == []


class TestFindSteamDir:
    def test_finds_steam_dir(self, tmp_path, monkeypatch):
        steam = tmp_path / ".steam" / "debian-installation"
        (steam / "config").mkdir(parents=True)
        (steam / "config" / "config.vdf").touch()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        assert vtl._find_steam_dir() == steam

    def test_returns_none_if_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        assert vtl._find_steam_dir() is None


class TestGetCompatToolName:
    def test_reads_compat_tool(self, tmp_path):
        config = tmp_path / "config"
        config.mkdir()
        (config / "config.vdf").write_text('''
            "CompatToolMapping"
            {
                "489830"
                {
                    "name"      "Proton-stl"
                    "config"    ""
                }
            }
        ''')
        assert vtl._get_compat_tool_name(tmp_path, 489830) == "Proton-stl"

    def test_returns_empty_if_no_mapping(self, tmp_path):
        config = tmp_path / "config"
        config.mkdir()
        (config / "config.vdf").write_text('"CompatToolMapping" {}')
        assert vtl._get_compat_tool_name(tmp_path, 489830) == ""


class TestFindAvailableProtonVersions:
    def test_finds_proton_from_manifests(self, tmp_path):
        steamapps = tmp_path / "steamapps"
        steamapps.mkdir()
        common = steamapps / "common"
        # Proton Experimental (dir name differs from manifest name)
        proton_dir = common / "Proton - Experimental"
        proton_dir.mkdir(parents=True)
        (proton_dir / "proton").touch()
        (steamapps / "appmanifest_1493710.acf").write_text(
            '"AppState" { "name" "Proton Experimental" '
            '"installdir" "Proton - Experimental" }'
        )
        # Non-Proton app
        game_dir = common / "SomeGame"
        game_dir.mkdir()
        (steamapps / "appmanifest_12345.acf").write_text(
            '"AppState" { "name" "SomeGame" "installdir" "SomeGame" }'
        )
        versions = vtl._find_available_proton_versions(tmp_path)
        assert versions == ["Proton Experimental"]

    def test_empty_when_no_steamapps(self, tmp_path):
        assert vtl._find_available_proton_versions(tmp_path) == []


class TestDetectProtonForProtontricks:
    @patch("vortex_to_limo._find_steam_dir")
    @patch("vortex_to_limo._get_compat_tool_name")
    @patch("vortex_to_limo._find_available_proton_versions")
    def test_returns_empty_when_compat_tool_is_standard(
        self, mock_avail, mock_compat, mock_steam
    ):
        mock_steam.return_value = Path("/steam")
        mock_compat.return_value = "Proton Experimental"
        mock_avail.return_value = ["Proton Experimental", "Proton Hotfix"]
        assert vtl._detect_proton_for_protontricks(489830) == ""

    @patch("vortex_to_limo._find_steam_dir")
    @patch("vortex_to_limo._get_compat_tool_name")
    @patch("vortex_to_limo._find_available_proton_versions")
    def test_returns_fallback_when_compat_tool_unsupported(
        self, mock_avail, mock_compat, mock_steam
    ):
        mock_steam.return_value = Path("/steam")
        mock_compat.return_value = "Proton-stl"
        mock_avail.return_value = ["Proton Experimental", "Proton Hotfix"]
        result = vtl._detect_proton_for_protontricks(489830)
        assert result == "Proton Experimental"

    @patch("vortex_to_limo._find_steam_dir")
    def test_returns_empty_when_no_steam(self, mock_steam):
        mock_steam.return_value = None
        assert vtl._detect_proton_for_protontricks(489830) == ""


# ---------------------------------------------------------------------------
# Tag transfer: extract_categories, build_limo_manual_tags
# ---------------------------------------------------------------------------


class TestExtractCategories:
    def test_extracts_categories(self):
        state = {
            "persistent": {
                "categories": {
                    "skyrimse": {
                        "20": {"name": "Skyrim Special Edition", "order": 1},
                        "54": {"name": "Armour", "order": 2, "parentCategory": "20"},
                        "51": {"name": "Animation", "order": 3, "parentCategory": "20"},
                    }
                }
            }
        }
        cats = vtl.extract_categories(state, "skyrimse")
        assert cats == {"20": "Skyrim Special Edition", "54": "Armour", "51": "Animation"}

    def test_returns_empty_for_missing_game(self):
        state = {"persistent": {"categories": {}}}
        assert vtl.extract_categories(state, "skyrimse") == {}

    def test_skips_non_dict_entries(self):
        state = {"persistent": {"categories": {"skyrimse": {"54": "not a dict"}}}}
        cats = vtl.extract_categories(state, "skyrimse")
        assert cats == {}


class TestBuildLimoManualTags:
    def test_groups_mods_by_category_name(self):
        vortex_mods = {
            "mod-a": {"attributes": {"category": 54}},
            "mod-b": {"attributes": {"category": 54}},
            "mod-c": {"attributes": {"category": 51}},
        }
        categories = {"54": "Armour", "51": "Animation"}
        # (limo_id, is_root, enabled, vortex_id)
        mod_metadata = [
            (0, False, True, "mod-a"),
            (1, False, True, "mod-b"),
            (2, False, False, "mod-c"),
        ]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        by_name = {t["name"]: t for t in tags}
        assert set(by_name.keys()) == {"Armour", "Animation"}
        assert by_name["Armour"]["mod_ids"] == [0, 1]
        assert by_name["Animation"]["mod_ids"] == [2]

    def test_string_category_ids(self):
        """Vortex stores category as either int or str."""
        vortex_mods = {
            "mod-a": {"attributes": {"category": "54"}},
        }
        categories = {"54": "Armour"}
        mod_metadata = [(10, False, True, "mod-a")]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        assert len(tags) == 1
        assert tags[0]["name"] == "Armour"
        assert tags[0]["mod_ids"] == [10]

    def test_unknown_category_skipped(self):
        vortex_mods = {
            "mod-a": {"attributes": {"category": 9999}},
        }
        categories = {"54": "Armour"}
        mod_metadata = [(0, False, True, "mod-a")]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        assert tags == []

    def test_no_category_attribute_skipped(self):
        vortex_mods = {
            "mod-a": {"attributes": {}},
        }
        categories = {"54": "Armour"}
        mod_metadata = [(0, False, True, "mod-a")]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        assert tags == []

    def test_sorted_by_tag_name(self):
        vortex_mods = {
            "mod-a": {"attributes": {"category": 54}},
            "mod-b": {"attributes": {"category": 51}},
        }
        categories = {"54": "Zebra", "51": "Alpha"}
        mod_metadata = [
            (0, False, True, "mod-a"),
            (1, False, True, "mod-b"),
        ]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        assert [t["name"] for t in tags] == ["Alpha", "Zebra"]

    def test_comma_separated_categories(self):
        """A mod can belong to multiple categories via comma-separated IDs."""
        vortex_mods = {
            "mod-a": {"attributes": {"category": "39,51"}},
        }
        categories = {"39": "Utilities", "51": "Animation"}
        mod_metadata = [(5, False, True, "mod-a")]
        tags = vtl.build_limo_manual_tags(vortex_mods, categories, mod_metadata)
        by_name = {t["name"]: t for t in tags}
        assert "Utilities" in by_name
        assert "Animation" in by_name
        assert 5 in by_name["Utilities"]["mod_ids"]
        assert 5 in by_name["Animation"]["mod_ids"]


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

    def test_prefers_logical_filename_over_name(self, tmp_path):
        """logicalFileName (clean name) should be preferred over name (ugly ID)."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "Community Overlays 2-26224-1-0-1559371694",
                "logicalFileName": "Community Overlays 2",
                "version": "1.0",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["name"] == "Community Overlays 2"

    def test_name_fallback_when_no_logical_filename(self, tmp_path):
        """When logicalFileName is absent, name attribute is used."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "name": "My Manual Mod",
                "version": "1.0",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["name"] == "My Manual Mod"

    def test_custom_filename_fallback(self, tmp_path):
        """customFileName is used when both logicalFileName and name are absent."""
        mod_dir = tmp_path / "mod"
        mod_dir.mkdir()
        vortex_mod = {
            "attributes": {
                "customFileName": "SomeArchive.7z",
            },
        }
        entry = vtl.build_limo_mod_entry(0, vortex_mod, mod_dir)
        assert entry["name"] == "SomeArchive.7z"


class TestBuildVersionGroups:
    def test_groups_same_mod_id_and_name(self):
        """Mods with the same remote_mod_id AND name are grouped together."""
        mods = [
            {"id": 0, "name": "MyMod", "remote_mod_id": 1234, "install_time": 100},
            {"id": 1, "name": "MyMod", "remote_mod_id": 1234, "install_time": 200},
            {"id": 2, "name": "OtherMod", "remote_mod_id": 5678, "install_time": 300},
        ]
        enabled = {0: False, 1: True, 2: True}
        groups = vtl._build_version_groups(mods, enabled)
        assert len(groups) == 1
        assert set(groups[0]["members"]) == {0, 1}
        assert groups[0]["active_member"] == 1  # enabled

    def test_different_names_not_grouped(self):
        """Mods with the same remote_mod_id but different names are NOT grouped."""
        mods = [
            {"id": 0, "name": "Main File", "remote_mod_id": 1234, "install_time": 100},
            {"id": 1, "name": "Bugfix Patch", "remote_mod_id": 1234, "install_time": 200},
        ]
        groups = vtl._build_version_groups(mods, {0: True, 1: True})
        assert groups == []

    def test_no_groups_when_unique(self):
        """No groups when each mod has a unique remote_mod_id."""
        mods = [
            {"id": 0, "name": "A", "remote_mod_id": 1234, "install_time": 100},
            {"id": 1, "name": "B", "remote_mod_id": 5678, "install_time": 200},
        ]
        groups = vtl._build_version_groups(mods, {0: True, 1: True})
        assert groups == []

    def test_skips_invalid_mod_ids(self):
        """Mods with remote_mod_id=-1 are never grouped."""
        mods = [
            {"id": 0, "name": "X", "remote_mod_id": -1, "install_time": 100},
            {"id": 1, "name": "X", "remote_mod_id": -1, "install_time": 200},
        ]
        groups = vtl._build_version_groups(mods, {0: True, 1: True})
        assert groups == []

    def test_active_member_is_enabled(self):
        """Active member is the enabled mod with latest install_time."""
        mods = [
            {"id": 0, "name": "M", "remote_mod_id": 100, "install_time": 300},
            {"id": 1, "name": "M", "remote_mod_id": 100, "install_time": 200},
            {"id": 2, "name": "M", "remote_mod_id": 100, "install_time": 100},
        ]
        enabled = {0: False, 1: True, 2: False}
        groups = vtl._build_version_groups(mods, enabled)
        assert len(groups) == 1
        assert groups[0]["active_member"] == 1  # only enabled member

    def test_multi_enabled_not_grouped(self):
        """Mods with >1 enabled member are NOT grouped — user uses them independently."""
        mods = [
            {"id": 0, "name": "M", "remote_mod_id": 100, "install_time": 300},
            {"id": 1, "name": "M", "remote_mod_id": 100, "install_time": 200},
            {"id": 2, "name": "M", "remote_mod_id": 100, "install_time": 100},
        ]
        enabled = {0: False, 1: True, 2: True}
        groups = vtl._build_version_groups(mods, enabled)
        assert groups == []  # 2 enabled → no group

    def test_active_member_fallback_latest(self):
        """When no mod is enabled, pick the one with latest install_time."""
        mods = [
            {"id": 0, "name": "M", "remote_mod_id": 100, "install_time": 100},
            {"id": 1, "name": "M", "remote_mod_id": 100, "install_time": 300},
            {"id": 2, "name": "M", "remote_mod_id": 100, "install_time": 200},
        ]
        enabled = {0: False, 1: False, 2: False}
        groups = vtl._build_version_groups(mods, enabled)
        assert groups[0]["active_member"] == 1  # latest install_time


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

    def test_renames_profile(self, tmp_path):
        """Limo profiles are renamed to match the Vortex profile name."""
        limo_staging = tmp_path / "limo"
        limo_staging.mkdir()
        config = self._make_limo_config()
        (limo_staging / "lmm_mods.json").write_text(json.dumps(config))

        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        mod_dir = vortex_staging / "SkyUI"
        mod_dir.mkdir()
        (mod_dir / "SkyUI_SE.esp").write_bytes(b"esp")

        mods = {
            "mod-001": {
                "attributes": {"name": "SkyUI", "version": "5.2"},
                "installationPath": "SkyUI",
                "state": "installed",
                "type": "",
            },
        }

        vtl.write_limo_database(
            config, limo_staging, mods, vortex_staging,
            {"mod-001": {"enabled": True}},
            data_deployer_idx=0, root_deployer_idx=1,
            vortex_profile_name="My Custom Profile",
            dry_run=False,
        )

        result = json.loads((limo_staging / "lmm_mods.json").read_text())
        assert result["profiles"][0]["name"] == "My Custom Profile"
        assert result["deployers"][0]["profiles"][0]["name"] == "My Custom Profile"
        assert result["deployers"][1]["profiles"][0]["name"] == "My Custom Profile"

    def test_version_groups_created(self, tmp_path):
        """Mods with the same Nexus mod ID are grouped in lmm_mods.json."""
        limo_staging = tmp_path / "limo"
        limo_staging.mkdir()
        config = self._make_limo_config()
        (limo_staging / "lmm_mods.json").write_text(json.dumps(config))

        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        # Two versions of the same Nexus mod
        for d in ("ModV1", "ModV2"):
            (vortex_staging / d).mkdir()
            (vortex_staging / d / "file.esp").write_bytes(b"data")

        mods = {
            "mod-v1": {
                "attributes": {
                    "logicalFileName": "My Mod",
                    "name": "My Mod-9999-1-0-1600000000",
                    "version": "1.0",
                    "modId": 9999,
                    "source": "nexus",
                },
                "installationPath": "ModV1",
                "state": "installed",
                "type": "",
            },
            "mod-v2": {
                "attributes": {
                    "logicalFileName": "My Mod",
                    "name": "My Mod-9999-2-0-1700000000",
                    "version": "2.0",
                    "modId": 9999,
                    "source": "nexus",
                },
                "installationPath": "ModV2",
                "state": "installed",
                "type": "",
            },
        }
        mod_state = {"mod-v1": {"enabled": False}, "mod-v2": {"enabled": True}}

        vtl.write_limo_database(
            config, limo_staging, mods, vortex_staging, mod_state,
            data_deployer_idx=0, root_deployer_idx=1, dry_run=False,
        )

        result = json.loads((limo_staging / "lmm_mods.json").read_text())

        # Both mods should be installed
        assert len(result["installed_mods"]) == 2

        # There should be exactly one group
        assert len(result["groups"]) == 1
        group = result["groups"][0]
        assert len(group["members"]) == 2

        # Active member should be the enabled one (mod-v2)
        active_id = group["active_member"]
        active_mod = next(m for m in result["installed_mods"] if m["id"] == active_id)
        assert active_mod["version"] == "2.0"

        # Only the active member should appear in the loadorder
        data_lo = result["deployers"][0]["profiles"][0]["loadorder"]
        lo_ids = {e["id"] for e in data_lo}
        assert active_id in lo_ids
        non_active = [mid for mid in group["members"] if mid != active_id]
        for mid in non_active:
            assert mid not in lo_ids

    def test_manual_tags_created(self, tmp_path):
        """Vortex Nexus categories are written as Limo manual tags."""
        limo_staging = tmp_path / "limo"
        limo_staging.mkdir()
        config = self._make_limo_config()
        (limo_staging / "lmm_mods.json").write_text(json.dumps(config))

        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        for d in ("ModA", "ModB", "ModC"):
            (vortex_staging / d).mkdir()
            (vortex_staging / d / "file.esp").write_bytes(b"data")

        mods = {
            "mod-a": {
                "attributes": {"name": "Mod A", "version": "1.0", "category": 54},
                "installationPath": "ModA",
                "state": "installed",
                "type": "",
            },
            "mod-b": {
                "attributes": {"name": "Mod B", "version": "1.0", "category": 54},
                "installationPath": "ModB",
                "state": "installed",
                "type": "",
            },
            "mod-c": {
                "attributes": {"name": "Mod C", "version": "1.0", "category": 51},
                "installationPath": "ModC",
                "state": "installed",
                "type": "",
            },
        }
        mod_state = {
            "mod-a": {"enabled": True},
            "mod-b": {"enabled": True},
            "mod-c": {"enabled": True},
        }
        categories = {"54": "Armour", "51": "Animation"}

        vtl.write_limo_database(
            config, limo_staging, mods, vortex_staging, mod_state,
            data_deployer_idx=0, root_deployer_idx=1,
            categories=categories, dry_run=False,
        )

        result = json.loads((limo_staging / "lmm_mods.json").read_text())
        manual_tags = result.get("manual_tags", [])
        by_name = {t["name"]: t for t in manual_tags}
        assert "Armour" in by_name
        assert "Animation" in by_name
        assert len(by_name["Armour"]["mod_ids"]) == 2
        assert len(by_name["Animation"]["mod_ids"]) == 1

    def test_manual_tags_in_dry_run(self, tmp_path):
        """Dry run still populates manual_tags in limo_config for inspection."""
        config = self._make_limo_config()
        vortex_staging = tmp_path / "vortex"
        vortex_staging.mkdir()
        mod_dir = vortex_staging / "ModA"
        mod_dir.mkdir()
        (mod_dir / "file.esp").write_bytes(b"data")

        mods = {
            "mod-a": {
                "attributes": {"name": "Mod A", "version": "1.0", "category": 54},
                "installationPath": "ModA",
                "state": "installed",
                "type": "",
            },
        }
        categories = {"54": "Armour"}

        vtl.write_limo_database(
            config, tmp_path, mods, vortex_staging,
            {"mod-a": {"enabled": True}},
            data_deployer_idx=0, root_deployer_idx=1,
            categories=categories, dry_run=True,
        )

        # Tags should be in limo_config even in dry run
        manual_tags = config.get("manual_tags", [])
        assert len(manual_tags) == 1
        assert manual_tags[0]["name"] == "Armour"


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
