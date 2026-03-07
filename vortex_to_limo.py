#!/usr/bin/env python3
"""
vortex_to_limo.py — Bulk-migrate mods from Vortex (Wine) to Limo (native Linux)

Reads Vortex's LevelDB state and writes directly into Limo's database
(lmm_mods.json) in an existing Limo staging directory.

For each Vortex mod it:
  • Creates a symlink  <staging_dir>/<id>  →  <vortex_staging>/<installationPath>
  • Adds an entry to installed_mods in lmm_mods.json
  • Assigns the mod to the correct deployer loadorder
    (Root deployer for type=dinput, Data deployer for everything else)

Usage:
    python3 vortex_to_limo.py --auto --dry-run
    python3 vortex_to_limo.py --vortex-data /path/to/Vortex --game skyrimse
    python3 vortex_to_limo.py --help

Requirements:
    Python 3.8+
    plyvel   (pip install plyvel — required for reading LevelDB state)

Prerequisites:
    An existing Limo staging directory with deployers already configured
    (create the app + deployers in Limo's UI first).
"""

import argparse
import json
import logging
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import plyvel

# Ensure Ctrl+C always works, even during blocking I/O
signal.signal(signal.SIGINT, signal.SIG_DFL)

log = logging.getLogger("vortex_to_limo")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VORTEX_APPDATA_RELATIVE = "drive_c/users/{user}/AppData/Roaming/Vortex"
COMMON_WINE_PREFIXES = [
    Path.home() / ".wine",
    Path.home() / ".local/share/Steam/steamapps/compatdata",  # Proton (native)
    Path.home() / ".steam/steam/steamapps/compatdata",        # Proton (symlink root)
    Path.home() / ".var/app/com.valvesoftware.Steam/data/Steam/steamapps/compatdata",  # Flatpak
    Path.home() / "snap/steam/common/.local/share/Steam/steamapps/compatdata",          # Snap
]

GAME_IDS = {
    "skyrimse":       "Skyrim Special Edition",
    "skyrim":         "Skyrim",
    "fallout4":       "Fallout 4",
    "fallout4vr":     "Fallout 4 VR",
    "skyrimvr":       "Skyrim VR",
    "starfield":      "Starfield",
    "oblivion":       "Oblivion",
    "morrowind":      "Morrowind",
    "fallout3":       "Fallout 3",
    "falloutnv":      "Fallout New Vegas",
    "baldursgate3":   "Baldur's Gate 3",
    "witcher3":       "The Witcher 3",
    "stardewvalley":  "Stardew Valley",
    "enderalse":      "Enderal Special Edition",
}

PLUGIN_EXTENSIONS = {".esp", ".esm", ".esl"}

# ---------------------------------------------------------------------------
# Vortex state reader (LevelDB)
# ---------------------------------------------------------------------------

def _read_leveldb(vortex_dir: Path) -> dict:
    """Load state from a LevelDB directory using plyvel.

    Looks for the Vortex state database (state.v2 or state_v2 subdirectory).
    """
    # Only open Vortex's own state database, not Chromium/Electron LevelDBs
    candidates = [vortex_dir / "state.v2", vortex_dir / "state_v2"]
    db_dirs = [d for d in candidates if d.is_dir() and (d / "CURRENT").is_file()]
    if not db_dirs:
        raise FileNotFoundError(
            f"No Vortex LevelDB state directory found in {vortex_dir} "
            "(expected state.v2/ or state_v2/ containing a CURRENT file)"
        )

    state: dict = {}
    for db_dir in db_dirs:
        db = plyvel.DB(str(db_dir), create_if_missing=False)
        for key, value in db:
            k = key.decode('utf-8')
            v = json.loads(value)
            _deep_set(state, k.split('###'), v)
        db.close()
        print(f"  [OK] Loaded LevelDB from {db_dir}")
    return state


