"""Pin one project-private research store per process. No writes or database access."""

import os
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
LOCAL = PROJECT / ".local"
_RESERVED = {"ai", "atlas", "phase2e", "phase3b-geo", "cityquery", "cityquery-server", "backups"}


def _plain(path: Path) -> Path:
    if path.resolve() != path:
        raise ValueError("Local storage paths must not contain links")
    return path


def store_path(name: str) -> Path:
    """New migration and restore destinations always live in one reserved namespace."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Invalid CityQuery store name")
    return _plain(LOCAL / "stores" / name)


def resolve_data(value: str | None) -> Path:
    """An explicit project-relative or absolute setting takes priority over the pointer."""
    if value is None:
        pointer = _plain(LOCAL / "cityquery/store")
        if pointer.exists():
            if not pointer.is_file() or pointer.stat().st_size > 65:
                raise ValueError("Invalid CityQuery store pointer")
            root = store_path(pointer.read_text(encoding="ascii").removesuffix("\n"))
        else:
            root = LOCAL
    else:
        root = PROJECT / value
    if ".." in root.parts or not root.is_relative_to(LOCAL):
        raise ValueError("CITYQUERY_DATA_DIR must stay under the project .local directory")
    parts = root.relative_to(LOCAL).parts
    if parts and parts[0] in _RESERVED:
        raise ValueError("CITYQUERY_DATA_DIR overlaps a reserved directory")
    if parts and parts[0] == "stores" and (len(parts) != 2 or store_path(parts[1]) != root):
        raise ValueError("Expected .local/stores/<name>")
    for name in ("", "phase2e/311", "phase2e/maintenance", "atlas/base", "ai", "ai/autonomous"):
        path = _plain(root / name)
        if path.exists() and not path.is_dir():
            raise ValueError("Expected a CityQuery data directory")
    return root


DATA = resolve_data(os.getenv("CITYQUERY_DATA_DIR"))
JOURNALS = _plain(LOCAL / "cityquery/dev") if os.getenv("CITYQUERY_DEV") == "1" else DATA / "ai"
