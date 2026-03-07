# vortex-to-limo

Bulk-migrate mods from [Vortex](https://www.nexusmods.com/about/vortex/) (running under Wine/Proton) to [Limo](https://github.com/limo-app/limo) (native Linux mod manager).

Writes directly into Limo's `lmm_mods.json` database and creates symlinks from Limo's staging directory to Vortex's existing mod folders. This preserves all FOMOD installer choices without re-running installers.

## Requirements

| Dependency | Why |
|---|---|
| **Python 3.8+** | Runtime |
| **[plyvel](https://pypi.org/project/plyvel/)** | Read Vortex's LevelDB `state.v2` database |
| **libleveldb-dev** (system) | C library required to compile plyvel (`sudo apt install libleveldb-dev`) |
| **[uv](https://docs.astral.sh/uv/)** | Project & dependency management |
| **[protontricks](https://github.com/Matoking/protontricks)** (runtime) | Required to launch transferred tools (BodySlide, SKSE, etc.) from Limo's Apps menu. Install with `uv tool install protontricks`. Must be on `PATH` for the desktop session running Limo. |

## Prerequisites

Before running the migration:

1. **Install Limo** and create your game's app in the Limo UI
2. **Create deployers** in Limo:
   - A **Case Matching Deployer** named `Data` pointing to the game's `Data/` folder
   - A **Case Matching Deployer** named `Root` pointing to the game root folder
   - (Optional) A **Loot Deployer** named `Plugins` for plugin load order
3. The script will read the existing Limo config and append mods into it

## Installation

```bash
# Install the system-level LevelDB headers (needed to compile plyvel)
sudo apt install libleveldb-dev   # Debian/Ubuntu
sudo pacman -S leveldb            # Arch

# Clone & install
git clone <repo-url> && cd vortex-to-limo
uv sync
```

## Usage

```bash
# Auto-detect everything, dry-run first:
uv run python main.py --auto --dry-run --game skyrimse

# Actually run the migration:
uv run python main.py --auto --game skyrimse

# Use a specific Vortex profile:
uv run python main.py --auto --game skyrimse --profile "My Profile"

# Custom deployer names (if you didn't name them "Data" and "Root"):
uv run python main.py --auto --game skyrimse \
  --data-deployer "My Data" --root-deployer "My Root"

# Specify paths explicitly:
uv run python main.py \
  --vortex-data ~/.config/steamtinkerlaunch/vortex/compatdata/pfx/drive_c/users/steamuser/AppData/Roaming/Vortex \
  --limo-staging ~/Games/Limo-Stage \
  --game skyrimse

# Dump raw Vortex state for debugging:
uv run python main.py --auto --dump-state --debug
```

### CLI flags

| Flag | Description |
|---|---|
| `--vortex-data PATH` | Path to Vortex AppData dir (auto-detected if omitted) |
| `--game ID` | Game ID, e.g. `skyrimse`, `fallout4` (auto-detected if omitted) |
| `--profile NAME` | Vortex profile name (default: profile with most enabled mods) |
| `--limo-staging PATH` | Limo staging directory (auto-detected from `~/.config/Limo.conf`) |
| `--data-deployer NAME` | Limo deployer name for Data-level mods (default: `Data`) |
| `--root-deployer NAME` | Limo deployer name for root-level mods (default: `Root`) |
| `--auto` | Auto-detect everything, run non-interactively |
| `--dry-run` | Show what would be done without writing files |
| `--dump-state` | Dump raw Vortex state to `state_dump.json` |
| `--debug` | Verbose debug output |

## How it works

1. Reads Vortex's LevelDB state to extract mod metadata, profiles, and enable/disable state
2. Reads Limo's `lmm_mods.json` to find the existing app config and deployer setup
3. Renames the Limo profile to match the selected Vortex profile name
4. For each installed Vortex mod, creates a numbered symlink in the Limo staging directory pointing to the original Vortex mod folder
5. Uses clean mod names: prefers `logicalFileName` (clean file name without Nexus suffix) over the raw Vortex mod ID
6. Assigns mods to deployers: `type="dinput"` mods go to the Root deployer, all others go to the Data deployer
7. Sorts mods topologically using Vortex `before`/`after` rules (Kahn's algorithm)
8. Groups multiple versions of the same Nexus mod (same `modId` **and** `logicalFileName`) into Limo version groups, so they appear as a single entry with a version selector. Different files from the same Nexus mod page (e.g. main file + patch + optional) are kept separate.
9. Transfers Vortex dashboard tools (e.g. BodySlide, Pandora, SKSE64) into Limo's tools list, converting Wine paths to Linux paths (with case-insensitive resolution) and using Protontricks as the runtime. If the game's Steam compatibility tool is not a standard Proton installation (e.g. SteamTinkerLaunch), automatically detects an available Proton version and sets `PROTON_VERSION` so protontricks can find it.
10. Transfers Nexus mod categories as Limo manual tags — each Nexus category (e.g. "Armour", "Animation") becomes a tag with all associated mod IDs, supporting comma-separated multi-category assignments
11. Writes the updated `lmm_mods.json` with all mod entries, deployer load orders, version groups, tools, and manual tags
11. After migration, open Limo and deploy to create the actual file links

### Mod type mapping

| Vortex `type` | Deployer | Examples |
|---|---|---|
| `""` (empty/default) | Data | Most mods (textures, meshes, plugins) |
| `"dinput"` | Root | SKSE, Engine Fixes, root-level DLLs |

## Vortex data auto-detection

The script searches for Vortex data in these locations:

1. **SteamTinkerLaunch**: `~/.config/steamtinkerlaunch/vortex/compatdata/pfx/drive_c/users/steamuser/AppData/Roaming/Vortex`
2. **Steam compatdata**: all Steam library folders under `steamapps/compatdata/*/pfx/...`
3. **Common Wine prefixes**: `~/.wine`, `~/.local/share/wineprefixes/*`
4. **Flatpak / Snap** Steam paths
5. **Bounded recursive search** under `~/.local/share` and `~/.steam` (depth-limited)

## Development

### Running tests

```bash
uv run pytest -v
```

### Linting

```bash
uv run ruff check .
```

### Dry run (against real data)

```bash
uv run python main.py --auto --dry-run --game skyrimse
```

### Adding features or fixing bugs

1. Make changes to `vortex_to_limo.py`
2. Add or update tests in `test_vortex_to_limo.py`
3. Run `uv run ruff check .` — must pass with no warnings
4. Run `uv run pytest -v` — all tests must pass
5. Do a `--dry-run` against real Vortex data to verify end-to-end behavior

### Project structure

| File | Purpose |
|---|---|
| `vortex_to_limo.py` | Main migration script |
| `test_vortex_to_limo.py` | Test suite (pytest) |
| `main.py` | Entry point (`python main.py`) |
| `pyproject.toml` | Project metadata, dependencies |
| `agents.md` | Instructions for AI coding agents |

### Key internals

- **`_read_leveldb()`** — Opens `state.v2/` via plyvel, iterates all key-value pairs, reconstructs nested dict using `###`-delimited keys
- **`_deep_set()`** — Sets a value in a nested dict from a list of key segments
- **`load_vortex_state()`** — Entry point for reading state; delegates to `_read_leveldb()`
- **`find_vortex_dirs()`** — Auto-detects Vortex AppData directories across Wine/Proton prefixes
- **`extract_mods()` / `extract_profiles()`** — Pull structured data from the Vortex state dict
- **`_find_limo_staging_dirs()`** — Reads `~/.config/Limo.conf` to find staging directories
- **`_read_limo_config()`** — Reads the existing `lmm_mods.json` from a Limo staging directory
- **`build_limo_mod_entry()`** — Builds a single Limo `installed_mods` entry from Vortex mod data; prefers `logicalFileName` over Vortex `name` for clean display names
- **`_build_version_groups()`** — Groups mods sharing the same Nexus mod ID **and** name; picks the enabled mod with the latest install time as the active member
- **`extract_tools()`** — Extracts dashboard tools (e.g. BodySlide, SKSE64) from the Vortex state's `settings.gameMode.discovered.<gameId>.tools`
- **`extract_categories()`** — Extracts Nexus category ID → name mapping from `persistent.categories.<gameId>`
- **`build_limo_manual_tags()`** — Groups mods by their Nexus category and builds Limo manual-tag entries (`{"name": ..., "mod_ids": [...]}`);
  handles int, string, and comma-separated category IDs
- **`_wine_path_to_linux()`** — Converts Wine `Z:\`-prefixed paths to native Linux paths
- **`_resolve_case_insensitive()`** — Resolves a Linux path using case-insensitive matching per component; fixes Wine/Windows case mismatches (e.g. `BodySlide/` → `Bodyslide/`)
- **`_find_steam_dir()`** — Locates the Steam installation root directory
- **`_get_compat_tool_name()`** — Reads Steam's `config.vdf` CompatToolMapping to find the compatibility tool configured for a game
- **`_find_available_proton_versions()`** — Scans Steam appmanifest files to find installed Proton versions recognized by protontricks
- **`_detect_proton_for_protontricks()`** — Detects whether the game's compat tool needs a `PROTON_VERSION` override; returns the fallback Proton version name or empty string
- **`_extract_steam_app_id()`** — Reads the Steam App ID from the Vortex discovered game environment
- **`build_limo_tools()`** — Converts Vortex tool entries to Limo's tool format (using Protontricks runtime)
- **`_topological_sort_mods()`** — Sorts mod IDs based on Vortex `before`/`after` rules using Kahn's algorithm
- **`write_limo_database()`** — Main orchestrator: renames profiles, creates symlinks, builds mod entries, computes version groups, builds manual tags from categories, assigns to deployer load orders (excluding non-active group members), writes tools, writes `lmm_mods.json`
