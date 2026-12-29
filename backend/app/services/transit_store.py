"""Read the same immutable schedule + pedestrian + routing edition for a server's lifetime."""

import json
import re
from pathlib import Path

from backend.app.db.edition import reference_pointer, sha256
from backend.app.local_paths import DATA

ROOT = DATA / "ai/transit"


def directory(edition: str) -> Path:
    if not re.fullmatch(r"\d{8}T\d{6}Z", edition) or (ROOT / edition).resolve() != ROOT / edition:
        raise ValueError("Invalid transit edition")
    return ROOT / edition


def resolve(ref: dict) -> tuple[Path, dict]:
    root = directory(ref["edition"])
    receipt = root / "manifest.json"
    if receipt.is_symlink() or sha256(receipt) != ref["sha256"]:
        raise ValueError("Invalid transit receipt")
    data = json.loads(receipt.read_bytes())
    if data["status"]["edition"] != root.name or not data["artifacts"]:
        raise ValueError("Transit edition mismatch")
    return root, data


def accepted() -> tuple[Path, dict]:
    try:
        pointer = ROOT / "accepted.json"
        if pointer.is_symlink():
            raise ValueError("Linked transit pointer")
        return resolve(json.loads(reference_pointer(pointer))["current"])
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("No verified transit edition. Run refresh-data transit.") from exc


def active() -> Path:
    return accepted()[0]


def status() -> dict:
    return accepted()[1]["status"]


def artifact_digest(root: Path, name: str) -> str:
    current, data = accepted()
    if root != current or name not in data["artifacts"] or (root / name).resolve() != root / name:
        raise ValueError("Unrecognized transit artifact")
    return data["artifacts"][name]["sha256"]
