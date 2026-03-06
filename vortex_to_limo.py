#!/usr/bin/env python3
"""
vortex_to_limo.py — Bulk-migrate 800+ mods from Vortex (Wine) to Limo (native Linux)

Reads Vortex's persistent state (LevelDB), extracts:
  • mod list with metadata (Nexus IDs, versions, names)
  • active profile & enabled-mod set
  • load order (plugins.txt)
  • download archive paths
  • deployment rules / FOMOD choices (if present)

Then writes:
  1. An intermediate migration.json (human-readable, editable)
  2. Symlinks from Vortex download cache → Limo download folder
  3. A Limo-compatible staging structure (mod folders)
  4. plugins.txt / loadorder.txt for the target game

Usage:
    python3 vortex_to_limo.py --auto                    # auto-detect everything
    python3 vortex_to_limo.py --vortex-data /path/to/Vortex --game skyrimse
    python3 vortex_to_limo.py --help

Requirements:
    Python 3.8+
    plyvel   (pip install plyvel — required for reading LevelDB state)
"""

import argparse
import json
import logging
import os
import re
import signal
import sys
from collections import OrderedDict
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


# ---------------------------------------------------------------------------
# Build migration manifest
# ---------------------------------------------------------------------------

def build_migration_manifest(
    game_id: str,
    mods: dict,
    profiles: dict,
    downloads: dict,
    load_order: list,
    vortex_dir: Path,
) -> dict:
    """Build a structured migration manifest (JSON-serializable)."""

    # Pick the active/most-recent profile (or the one with most enabled mods)
    active_profile = None
    active_mod_state = {}
    if profiles:
        # Prefer profile marked 'lastActiveProfile' or just the largest
        best_pid = max(profiles, key=lambda p: len(profiles[p].get("modState", {})))
        active_profile = profiles[best_pid]
        active_mod_state = active_profile.get("modState", {})
        print(f"  Using profile: {active_profile.get('name', best_pid)}"
              f"  ({sum(1 for v in active_mod_state.values() if isinstance(v, dict) and v.get('enabled'))} enabled)")

    # Map download IDs → archive paths
    dl_by_mod = {}
    for dl_id, dl_info in downloads.items():
        if not isinstance(dl_info, dict):
            continue
        local_path = dl_info.get("localPath", "") or dl_info.get("filePath", "")
        mod_info = dl_info.get("modInfo", {}) or {}
        nexus_ids = mod_info.get("nexus", {}) or {}
        # Try matching by modId from download to mod attributes
        dl_by_mod[dl_id] = {
            "localPath": local_path,
            "nexusMod": nexus_ids.get("ids", {}).get("modId"),
            "nexusFile": nexus_ids.get("ids", {}).get("fileId"),
        }

    # Detect download directory
    dl_dir_candidates = [
        vortex_dir / "downloads",
        vortex_dir.parent.parent.parent.parent.parent / "Downloads/Vortex",
    ]
    vortex_dl_dir = None
    for dd in dl_dir_candidates:
        if dd.is_dir():
            vortex_dl_dir = dd
            break

    # Detect staging dir
    staging_candidates = [
        vortex_dir / game_id / "mods",
        vortex_dir / game_id.lower() / "mods",
    ]
    # Also try from settings
    staging_dir = None
    for sd in staging_candidates:
        if sd.is_dir():
            staging_dir = sd
            break

    # Build per-mod records
    mod_records = []
    for mod_id, mod_data in mods.items():
        if not isinstance(mod_data, dict):
            continue

        attrs = mod_data.get("attributes", {}) or {}
        rules = mod_data.get("rules", []) or []
        install_path = mod_data.get("installationPath", "")

        enabled = False
        ms = active_mod_state.get(mod_id, {})
        if isinstance(ms, dict):
            enabled = ms.get("enabled", False)
        elif isinstance(ms, bool):
            enabled = ms

        # Try to find the download archive for this mod
        archive_path = ""
        nexus_mod_id = attrs.get("modId") or attrs.get("nexusModId")
        nexus_file_id = attrs.get("fileId") or attrs.get("nexusFileId")
        source = attrs.get("source", "nexus")
        download_game = attrs.get("downloadGame", game_id)

        # Match downloads to mod
        for dl_id, dl_info in dl_by_mod.items():
            if (dl_info.get("nexusMod") == nexus_mod_id and
                    dl_info.get("nexusFile") == nexus_file_id and
                    nexus_mod_id is not None):
                archive_path = dl_info["localPath"]
                break

        # Also try installationPath to find staging folder
        staging_path = ""
        if install_path and staging_dir:
            candidate = staging_dir / install_path
            if candidate.is_dir():
                staging_path = str(candidate)
        elif install_path:
            staging_path = install_path  # might be absolute already

        record = {
            "modId": mod_id,
            "name": attrs.get("name") or attrs.get("modName") or attrs.get("customFileName") or mod_id,
            "version": attrs.get("version", ""),
            "enabled": enabled,
            "state": mod_data.get("state", "unknown"),
            "source": source,
            "nexusModId": nexus_mod_id,
            "nexusFileId": nexus_file_id,
            "downloadGame": download_game,
            "archivePath": archive_path,
            "installPath": install_path,
            "stagingPath": staging_path,
            "category": attrs.get("category", ""),
            "description": attrs.get("shortDescription", ""),
            "author": attrs.get("author", ""),
            "url": attrs.get("url", ""),
            "rules": rules,  # deployment rules / conflicts
        }
        mod_records.append(record)

    # Sort: enabled first, then alphabetically
    mod_records.sort(key=lambda m: (not m["enabled"], m["name"].lower()))

    manifest = {
        "_generator": "vortex_to_limo.py",
        "_vortexDir": str(vortex_dir),
        "_downloadDir": str(vortex_dl_dir) if vortex_dl_dir else "",
        "_stagingDir": str(staging_dir) if staging_dir else "",
        "gameId": game_id,
        "gameName": GAME_IDS.get(game_id, game_id),
        "profileName": active_profile.get("name", "") if active_profile else "",
        "totalMods": len(mod_records),
        "enabledMods": sum(1 for m in mod_records if m["enabled"]),
        "loadOrder": load_order,
        "mods": mod_records,
    }
    return manifest