def _deep_set(d: dict, keys: list, value):
    """Set a value in a nested dict using a list of keys."""
    for k in keys[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    if keys:
        d[keys[-1]] = value


def load_vortex_state(vortex_dir: Path) -> dict:
    """Load Vortex state from the given directory.

    Reads the LevelDB state database (state.v2/ or state_v2/).
    Raises on failure.
    """
    print(f"\n📂 Scanning Vortex data dir: {vortex_dir}")

    if not vortex_dir.is_dir():
        raise FileNotFoundError(f"Vortex data directory does not exist: {vortex_dir}")

    # Show what files exist so the user (and we) can diagnose format issues
    if log.isEnabledFor(logging.DEBUG):
        log.debug("  Directory contents:")
        for entry in sorted(vortex_dir.iterdir()):
            kind = "dir" if entry.is_dir() else f"file ({entry.stat().st_size} bytes)"
            log.debug("    %s  [%s]", entry.name, kind)

    print("  Reading LevelDB state...")
    return _read_leveldb(vortex_dir)


# ---------------------------------------------------------------------------
# Auto-detect Vortex data directory
# ---------------------------------------------------------------------------

def _parse_steam_library_folders() -> List[Path]:
    """
    Parse Steam's libraryfolders.vdf to find all Steam library paths
    (including libraries on secondary drives).
    Returns a list of steamapps/compatdata directories.
    """
    vdf_candidates = [
        Path.home() / ".local/share/Steam/steamapps/libraryfolders.vdf",
        Path.home() / ".steam/steam/steamapps/libraryfolders.vdf",
        Path.home() / ".var/app/com.valvesoftware.Steam/data/Steam/steamapps/libraryfolders.vdf",
        Path.home() / "snap/steam/common/.local/share/Steam/steamapps/libraryfolders.vdf",
    ]
    compat_dirs: List[Path] = []
    for vdf_path in vdf_candidates:
        if not vdf_path.is_file():
            continue
        try:
            text = vdf_path.read_text(errors='replace')
            # libraryfolders.vdf has lines like:  "path"  "/mnt/games/SteamLibrary"
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                lib_path = Path(match.group(1)) / "steamapps" / "compatdata"
                if lib_path.is_dir() and lib_path not in compat_dirs:
                    compat_dirs.append(lib_path)
                    log.debug("  Steam library: %s", lib_path)
        except OSError as e:
            log.debug("  Could not read %s: %s", vdf_path, e)
    return compat_dirs


def _search_prefix_for_vortex(prefix: Path, results: List[Path]):
    """Given a Wine/Proton prefix root, search for Vortex AppData inside it."""
    users_dir = prefix / "drive_c" / "users"
    if not users_dir.is_dir():
        # Proton puts pfx/ in front
        users_dir = prefix / "pfx" / "drive_c" / "users"
    if not users_dir.is_dir():
        return
    for user_dir in users_dir.iterdir():
        if not user_dir.is_dir():
            continue
        vd = user_dir / "AppData" / "Roaming" / "Vortex"
        if vd.is_dir() and vd not in results:
            results.append(vd)
            log.debug("  Found Vortex dir: %s", vd)


SKIP_DIRS = frozenset({
    ".cache", ".local/share/Trash", "node_modules", "__pycache__",
    ".git", ".svn", ".hg", ".cargo", ".rustup", ".npm", ".nvm",
    ".gradle", ".m2", ".vscode", ".config/chromium", ".config/google-chrome",
    ".thumbnails", ".mozilla",
})

# Dot-dirs that we *do* want to enter during the fallback scan
ALLOW_DOT_DIRS = frozenset({
    ".wine", ".steam", ".local", ".var",
})


def _bounded_search(root: Path, suffix: str, results: List[Path],
                    max_depth: int = 8, _depth: int = 0):
    """Walk *root* up to *max_depth* levels looking for *suffix* sub-path.

    Unlike ``Path.glob('**/')``, this never follows symlinks into huge
    trees and skips known-large directories (Steam depots, caches, etc.).
    """
    if _depth > max_depth:
        return
    target = root / suffix
    if target.is_dir() and target not in results:
        results.append(target)
        log.debug("    Found (broad scan): %s", target)
        return  # no need to go deeper inside a hit
    try:
        for child in root.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            name = child.name
            # Skip well-known huge/irrelevant trees
            if name.startswith('.') and name not in ALLOW_DOT_DIRS:
                continue
            try:
                rel = str(child.relative_to(Path.home()))
                if rel in SKIP_DIRS:
                    continue
            except ValueError:
                pass
            _bounded_search(child, suffix, results, max_depth, _depth + 1)
    except PermissionError:
        pass


def find_vortex_dirs() -> List[Path]:
    """Search common Wine/Proton prefixes for Vortex AppData."""
    results: List[Path] = []

    # 1. Direct Wine prefix (e.g. ~/.wine)
    wine_home = Path.home() / ".wine"
    if wine_home.is_dir():
        log.debug("  Checking plain Wine prefix: %s", wine_home)
        _search_prefix_for_vortex(wine_home, results)

    # 2. All known Proton compatdata locations (native, symlink, Flatpak, Snap)
    compat_roots = [p for p in COMMON_WINE_PREFIXES if "compatdata" in str(p)]

    # 3. Also discover libraries from libraryfolders.vdf (secondary drives)
    compat_roots.extend(_parse_steam_library_folders())

    # Deduplicate (resolve symlinks)
    seen_real: set = set()
    unique_compat: List[Path] = []
    for cr in compat_roots:
        try:
            real = cr.resolve()
        except OSError:
            real = cr
        if real not in seen_real and cr.is_dir():
            seen_real.add(real)
            unique_compat.append(cr)

    for compat_root in unique_compat:
        log.debug("  Scanning Proton compatdata: %s", compat_root)
        try:
            for compat in compat_root.iterdir():
                if not compat.is_dir():
                    continue
                _search_prefix_for_vortex(compat, results)
        except PermissionError:
            log.debug("    Permission denied: %s", compat_root)

    # 4. Scan WINEPREFIX env var
    wp = os.environ.get("WINEPREFIX")
    if wp:
        log.debug("  Checking $WINEPREFIX: %s", wp)
        _search_prefix_for_vortex(Path(wp), results)

    # 5. SteamTinkerLaunch (STL) — stores Vortex in its own compatdata prefix
    stl_vortex = Path.home() / ".config/steamtinkerlaunch/vortex/compatdata"
    if stl_vortex.is_dir():
        log.debug("  Checking SteamTinkerLaunch prefix: %s", stl_vortex)
        _search_prefix_for_vortex(stl_vortex, results)

    # 6. Lutris prefixes
    lutris_dirs = [
        Path.home() / ".local/share/lutris/runners/wine",
        Path.home() / ".local/share/Games",
        Path.home() / "Games",
    ]
    for lutris_root in lutris_dirs:
        if not lutris_root.is_dir():
            continue
        log.debug("  Scanning Lutris/Games dir: %s", lutris_root)
        try:
            for child in lutris_root.iterdir():
                if child.is_dir():
                    _search_prefix_for_vortex(child, results)
        except PermissionError:
            pass

    # 7. Bounded fallback: scan home with a depth limit (no **/ glob!)
    if not results:
        log.debug("  No Vortex dir found yet, running bounded home scan (max depth 8)...")
        _bounded_search(Path.home(), "AppData/Roaming/Vortex", results, max_depth=8)

    return results


# ---------------------------------------------------------------------------
# Extract mod data from Vortex state
# ---------------------------------------------------------------------------

def extract_mods(state: dict, game_id: str) -> Dict[str, dict]:
    """Extract mod entries for a given game from the Vortex state tree."""
    # Navigate: persistent → mods → <gameId>
    persistent = state.get("persistent", state)
    mods_root = persistent.get("mods", {})
    game_mods = mods_root.get(game_id, {})

    if not game_mods:
        # Try case-insensitive match
        for k, v in mods_root.items():
            if k.lower() == game_id.lower():
                game_mods = v
                break

    print(f"  Found {len(game_mods)} mods for game '{game_id}'")
    return game_mods


def extract_profiles(state: dict, game_id: str) -> Dict[str, dict]:
    """Extract profiles (contain enabled/disabled mod state)."""
    persistent = state.get("persistent", state)
    profiles = persistent.get("profiles", {})

    game_profiles = {}
    for pid, pdata in profiles.items():
        if isinstance(pdata, dict):
            gid = pdata.get("gameId", "")
            if gid.lower() == game_id.lower():
                game_profiles[pid] = pdata

    print(f"  Found {len(game_profiles)} profile(s) for game '{game_id}'")
    return game_profiles


def extract_downloads(state: dict) -> Dict[str, dict]:
    """Extract download records (archive file paths, Nexus IDs, etc.)."""
    persistent = state.get("persistent", state)
    downloads = persistent.get("downloads", {}).get("files", {})
    print(f"  Found {len(downloads)} download record(s)")
    return downloads


def extract_load_order(state: dict, game_id: str) -> list:
    """Extract plugin load order if present."""
    persistent = state.get("persistent", state)
    # Vortex stores load order in various keys depending on version
    lo = persistent.get("loadOrder", {})
    if isinstance(lo, dict):
        game_lo = lo.get(game_id, lo)
        if isinstance(game_lo, list):
            return game_lo
        elif isinstance(game_lo, dict):
            # Might be { "pluginName": { "enabled": true, "loadOrder": N }, ... }
            items = []
            for name, info in game_lo.items():
                if isinstance(info, dict):
                    items.append({
                        "name": name,
                        "enabled": info.get("enabled", True),
                        "loadOrder": info.get("loadOrder", 9999),
                    })
                else:
                    items.append({"name": name, "enabled": True, "loadOrder": 9999})
            items.sort(key=lambda x: x.get("loadOrder", 9999))
            return items
    return []


def extract_categories(state: dict, game_id: str) -> Dict[str, str]:
    """Extract Nexus category ID → name mapping for a game.

    Stored in ``persistent.categories.<gameId>``.
    Returns a dict mapping category ID (as string) to the category name.
    """
    persistent = state.get("persistent", state)
    cats = persistent.get("categories", {}).get(game_id, {})
    result: Dict[str, str] = {}
    for cid, cdata in cats.items():
        if isinstance(cdata, dict) and "name" in cdata:
            result[str(cid)] = cdata["name"]
    return result


def build_limo_manual_tags(
    vortex_mods: Dict[str, dict],
    categories: Dict[str, str],
    mod_metadata: list,
) -> List[dict]:
    """Build Limo manual-tag entries from Vortex Nexus categories.

    Each Vortex mod has an ``attributes.category`` (int or str) referencing
    a Nexus category.  We resolve the category name via *categories* and
    group all Limo mod IDs that share the same category into a single
    manual tag.

    Args:
        vortex_mods: Vortex mod dict (vortex_id → mod data).
        categories: Category-id-to-name mapping (from :func:`extract_categories`).
        mod_metadata: List of ``(limo_mod_id, is_root, enabled, vortex_id)``
            tuples produced by :func:`write_limo_database`.

    Returns:
        A list of Limo manual-tag dicts ``{"name": str, "mod_ids": [int, ...]}``.
    """
    # tag_name → set of limo mod ids
    tag_map: Dict[str, list] = {}
    for limo_id, _is_root, _enabled, vortex_id in mod_metadata:
        attrs = vortex_mods.get(vortex_id, {}).get("attributes", {})
        cat = attrs.get("category")
        if cat is None:
            continue
        # Category can be an int, a string number, or comma-separated IDs
        cat_ids: List[str] = []
        for part in str(cat).split(","):
            part = part.strip()
            if part:
                try:
                    cat_ids.append(str(int(part)))
                except ValueError:
                    continue
        for cid in cat_ids:
            cat_name = categories.get(cid)
            if cat_name:
                tag_map.setdefault(cat_name, []).append(limo_id)

    return [
        {"name": name, "mod_ids": ids}
        for name, ids in sorted(tag_map.items())
    ]


def extract_tools(state: dict, game_id: str) -> Dict[str, dict]:
    """Extract dashboard tools for a game from Vortex state.

    These are stored in settings.gameMode.discovered.<gameId>.tools.
    """
    discovered = (state.get("settings", {})
                  .get("gameMode", {})
                  .get("discovered", {})
                  .get(game_id, {}))
    tools = discovered.get("tools", {})
    if not isinstance(tools, dict):
        tools = {}
    print(f"  Found {len(tools)} dashboard tool(s) for game '{game_id}'")
    return tools


def _wine_path_to_linux(wine_path: str) -> str:
    """Convert a Wine Z:-drive path to a native Linux path.

    E.g. ``Z:\\home\\mac\\Games\\Skyrim\\foo.exe`` → ``/home/mac/Games/Skyrim/foo.exe``
    """
    p = wine_path.replace("\\", "/")
    # Strip Z: or z: drive letter (Wine's mapping of /)
    p = re.sub(r'^[Zz]:', '', p)
    return p


def _resolve_case_insensitive(path: str) -> str:
    """Resolve a Linux path using case-insensitive matching per component.

    Wine/Windows paths are case-insensitive.  When converted to Linux paths,
    directory or file names may differ in casing from what exists on the
    filesystem.  This function walks each path component and falls back to
    a case-insensitive match when the exact name is not found.

    Raises ``FileNotFoundError`` if any component cannot be resolved.
    """
    parts = Path(path).parts
    if not parts:
        raise FileNotFoundError(f"Empty path: {path!r}")

    resolved = Path(parts[0])  # Root '/'
    for part in parts[1:]:
        candidate = resolved / part
        if candidate.exists():
            resolved = candidate
            continue

        # Case-insensitive search
        if not resolved.is_dir():
            raise FileNotFoundError(
                f"Cannot resolve '{path}': '{resolved}' is not a directory"
            )

        lower_part = part.lower()
        matches = [
            entry.name for entry in resolved.iterdir()
            if entry.name.lower() == lower_part
        ]

        if len(matches) == 1:
            resolved = resolved / matches[0]
        elif len(matches) > 1:
            raise FileNotFoundError(
                f"Ambiguous case-insensitive match for '{part}' in "
                f"'{resolved}': {matches}"
            )
        else:
            raise FileNotFoundError(
                f"Cannot resolve '{path}': no match for '{part}' in "
                f"'{resolved}'"
            )

    return str(resolved)


def _extract_steam_app_id(state: dict, game_id: str) -> int:
    """Extract the Steam app ID for a game from Vortex's discovered info."""
    discovered = (state.get("settings", {})
                  .get("gameMode", {})
                  .get("discovered", {})
                  .get(game_id, {}))
    env = discovered.get("environment", {})
    try:
        return int(env.get("SteamAPPId", 0))
    except (ValueError, TypeError):
        return 0


def _find_steam_dir() -> Optional[Path]:
    """Locate the Steam installation root directory."""
    candidates = [
        Path.home() / ".steam" / "debian-installation",
        Path.home() / ".steam" / "steam",
        Path.home() / ".local" / "share" / "Steam",
        Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam",
        Path.home() / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
    ]
    for p in candidates:
        if (p / "config" / "config.vdf").is_file():
            return p
    return None


def _get_compat_tool_name(steam_dir: Path, steam_app_id: int) -> str:
    """Read Steam's CompatToolMapping to find the compat tool for a game.

    Returns the compat tool name (e.g. ``"Proton-stl"``, ``"proton_9"``),
    or an empty string if no mapping is found.
    """
    config_vdf = steam_dir / "config" / "config.vdf"
    try:
        text = config_vdf.read_text(errors="replace")
    except OSError:
        return ""

    # CompatToolMapping section has entries like:
    #     "489830"
    #     {
    #         "name"   "Proton-stl"
    pattern = re.compile(
        rf'"{steam_app_id}"\s*\{{\s*"name"\s+"([^"]+)"',
        re.DOTALL,
    )
    m = pattern.search(text)
    return m.group(1) if m else ""


def _find_available_proton_versions(steam_dir: Path) -> List[str]:
    """Return names of installed Proton versions that protontricks supports.

    Reads ``appmanifest_*.acf`` files in ``<steam>/steamapps/`` looking for
    apps whose ``installdir`` directory contains a ``proton`` executable.
    Returns the ``name`` field from those manifests — this is the identifier
    that ``protontricks`` uses (which may differ from the directory name,
    e.g. manifest ``"Proton Experimental"`` vs directory
    ``"Proton - Experimental"``).
    """
    steamapps = steam_dir / "steamapps"
    if not steamapps.is_dir():
        return []

    versions: List[str] = []
    for acf in sorted(steamapps.glob("appmanifest_*.acf")):
        try:
            text = acf.read_text(errors="replace")
        except OSError:
            continue

        name_m = re.search(r'"name"\s+"([^"]+)"', text)
        installdir_m = re.search(r'"installdir"\s+"([^"]+)"', text)
        if not name_m or not installdir_m:
            continue

        install_path = steamapps / "common" / installdir_m.group(1)
        if (install_path / "proton").is_file():
            versions.append(name_m.group(1))

    return versions


def _detect_proton_for_protontricks(
    steam_app_id: int,
) -> str:
    """Detect a Proton version suitable for ``protontricks-launch``.

    If the game's configured compatibility tool in Steam is a standard
    Proton installation (e.g. ``"Proton Experimental"``), protontricks
    can find it automatically and an empty string is returned.

    If the compat tool is something protontricks doesn't support (e.g.
    SteamTinkerLaunch's ``"Proton-stl"``), this function picks the first
    available standard Proton installation so it can be passed via the
    ``PROTON_VERSION`` environment variable.

    Returns the Proton version name, or an empty string if auto-detection
    is expected to work.
    """
    steam_dir = _find_steam_dir()
    if steam_dir is None:
        log.warning("  Could not find Steam directory; "
                    "cannot auto-detect Proton version for protontricks")
        return ""

    compat_tool = _get_compat_tool_name(steam_dir, steam_app_id)
    if not compat_tool:
        log.debug("  No CompatToolMapping entry for app %d", steam_app_id)
        return ""

    available = _find_available_proton_versions(steam_dir)
    log.debug("  Compat tool for app %d: %s", steam_app_id, compat_tool)
    log.debug("  Available Proton versions: %s", available)

    if compat_tool in available:
        # protontricks can find this version on its own
        return ""

    if not available:
        log.warning("  Compat tool '%s' is not supported by protontricks "
                    "and no standard Proton installations were found",
                    compat_tool)
        return ""

    chosen = available[0]
    print(f"  ⚠️  Compat tool '{compat_tool}' is not supported by protontricks; "
          f"using '{chosen}' instead")
    return chosen


def build_limo_tools(
    vortex_tools: Dict[str, dict],
    steam_app_id: int,
    proton_version: str = "",
) -> List[dict]:
    """Convert Vortex dashboard tools to Limo tool entries.

    Vortex tools have Wine paths; Limo needs Linux paths and a runtime
    specification.  We use protontricks (runtime=2) with the game's Steam
    app ID so the tools run inside the correct Proton prefix.

    If *proton_version* is non-empty, a ``PROTON_VERSION`` environment
    variable is added to each tool so that ``protontricks-launch`` uses
    the specified Proton installation instead of the game's configured
    compatibility tool (which may not be supported by protontricks).
    """
    env_vars: List[dict] = []
    if proton_version:
        env_vars = [{"variable": "PROTON_VERSION", "value": proton_version}]

    limo_tools: List[dict] = []
    for _tid, tdata in vortex_tools.items():
        if not isinstance(tdata, dict):
            continue
        name = tdata.get("name") or tdata.get("id", "")

        # Convert Wine path to Linux and resolve case
        wine_path = tdata.get("path", "")
        linux_path = _wine_path_to_linux(wine_path) if wine_path else ""
        if linux_path:
            linux_path = _resolve_case_insensitive(linux_path)

        # Build arguments from Vortex parameters list
        params = tdata.get("parameters", [])
        if isinstance(params, list):
            arguments = " ".join(str(p) for p in params if p)
        else:
            arguments = ""

        working_dir = tdata.get("workingDirectory", "")
        if working_dir:
            working_dir = _wine_path_to_linux(working_dir)
            working_dir = _resolve_case_insensitive(working_dir)

        limo_tools.append({
            "name": name,
            "icon_path": "",
            "executable_path": linux_path,
            "runtime": 2,  # protontricks
            "use_flatpak_runtime": False,
            "prefix_path": "",
            "steam_app_id": steam_app_id,
            "working_directory": working_dir,
            "environment_variables": list(env_vars),
            "arguments": arguments,
            "protontricks_arguments": "",
            "command": "",
        })
        log.debug("  🔧 Tool: %s → %s", name, linux_path)

    return limo_tools


# ---------------------------------------------------------------------------
# Build Limo database (lmm_mods.json) from Vortex state
# ---------------------------------------------------------------------------

def _find_limo_staging_dirs() -> List[Path]:
    """Read Limo's config to find registered staging directories."""
    # Limo stores staging dirs in ~/.config/Limo.conf (QSettings INI format)
    conf_path = Path.home() / ".config" / "Limo.conf"
    if not conf_path.is_file():
        raise FileNotFoundError(
            f"Limo config not found at {conf_path} — is Limo installed?"
        )

    dirs: List[Path] = []
    in_staging = False
    with open(conf_path) as f:
        for line in f:
            line = line.strip()
            if line == "[staging_directories]":
                in_staging = True
                continue
            if line.startswith("[") and in_staging:
                break
            if in_staging and "=" in line:
                key, val = line.split("=", 1)
                if key.strip() != "size":
                    p = Path(val.strip())
                    if p.is_dir():
                        dirs.append(p)
    return dirs


def _read_limo_config(staging_dir: Path) -> dict:
    """Read the existing lmm_mods.json from a Limo staging directory."""
    config_path = staging_dir / "lmm_mods.json"
    if not config_path.is_file():
        raise FileNotFoundError(
            f"No lmm_mods.json found in {staging_dir} — "
            "create the app and deployers in Limo's UI first"
        )
    with open(config_path) as f:
        return json.load(f)


def _find_deployer_index(limo_config: dict, deployer_name: str) -> int:
    """Find a deployer by name in the Limo config. Returns its index."""
    for i, d in enumerate(limo_config.get("deployers", [])):
        if d.get("name") == deployer_name:
            return i
    raise KeyError(
        f"Deployer '{deployer_name}' not found in Limo config. "
        f"Available: {[d['name'] for d in limo_config.get('deployers', [])]}"
    )


def _next_mod_id(limo_config: dict) -> int:
    """Return the next available mod ID (max existing + 1, or 0)."""
    existing = limo_config.get("installed_mods", [])
    if not existing:
        return 0
    return max(m["id"] for m in existing) + 1


# Map Vortex game IDs to Nexus Mods URL slugs
NEXUS_GAME_SLUGS = {
    "skyrimse": "skyrimspecialedition",
    "skyrim": "skyrim",
    "fallout4": "fallout4",
    "fallout4vr": "fallout4",
    "skyrimvr": "skyrimspecialedition",
    "starfield": "starfield",
    "oblivion": "oblivion",
    "morrowind": "morrowind",
    "fallout3": "fallout3",
    "falloutnv": "newvegas",
    "baldursgate3": "baldursgate3",
    "witcher3": "witcher3",
    "stardewvalley": "stardewvalley",
    "enderalse": "enderalspecialedition",
}


def _compute_dir_size(path: Path) -> int:
    """Compute total size of all files in a directory tree."""
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file() and not entry.is_symlink():
                total += entry.stat().st_size
    except OSError:
        pass
    return total


def _topological_sort_mods(
    mod_ids: List[str],
    vortex_mods: Dict[str, dict],
) -> List[str]:
    """Sort mod IDs based on Vortex 'before'/'after' rules.

    In Limo, later entries in the deployer loadorder overwrite earlier ones.
    Vortex rules:
      - 'before': this mod loads before the referenced mod
                  → this mod should appear EARLIER in the list
      - 'after':  this mod loads after the referenced mod
                  → this mod should appear LATER in the list

    Returns the sorted list.  Ties are broken alphabetically by mod name.
    Cycles (contradictory rules) are broken gracefully.
    """
    id_set = set(mod_ids)

    # Build adjacency: edges[a].add(b) means "a must come before b"
    edges: Dict[str, set] = {mid: set() for mid in mod_ids}
    in_degree: Dict[str, int] = {mid: 0 for mid in mod_ids}

    for mid in mod_ids:
        mod_data = vortex_mods.get(mid)
        if not isinstance(mod_data, dict):
            continue
        for rule in mod_data.get("rules", []):
            if not isinstance(rule, dict):
                continue
            rule_type = rule.get("type", "")
            ref = rule.get("reference", {})
            if not isinstance(ref, dict):
                continue
            ref_id = ref.get("id", "")
            if ref_id not in id_set:
                continue

            if rule_type == "before":
                # mid loads before ref_id → mid comes earlier
                if ref_id not in edges[mid]:
                    edges[mid].add(ref_id)
                    in_degree[ref_id] += 1
            elif rule_type == "after":
                # mid loads after ref_id → ref_id comes earlier
                if mid not in edges[ref_id]:
                    edges[ref_id].add(mid)
                    in_degree[mid] += 1

    # Kahn's algorithm with alphabetical tie-breaking
    # Use mod name for stable, deterministic ordering
    def sort_key(mid: str) -> str:
        m = vortex_mods.get(mid, {})
        if isinstance(m, dict):
            return (m.get("attributes", {}).get("name") or mid).lower()
        return mid.lower()

    queue = sorted(
        [mid for mid in mod_ids if in_degree[mid] == 0],
        key=sort_key,
    )
    result: List[str] = []

    while queue:
        node = queue.pop(0)
        result.append(node)
        for neighbor in sorted(edges[node], key=sort_key):
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)
        # Keep queue sorted for deterministic ordering
        queue.sort(key=sort_key)

    # If there are remaining nodes (cycles), append them alphabetically
    if len(result) < len(mod_ids):
        remaining = [mid for mid in mod_ids if mid not in set(result)]
        remaining.sort(key=sort_key)
        log.warning(
            "  ⚠  %d mods have circular rules — appending at end",
            len(remaining),
        )
        result.extend(remaining)

    return result


