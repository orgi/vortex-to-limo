# vortex-to-limo

Bulk-migrate mods from [Vortex](https://www.nexusmods.com/about/vortex/) (running under Wine/Proton) to [Limo](https://github.com/loot/limo) (native Linux mod manager).

Reads Vortex's LevelDB state database and produces:

- A `migration.json` manifest (human-readable, editable)
- Symlinks from Vortex's download cache into Limo's download folder
- A Limo-compatible staging structure (mod folders)
- `plugins.txt` / `loadorder.txt` for the target game

## Requirements

| Dependency | Why |
|---|---|
| **Python 3.8+** | Runtime |
| **[plyvel](https://pypi.org/project/plyvel/)** | Read Vortex's LevelDB `state.v2` database |
| **libleveldb-dev** (system) | C library required to compile plyvel (`sudo apt install libleveldb-dev`) |
| **[uv](https://docs.astral.sh/uv/)** | Project & dependency management |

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
# Auto-detect Vortex data directory and game, dry-run first:
uv run python3 vortex_to_limo.py --auto --dry-run

# Specify the Vortex AppData path explicitly:
uv run python3 vortex_to_limo.py \
  --vortex-data ~/.config/steamtinkerlaunch/vortex/compatdata/pfx/drive_c/users/steamuser/AppData/Roaming/Vortex \
  --auto --dry-run

# Actually run the migration:
uv run python3 vortex_to_limo.py --auto

# Pick a specific game:
uv run python3 vortex_to_limo.py --game skyrimse

# Dump raw Vortex state for debugging:
uv run python3 vortex_to_limo.py --auto --dump-state --debug
```

### CLI flags

| Flag | Description |
|---|---|
| `--vortex-data PATH` | Path to Vortex AppData dir (auto-detected if omitted) |
| `--game ID` | Game ID, e.g. `skyrimse`, `fallout4` (auto-detected if omitted) |
| `--output DIR` | Output directory (default: `./limo_migration`) |
| `--limo-downloads DIR` | Limo downloads directory to symlink archives into |
| `--hardlinks` | Use hard links instead of symlinks (same filesystem required) |
| `--auto` | Auto-detect everything, run non-interactively |
| `--dry-run` | Show what would be done without creating files |
| `--dump-state` | Dump raw Vortex state to `state_dump.json` |
| `--debug` | Verbose debug output |

## Vortex data auto-detection

The script searches for Vortex data in these locations:

1. **SteamTinkerLaunch**: `~/.config/steamtinkerlaunch/vortex/compatdata/pfx/drive_c/users/steamuser/AppData/Roaming/Vortex`
2. **Steam compatdata**: all Steam library folders under `steamapps/compatdata/*/pfx/...`
3. **Common Wine prefixes**: `~/.wine`, `~/.local/share/wineprefixes/*`
4. **Flatpak / Snap** Steam paths
5. **Bounded recursive search** under `~/.local/share` and `~/.steam` (depth-limited)

## Development

### Setup

### Running tests

```bash
uv run pytest -v
```

### Linting

```bash
ruff check vortex_to_limo.py test_vortex_to_limo.py
```

### Dry run (against real data)

```bash
uv run python3 vortex_to_limo.py \
  --vortex-data ~/.config/steamtinkerlaunch/vortex/compatdata/pfx/drive_c/users/steamuser/AppData/Roaming/Vortex \
  --auto --dry-run
```

### Adding features or fixing bugs

1. Make changes to `vortex_to_limo.py`
2. Add or update tests in `test_vortex_to_limo.py`
3. Run `ruff check` — must pass with no warnings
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
- **`extract_mods()` / `extract_profiles()` / `extract_downloads()` / `extract_load_order()`** — Pull structured data from the Vortex state dict
- **`build_migration_manifest()`** — Produces the intermediate `migration.json`
- **`generate_limo_import()`** — Writes the Limo-compatible directory structure
- **`link_archives()` / `link_staging_folders()`** — Create symlinks (or hardlinks) from Vortex paths into Limo directories