# ---------------------------------------------------------------------------
# Create symlinks / hardlinks for archives
# ---------------------------------------------------------------------------

def link_archives(manifest: dict, limo_dl_dir: Path, vortex_dl_dir: Optional[Path],
                  use_hardlinks: bool = False) -> Tuple[int, int]:
    """Create symlinks (or hardlinks) from Vortex downloads → Limo downloads folder."""
    limo_dl_dir.mkdir(parents=True, exist_ok=True)
    linked = 0
    skipped = 0

    for mod in manifest["mods"]:
        archive = mod.get("archivePath", "")
        if not archive:
            skipped += 1
            continue

        # Resolve the archive path
        src = Path(archive)
        if not src.is_absolute() and vortex_dl_dir:
            src = vortex_dl_dir / archive
            # Try game subfolder too
            if not src.is_file():
                src = vortex_dl_dir / manifest["gameId"] / archive

        if not src.is_file():
            skipped += 1
            continue

        dst = limo_dl_dir / src.name
        if dst.exists():
            linked += 1  # already there
            continue

        try:
            if use_hardlinks:
                os.link(str(src), str(dst))
            else:
                os.symlink(str(src), str(dst))
            linked += 1
        except OSError as e:
            print(f"  [WARN] Could not link {src.name}: {e}")
            skipped += 1

    return linked, skipped


# ---------------------------------------------------------------------------
# Link / copy staging folders (deployed mod files) into Limo structure
# ---------------------------------------------------------------------------