def build_limo_mod_entry(
    mod_id: int,
    vortex_mod: dict,
    staging_path: Path,
) -> dict:
    """Build a single Limo installed_mods entry from Vortex mod data."""
    attrs = vortex_mod.get("attributes", {})

    # Parse install time
    install_time_str = attrs.get("installTime", "")
    try:
        import datetime
        dt = datetime.datetime.fromisoformat(install_time_str.replace("Z", "+00:00"))
        install_time = int(dt.timestamp())
    except (ValueError, TypeError, AttributeError):
        install_time = int(time.time())

    # Nexus metadata
    nexus_mod_id = attrs.get("modId", -1)
    nexus_file_id = attrs.get("fileId", -1)
    source = attrs.get("source", "")
    remote_type = 1 if source == "nexus" else 0

    # Build remote URL
    remote_source = ""
    if remote_type == 1:
        # Nexus mod: prefer the homepage attribute (already a valid URL)
        homepage = attrs.get("homepage", "")
        if homepage and "nexusmods.com" in homepage:
            remote_source = homepage.rstrip("/")
        elif nexus_mod_id and nexus_mod_id != -1:
            # Construct URL using proper Nexus slug
            download_game = attrs.get("downloadGame", "")
            slug = NEXUS_GAME_SLUGS.get(download_game, download_game)
            if slug:
                remote_source = f"https://www.nexusmods.com/{slug}/mods/{nexus_mod_id}"
    elif source == "website":
        # Non-Nexus source: use the manually configured URL
        remote_source = attrs.get("url", "") or attrs.get("homepage", "")

    # Installer type — Vortex records this in installerChoices.type
    installer_choices = attrs.get("installerChoices", {})
    if isinstance(installer_choices, dict) and installer_choices.get("type") == "fomod":
        installer = "Fomod Installer"
    else:
        installer = "Simple Installer"

    # Size
    size_on_disk = _compute_dir_size(staging_path) if staging_path.is_dir() else 0

    return {
        "id": mod_id,
        "name": (attrs.get("logicalFileName")
                 or attrs.get("name")
                 or attrs.get("customFileName")
                 or vortex_mod.get("id", f"mod-{mod_id}")),
        "version": attrs.get("version") or attrs.get("modVersion") or "",
        "install_time": install_time,
        "local_source": str(staging_path),
        "remote_source": remote_source,
        "remote_update_time": attrs.get("uploadedTimestamp", 0) or 0,
        "size_on_disk": size_on_disk,
        "suppress_update_time": 0,
        "remote_mod_id": nexus_mod_id if nexus_mod_id else -1,
        "remote_file_id": nexus_file_id if nexus_file_id else -1,
        "remote_type": remote_type,
        "installer": installer,
    }