def link_staging_folders(manifest: dict, limo_mods_dir: Path) -> Tuple[int, int]:
    """Symlink Vortex staging folders → Limo mods directory."""
    limo_mods_dir.mkdir(parents=True, exist_ok=True)
    linked = 0
    skipped = 0

    for mod in manifest["mods"]:
        staging = mod.get("stagingPath", "")
        if not staging or not Path(staging).is_dir():
            skipped += 1
            continue

        # Sanitize folder name for Limo
        safe_name = re.sub(r'[<>:"/\\|?*]', '_', mod["name"])
        dst = limo_mods_dir / safe_name

        if dst.exists():
            linked += 1
            continue

        try:
            os.symlink(str(staging), str(dst))
            linked += 1
        except OSError as e:
            print(f"  [WARN] Could not link staging {safe_name}: {e}")
            skipped += 1

    return linked, skipped


# ---------------------------------------------------------------------------
# Write plugins.txt / loadorder.txt
# ---------------------------------------------------------------------------

def write_load_order_files(manifest: dict, output_dir: Path):
    """Write plugins.txt and loadorder.txt from the migration manifest."""
    lo = manifest.get("loadOrder", [])
    if not lo:
        print("  ℹ  No load-order data found in Vortex state.")
        return

    plugins_path = output_dir / "plugins.txt"
    loadorder_path = output_dir / "loadorder.txt"

    with open(plugins_path, "w") as f:
        f.write("# This file was auto-generated by vortex_to_limo.py\n")
        for entry in lo:
            if isinstance(entry, dict):
                name = entry.get("name", "")
                enabled = entry.get("enabled", True)
                if name:
                    prefix = "*" if enabled else ""
                    f.write(f"{prefix}{name}\n")
            elif isinstance(entry, str):
                f.write(f"*{entry}\n")

    with open(loadorder_path, "w") as f:
        f.write("# This file was auto-generated by vortex_to_limo.py\n")
        for entry in lo:
            if isinstance(entry, dict):
                name = entry.get("name", "")
                if name:
                    f.write(f"{name}\n")
            elif isinstance(entry, str):
                f.write(f"{entry}\n")

    print(f"  Wrote {plugins_path}")
    print(f"  Wrote {loadorder_path}")


# ---------------------------------------------------------------------------
# Scan staging for plugin files (fallback load order)
# ---------------------------------------------------------------------------

def scan_for_plugins(manifest: dict) -> list:
    """Walk staging dirs and find .esp/.esm/.esl files."""
    plugins = []
    for mod in manifest["mods"]:
        staging = mod.get("stagingPath", "")
        if not staging or not Path(staging).is_dir():
            continue
        for root, dirs, files in os.walk(staging):
            for f in files:
                if Path(f).suffix.lower() in PLUGIN_EXTENSIONS:
                    plugins.append({
                        "name": f,
                        "mod": mod["name"],
                        "enabled": mod["enabled"],
                        "loadOrder": 9999,
                    })
    return plugins


# ---------------------------------------------------------------------------
# Generate Limo-compatible import  (best-effort)
# ---------------------------------------------------------------------------