def _build_version_groups(
    installed_mods: List[dict],
    mod_enabled_map: Dict[int, bool],
) -> List[dict]:
    """Group mods that share the same Nexus mod ID *and* name into Limo version groups.

    A single Nexus mod page often has multiple distinct files (main, patch,
    optional).  Only mods with the same ``remote_mod_id`` **and** ``name``
    are true version duplicates (re-downloads of the same file).

    Only groups with a valid remote_mod_id (not -1) and at least 2 members
    are kept.  Groups where more than one member is enabled are skipped
    entirely — if the user has multiple versions actively enabled, they
    intend to use them independently.  The active member is the enabled mod
    with the latest install_time; if none is enabled, the latest is picked.

    Returns a list of group dicts:
        [{"members": [id1, id2], "active_member": id1}, ...]
    """
    # Group by (remote_mod_id, name) to avoid merging different files
    # from the same Nexus mod page
    nexus_groups: Dict[Tuple[int, str], List[dict]] = {}
    for mod in installed_mods:
        rmid = mod.get("remote_mod_id", -1)
        if rmid and rmid != -1:
            key = (rmid, mod.get("name", ""))
            nexus_groups.setdefault(key, []).append(mod)

    groups: List[dict] = []
    for _key, members in nexus_groups.items():
        if len(members) < 2:
            continue

        # Skip group if more than one member is enabled — the user is
        # using these mods independently (e.g. base + 4K textures).
        enabled_count = sum(
            1 for m in members if mod_enabled_map.get(m["id"], False)
        )
        if enabled_count > 1:
            continue

        member_ids = [m["id"] for m in members]

        # Pick active member: prefer enabled mod with latest install_time
        active = None
        for m in members:
            if mod_enabled_map.get(m["id"], False):
                if active is None or m.get("install_time", 0) > active.get("install_time", 0):
                    active = m
        if active is None:
            # No enabled member — pick latest install time
            active = max(members, key=lambda m: m.get("install_time", 0))

        groups.append({
            "members": member_ids,
            "active_member": active["id"],
        })

    return groups