def generate_limo_import(manifest: dict, output_dir: Path):
    """
    Generate a Limo-compatible import structure.
    
    Since Limo's exact DB format may vary by version, we produce:
      1. A modlist.json that Limo can potentially import
      2. A mod_metadata/ folder with per-mod JSON files
      3. A README explaining how to finish the import
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    # modlist.json — ordered list of mods with metadata
    modlist = []
    for i, mod in enumerate(manifest["mods"]):
        entry = OrderedDict([
            ("priority", i),
            ("name", mod["name"]),
            ("enabled", mod["enabled"]),
            ("version", mod["version"]),
            ("nexus_mod_id", mod["nexusModId"]),
            ("nexus_file_id", mod["nexusFileId"]),
            ("source", mod["source"]),
            ("category", mod["category"]),
            ("author", mod["author"]),
        ])
        modlist.append(entry)

    modlist_path = output_dir / "modlist.json"
    with open(modlist_path, "w") as f:
        json.dump(modlist, f, indent=2, default=str)
    print(f"  Wrote {modlist_path}  ({len(modlist)} mods)")

    # Per-mod metadata (useful for any manager that wants detailed info)
    meta_dir = output_dir / "mod_metadata"
    meta_dir.mkdir(exist_ok=True)
    for mod in manifest["mods"]:
        safe = re.sub(r'[<>:"/\\|?*]', '_', mod["modId"])
        mp = meta_dir / f"{safe}.json"
        with open(mp, "w") as f:
            json.dump(mod, f, indent=2, default=str)

    # MO2-style modlist.txt (in case Limo supports it)
    mo2_path = output_dir / "modlist.txt"
    with open(mo2_path, "w") as f:
        f.write("# Managed by vortex_to_limo.py\n")
        for mod in manifest["mods"]:
            prefix = "+" if mod["enabled"] else "-"
            f.write(f"{prefix}{mod['name']}\n")
    print(f"  Wrote {mo2_path}")

    # Write load order files
    write_load_order_files(manifest, output_dir)

    # If we didn't have load order from Vortex state, build one from plugins
    if not manifest.get("loadOrder"):
        plugins = scan_for_plugins(manifest)
        if plugins:
            manifest["loadOrder"] = plugins
            write_load_order_files(manifest, output_dir)

    # README
    readme_path = output_dir / "README_MIGRATION.md"
    with open(readme_path, "w") as f:
        f.write(f"""# Vortex → Limo Migration Report

**Game:** {manifest['gameName']} ({manifest['gameId']})
**Profile:** {manifest['profileName']}
**Total Mods:** {manifest['totalMods']}
**Enabled:** {manifest['enabledMods']}

## Generated Files

| File | Purpose |
|------|---------|
| `migration.json` | Full migration manifest (all mod data) |
| `modlist.json` | Ordered mod list with metadata |
| `modlist.txt` | MO2-style +/- mod list |
| `plugins.txt` | Plugin load order |
| `loadorder.txt` | Full load order |
| `mod_metadata/` | Per-mod JSON files with detailed info |
| `archives/` | Symlinks to Vortex download archives |
| `staging/` | Symlinks to Vortex mod staging folders |

## What to do next

1. **Open Limo** and select/create a profile for {manifest['gameName']}.

2. **Point Limo's download folder** to `{output_dir / 'archives'}`
   — or copy/move archives there if Limo needs ownership.

3. **Import mods** — depending on Limo's version:
   - If Limo has "scan downloads" or "import from folder", use it.
   - If Limo reads `modlist.txt`, place it in Limo's profile folder.
   - Otherwise, use `modlist.json` with a script adapter.

4. **Load order** — copy `plugins.txt` and `loadorder.txt` to:
   - `~/.local/share/{{game}}/` (typical XDG location)
   - Or wherever Limo reads plugin order from.

5. **Verify** — launch the game once and check for missing masters or
   load-order issues. LOOT can be used to sort if needed.

## Mods that need manual attention

These mod types cannot be auto-migrated perfectly:
- **FOMOD installer mods** — choices are recorded in the manifest but
  may need to be re-selected.
- **Generated outputs** (FNIS, Nemesis, BodySlide) — need to be regenerated.
- **Tool-generated patches** (Bashed Patch, Smashed Patch, etc.)
- **External tools** (xEdit, Creation Kit scripts)

## Troubleshooting

If Limo can't read symlinks, run:
```bash
# Convert symlinks to copies (WARNING: doubles disk usage!)
find {output_dir / 'archives'} -type l -exec sh -c 'cp --remove-destination "$(readlink -f "$0")" "$0"' {{}} \\;
find {output_dir / 'staging'}  -type l -exec sh -c 'cp -r --remove-destination "$(readlink -f "$0")" "$0"' {{}} \\;
```
""")
    print(f"  Wrote {readme_path}")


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
        description="Migrate mods from Vortex (Wine) to Limo (native Linux)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--vortex-data", "-v", type=Path,
                        help="Path to Vortex AppData dir (auto-detected if omitted)")
    parser.add_argument("--game", "-g", type=str,
                        help="Game ID (e.g. skyrimse, fallout4). Auto-detected if omitted.")
    parser.add_argument("--output", "-o", type=Path, default=Path("./limo_migration"),
                        help="Output directory for migration files (default: ./limo_migration)")
    parser.add_argument("--limo-downloads", type=Path,
                        help="Limo downloads directory to symlink archives into")
    parser.add_argument("--hardlinks", action="store_true",
                        help="Use hardlinks instead of symlinks (same filesystem required)")
    parser.add_argument("--auto", action="store_true",
                        help="Auto-detect everything and run non-interactively")
    parser.add_argument("--dry-run", action="store_true",
                        help="Don't create any files, just show what would be done")
    parser.add_argument("--dump-state", action="store_true",
                        help="Dump the raw Vortex state to state_dump.json (for debugging)")
    parser.add_argument("--debug", action="store_true",
                        help="Enable verbose debug output (shows all paths searched, backends tried, etc.)")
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

    # --- Load state ---
    state = load_vortex_state(vortex_dir)

    if args.dump_state:
        dump_path = args.output.parent / "state_dump.json"
        dump_path.parent.mkdir(parents=True, exist_ok=True)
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

    # --- Extract data ---
    print(f"\n📦 Extracting mod data for '{game_id}'...")
    mods = extract_mods(state, game_id)
    profiles = extract_profiles(state, game_id)
    downloads = extract_downloads(state)
    load_order = extract_load_order(state, game_id)
    print(f"  Load order entries: {len(load_order)}")

    # --- Build manifest ---
    print("\n📋 Building migration manifest...")
    manifest = build_migration_manifest(game_id, mods, profiles, downloads, load_order, vortex_dir)

    if args.dry_run:
        print(f"\n🔍 DRY RUN — would migrate {manifest['totalMods']} mods "
              f"({manifest['enabledMods']} enabled)")
        for m in manifest["mods"][:20]:
            status = "✅" if m["enabled"] else "  "
            print(f"  {status} {m['name']} v{m['version']}")
        if manifest["totalMods"] > 20:
            print(f"  ... and {manifest['totalMods'] - 20} more")
        return

    # --- Write output ---
    output_dir = args.output
    output_dir.mkdir(parents=True, exist_ok=True)

    # Full manifest
    manifest_path = output_dir / "migration.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    print(f"\n💾 Wrote full manifest: {manifest_path}")

    # Limo import structure
    print("\n📁 Generating Limo import structure...")
    generate_limo_import(manifest, output_dir)

    # Symlink archives
    vortex_dl_dir = Path(manifest["_downloadDir"]) if manifest["_downloadDir"] else None
    limo_dl_dir = args.limo_downloads or (output_dir / "archives")
    print(f"\n🔗 Linking archives → {limo_dl_dir}")
    linked, skipped = link_archives(manifest, limo_dl_dir, vortex_dl_dir, args.hardlinks)
    print(f"  Linked: {linked}  |  Skipped/not found: {skipped}")

    # Symlink staging folders
    limo_mods_dir = output_dir / "staging"
    print(f"\n🔗 Linking staging folders → {limo_mods_dir}")
    staged, stage_skip = link_staging_folders(manifest, limo_mods_dir)
    print(f"  Linked: {staged}  |  Skipped/not found: {stage_skip}")

    # --- Summary ---
    print("\n" + "=" * 60)
    print("  ✅ Migration complete!")
    print("=" * 60)
    print(f"  Game:      {manifest['gameName']}")
    print(f"  Profile:   {manifest['profileName']}")
    print(f"  Total:     {manifest['totalMods']} mods")
    print(f"  Enabled:   {manifest['enabledMods']} mods")
    print(f"  Archives:  {linked} linked, {skipped} not found")
    print(f"  Staging:   {staged} linked, {stage_skip} not found")
    print(f"  Output:    {output_dir.resolve()}")
    print(f"\n  📖 Read {output_dir / 'README_MIGRATION.md'} for next steps.")
    print()


if __name__ == "__main__":
    main()