def write_limo_database(
    limo_config: dict,
    staging_dir: Path,
    vortex_mods: Dict[str, dict],
    vortex_staging_dir: Path,
    mod_state: dict,
    data_deployer_idx: int,
    root_deployer_idx: int,
    vortex_profile_name: str = "",
    categories: Optional[Dict[str, str]] = None,
    dry_run: bool = False,
) -> Tuple[int, int, int]:
    """Write Vortex mods into a Limo lmm_mods.json + create staging symlinks.

    Returns (total_imported, data_count, root_count).
    """
    next_id = _next_mod_id(limo_config)
    installed_mods = list(limo_config.get("installed_mods", []))

    # Build loadorder entries per deployer per profile
    n_profiles = len(limo_config.get("profiles", [{"name": "Default"}]))
    deployers = limo_config.get("deployers", [])

    # Rename profiles to match the Vortex profile name
    if vortex_profile_name:
        for p in limo_config.get("profiles", []):
            p["name"] = vortex_profile_name
        for d in deployers:
            for dp in d.get("profiles", []):
                dp["name"] = vortex_profile_name

    # Initialise loadorder lists for the target deployers if empty
    for idx in (data_deployer_idx, root_deployer_idx):
        depl = deployers[idx]
        if "profiles" not in depl:
            depl["profiles"] = []
        while len(depl["profiles"]) < n_profiles:
            profile_name = limo_config["profiles"][len(depl["profiles"])]["name"]
            depl["profiles"].append({"name": profile_name, "loadorder": []})

    total = 0
    data_count = 0
    root_count = 0

    # Filter to installable mods first
    installable_ids = [
        mid for mid, mdata in vortex_mods.items()
        if isinstance(mdata, dict)
        and mdata.get("state") == "installed"
        and mdata.get("installationPath", "")
        and (vortex_staging_dir / mdata["installationPath"]).is_dir()
    ]

    # Topological sort using Vortex rules (before/after)
    sorted_ids = _topological_sort_mods(installable_ids, vortex_mods)
    sorted_mods = [(mid, vortex_mods[mid]) for mid in sorted_ids]

    # --- First pass: build all mod entries and track metadata ---------
    # Each tuple: (limo_mod_id, is_root, enabled, vortex_id)
    mod_metadata: List[Tuple[int, bool, bool, str]] = []
    new_entries: List[dict] = []

    for vortex_id, mod_data in sorted_mods:
        install_path = mod_data["installationPath"]
        src = vortex_staging_dir / install_path

        mod_id = next_id
        next_id += 1
        enabled = _is_mod_enabled(vortex_id, mod_state)
        mod_type = mod_data.get("type", "")
        is_root = (mod_type == "dinput")

        attrs = mod_data.get("attributes", {})
        mod_name = (attrs.get("logicalFileName")
                    or attrs.get("name")
                    or attrs.get("customFileName")
                    or vortex_id)

        if not dry_run:
            # Create symlink: staging_dir/<id> → vortex staging path
            link_path = staging_dir / str(mod_id)
            if not link_path.exists():
                os.symlink(str(src), str(link_path))

            entry = build_limo_mod_entry(mod_id, mod_data, src)
            new_entries.append(entry)

        mod_metadata.append((mod_id, is_root, enabled, vortex_id))

        status = "✅" if enabled else "  "
        target = "Root" if is_root else "Data"
        log.debug("  %s [%d] %s → %s", status, mod_id, mod_name, target)
        total += 1
        if is_root:
            root_count += 1
        else:
            data_count += 1

    # --- Build version groups from new entries ------------------------
    mod_enabled_map = {mm[0]: mm[2] for mm in mod_metadata}

    if not dry_run:
        groups = _build_version_groups(new_entries, mod_enabled_map)
    else:
        # Dry-run: build lightweight entries just for grouping
        dry_entries = []
        for mod_id, _is_root, _enabled, vid in mod_metadata:
            attrs = vortex_mods.get(vid, {}).get("attributes", {})
            dry_entries.append({
                "id": mod_id,
                "name": (attrs.get("logicalFileName")
                         or attrs.get("name")
                         or attrs.get("customFileName")
                         or vid),
                "remote_mod_id": attrs.get("modId", -1) or -1,
                "install_time": 0,
            })
        groups = _build_version_groups(dry_entries, mod_enabled_map)

    # IDs that are non-active group members (excluded from loadorder)
    non_active_ids: set = set()
    for g in groups:
        for mid in g["members"]:
            if mid != g["active_member"]:
                non_active_ids.add(mid)

    if groups:
        grouped_count = sum(len(g["members"]) for g in groups)
        log.debug(
            "  📦 %d version group(s) covering %d mods",
            len(groups), grouped_count,
        )

    # --- Build manual tags from Vortex categories -----------------
    manual_tags: List[dict] = []
    if categories:
        manual_tags = build_limo_manual_tags(
            vortex_mods, categories, mod_metadata,
        )
        if manual_tags:
            log.debug(
                "  🏷️  %d manual tag(s) covering %d mod assignments",
                len(manual_tags),
                sum(len(t["mod_ids"]) for t in manual_tags),
            )

    # Always store tags in limo_config so callers can inspect them
    if manual_tags:
        existing_tags = limo_config.get("manual_tags", [])
        existing_tags.extend(manual_tags)
        limo_config["manual_tags"] = existing_tags

    if not dry_run:
        installed_mods.extend(new_entries)
        limo_config["installed_mods"] = installed_mods

        # Merge new groups with any existing ones
        existing_groups = limo_config.get("groups", [])
        existing_groups.extend(groups)
        limo_config["groups"] = existing_groups

        # --- Build loadorder (skip non-active group members) ----------
        data_loadorders = [
            deployers[data_deployer_idx]["profiles"][p].setdefault("loadorder", [])
            for p in range(n_profiles)
        ]
        root_loadorders = [
            deployers[root_deployer_idx]["profiles"][p].setdefault("loadorder", [])
            for p in range(n_profiles)
        ]

        for mod_id, is_root, enabled, _vid in mod_metadata:
            if mod_id in non_active_ids:
                continue
            lo_entry = {"id": mod_id, "enabled": enabled}
            if is_root:
                for lo in root_loadorders:
                    lo.append(lo_entry)
            else:
                for lo in data_loadorders:
                    lo.append(lo_entry)

        config_path = staging_dir / "lmm_mods.json"
        with open(config_path, "w") as f:
            json.dump(limo_config, f, indent=2)
        print(f"  💾 Wrote {config_path}")

    return total, data_count, root_count


def _is_mod_enabled(mod_id: str, mod_state: dict) -> bool:
    """Check if a mod is enabled in the Vortex profile mod state."""
    ms = mod_state.get(mod_id, {})
    if isinstance(ms, dict):
        return bool(ms.get("enabled", False))
    return bool(ms)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def detect_games(state: dict) -> List[str]:
    """Detect which games have mod data in the state."""
    persistent = state.get("persistent", state)
    mods_root = persistent.get("mods", {})
    games = []
    for gid, gdata in mods_root.items():
        if isinstance(gdata, dict) and len(gdata) > 0:
            count = len(gdata)
            label = GAME_IDS.get(gid, gid)
            games.append((gid, label, count))
    return sorted(games, key=lambda x: -x[2])


def main():
    parser = argparse.ArgumentParser(
        description="Migrate mods from Vortex (Wine) directly into Limo's database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--vortex-data", "-v", type=Path,
                        help="Path to Vortex AppData dir (auto-detected if omitted)")
    parser.add_argument("--game", "-g", type=str,
                        help="Game ID (e.g. skyrimse, fallout4). Auto-detected if omitted.")
    parser.add_argument("--profile", type=str, default=None,
                        help="Vortex profile name to use (default: profile with most enabled mods)")
    parser.add_argument("--limo-staging", type=Path, default=None,
                        help="Limo staging directory (auto-detected from Limo.conf if omitted)")
    parser.add_argument("--data-deployer", type=str, default="Data",
                        help="Limo deployer name for Data-level mods (default: Data)")
    parser.add_argument("--root-deployer", type=str, default="Root",
                        help="Limo deployer name for root-level mods (default: Root)")
    parser.add_argument("--auto", action="store_true",
                        help="Auto-detect everything and run non-interactively")
    parser.add_argument("--dry-run", action="store_true",
                        help="Don't write any files, just show what would be done")
    parser.add_argument("--dump-state", action="store_true",
                        help="Dump the raw Vortex state to state_dump.json (for debugging)")
    parser.add_argument("--debug", action="store_true",
                        help="Enable verbose debug output")
    args = parser.parse_args()

    # --- Configure logging ---
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(message)s",
    )

    print("=" * 60)
    print("  Vortex → Limo Migration Tool")
    print("=" * 60)

    # --- Find Vortex data ---
    vortex_dir = args.vortex_data
    if not vortex_dir:
        print("\n🔍 Auto-detecting Vortex data directory...")
        found = find_vortex_dirs()
        if not found:
            print("❌ No Vortex data directory found.")
            print("   Use --vortex-data to specify the path manually.")
            print("   Typically: <wine_prefix>/drive_c/users/<user>/AppData/Roaming/Vortex")
            sys.exit(1)
        if len(found) == 1:
            vortex_dir = found[0]
            print(f"  Found: {vortex_dir}")
        else:
            print("  Found multiple Vortex directories:")
            for i, d in enumerate(found):
                print(f"    [{i+1}] {d}")
            if args.auto:
                vortex_dir = found[0]
                print(f"  Auto-selecting: {vortex_dir}")
            else:
                choice = input("  Select [1]: ").strip() or "1"
                vortex_dir = found[int(choice) - 1]

    if not vortex_dir.is_dir():
        print(f"❌ Directory does not exist: {vortex_dir}")
        sys.exit(1)

    # --- Load Vortex state ---
    state = load_vortex_state(vortex_dir)

    if args.dump_state:
        dump_path = Path("state_dump.json")
        with open(dump_path, "w") as f:
            json.dump(state, f, indent=2, default=str)
        print(f"\n📋 Dumped raw state to {dump_path}")

    # --- Detect game ---
    game_id = args.game
    if not game_id:
        games = detect_games(state)
        if not games:
            print("❌ No games with mods found in Vortex state.")
            sys.exit(1)
        if len(games) == 1:
            game_id = games[0][0]
            print(f"\n🎮 Detected game: {games[0][1]} ({games[0][2]} mods)")
        else:
            print("\n🎮 Found mods for multiple games:")
            for i, (gid, label, count) in enumerate(games):
                print(f"    [{i+1}] {label} ({count} mods) [{gid}]")
            if args.auto:
                game_id = games[0][0]
                print(f"  Auto-selecting: {games[0][1]}")
            else:
                choice = input("  Select [1]: ").strip() or "1"
                game_id = games[int(choice) - 1][0]

    # --- Extract Vortex data ---
    print(f"\n📦 Extracting mod data for '{game_id}'...")
    mods = extract_mods(state, game_id)
    profiles = extract_profiles(state, game_id)
    vortex_tools = extract_tools(state, game_id)
    categories = extract_categories(state, game_id)
    steam_app_id = _extract_steam_app_id(state, game_id)
    if categories:
        print(f"  Found {len(categories)} Nexus categorie(s) for game '{game_id}'")

    # --- Select profile ---
    active_profile = None
    if args.profile:
        for pid, pdata in profiles.items():
            if pdata.get("name") == args.profile:
                active_profile = pdata
                break
        if not active_profile:
            print(f"❌ Profile '{args.profile}' not found. Available:")
            for pid, pdata in profiles.items():
                print(f"    - {pdata.get('name', pid)}")
            sys.exit(1)
    elif profiles:
        best_pid = max(profiles, key=lambda p: sum(
            1 for v in profiles[p].get("modState", {}).values()
            if isinstance(v, dict) and v.get("enabled")
        ))
        active_profile = profiles[best_pid]
    mod_state = active_profile.get("modState", {}) if active_profile else {}
    enabled_count = sum(
        1 for v in mod_state.values()
        if isinstance(v, dict) and v.get("enabled")
    )
    print(f"  Using profile: {active_profile.get('name', '?') if active_profile else 'none'}"
          f"  ({enabled_count} enabled)")

    # --- Detect Vortex staging dir ---
    vortex_staging = None
    staging_candidates = [
        Path.home() / "Games" / "Vortex" / game_id / "mods",
    ]
    # Check settings in state for custom install path
    settings_path = (state.get("settings", {}).get("mods", {})
                     .get("installPath", {}).get(game_id, ""))
    if settings_path:
        # Convert Wine path to Linux path
        linux_path = settings_path.replace("\\", "/")
        linux_path = re.sub(r'^[a-zA-Z]:', '', linux_path)
        if "{GAME}" in linux_path:
            linux_path = linux_path.replace("{GAME}", game_id)
        staging_candidates.insert(0, Path(linux_path))

    for sd in staging_candidates:
        if sd.is_dir():
            vortex_staging = sd
            break

    if not vortex_staging:
        print("❌ Could not find Vortex staging directory.")
        print(f"   Tried: {[str(s) for s in staging_candidates]}")
        sys.exit(1)
    print(f"  Vortex staging: {vortex_staging}")
    staging_count = sum(1 for p in vortex_staging.iterdir() if p.is_dir())
    print(f"  Mod directories on disk: {staging_count}")

    # --- Find Limo staging dir ---
    staging_dir = args.limo_staging
    if not staging_dir:
        print("\n🔍 Finding Limo staging directory...")
        limo_dirs = _find_limo_staging_dirs()
        if not limo_dirs:
            print("❌ No Limo staging directories found in ~/.config/Limo.conf")
            print("   Create the app in Limo first, then re-run.")
            sys.exit(1)
        if len(limo_dirs) == 1:
            staging_dir = limo_dirs[0]
        else:
            print("  Found multiple Limo staging directories:")
            for i, d in enumerate(limo_dirs):
                print(f"    [{i+1}] {d}")
            if args.auto:
                staging_dir = limo_dirs[0]
            else:
                choice = input("  Select [1]: ").strip() or "1"
                staging_dir = limo_dirs[int(choice) - 1]
        print(f"  Limo staging: {staging_dir}")

    if not staging_dir.is_dir():
        print(f"❌ Limo staging directory does not exist: {staging_dir}")
        sys.exit(1)

    # --- Read Limo config ---
    limo_config = _read_limo_config(staging_dir)
    print(f"  Limo app: {limo_config.get('name', '?')}")

    existing_mods = len(limo_config.get("installed_mods", []))
    if existing_mods > 0:
        print(f"  ⚠  {existing_mods} mods already in Limo — new mods will be appended")

    # --- Find deployers ---
    try:
        data_idx = _find_deployer_index(limo_config, args.data_deployer)
    except KeyError as e:
        print(f"❌ {e}")
        sys.exit(1)
    try:
        root_idx = _find_deployer_index(limo_config, args.root_deployer)
    except KeyError as e:
        print(f"❌ {e}")
        sys.exit(1)

    data_depl = limo_config["deployers"][data_idx]
    root_depl = limo_config["deployers"][root_idx]
    print(f"  Data deployer: '{data_depl['name']}' → {data_depl['dest_path']}")
    print(f"  Root deployer: '{root_depl['name']}' → {root_depl['dest_path']}")

    # Count what we're about to import
    installable = sum(
        1 for m in mods.values()
        if isinstance(m, dict)
        and m.get("state") == "installed"
        and m.get("installationPath")
        and (vortex_staging / m["installationPath"]).is_dir()
    )
    print(f"\n📋 Ready to import {installable} mods into Limo")

    profile_name = active_profile.get("name", "") if active_profile else ""

    # Detect Proton version for protontricks tool launching
    proton_version = _detect_proton_for_protontricks(steam_app_id)

    if args.dry_run:
        print(f"\n🔍 DRY RUN — would import {installable} mods")
        total, data_n, root_n = write_limo_database(
            limo_config, staging_dir, mods, vortex_staging, mod_state,
            data_idx, root_idx,
            vortex_profile_name=profile_name,
            categories=categories,
            dry_run=True,
        )
        limo_tools = build_limo_tools(vortex_tools, steam_app_id, proton_version)
        print(f"\n  Would import: {total} mods ({data_n} Data, {root_n} Root)")
        if limo_tools:
            print(f"  Would add {len(limo_tools)} tool(s):")
            for t in limo_tools:
                print(f"    🔧 {t['name']} → {t['executable_path']}")
        manual_tags = limo_config.get("manual_tags", [])
        if manual_tags:
            tag_assignments = sum(len(t["mod_ids"]) for t in manual_tags)
            print(f"  Would add {len(manual_tags)} tag(s) ({tag_assignments} mod assignments)")
        return

    # --- Write Limo database ---
    print("\n📝 Writing Limo database...")
    total, data_n, root_n = write_limo_database(
        limo_config, staging_dir, mods, vortex_staging, mod_state,
        data_idx, root_idx,
        vortex_profile_name=profile_name,
        categories=categories,
        dry_run=False,
    )

    # --- Write tools ---
    limo_tools = build_limo_tools(vortex_tools, steam_app_id, proton_version)
    if limo_tools:
        limo_config.setdefault("tools", []).extend(limo_tools)
        config_path = staging_dir / "lmm_mods.json"
        with open(config_path, "w") as f:
            json.dump(limo_config, f, indent=2)
        print(f"  🔧 Added {len(limo_tools)} tool(s)")

    # --- Summary ---
    print("\n" + "=" * 60)
    print("  ✅ Migration complete!")
    print("=" * 60)
    print(f"  Game:         {limo_config.get('name', game_id)}")
    print(f"  Profile:      {active_profile.get('name', '?') if active_profile else 'none'}")
    print(f"  Imported:     {total} mods")
    print(f"  Data mods:    {data_n}")
    print(f"  Root mods:    {root_n}")
    if limo_tools:
        print(f"  Tools:        {len(limo_tools)}")
    manual_tags = limo_config.get("manual_tags", [])
    if manual_tags:
        print(f"  Tags:         {len(manual_tags)}")
    print(f"  Limo staging: {staging_dir}")
    print("\n  Next steps:")
    print("  1. Open Limo and verify mods appear correctly")
    print("  2. Deploy mods via Limo's deploy button")
    print("  3. Use Limo's LOOT deployer to sort plugin load order")
    print()


if __name__ == "__main__":
    main()
