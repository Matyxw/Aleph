"""El Aleph Ronda 21 Omniscient Core (Deep Research + Cross-Family Council + Taste + Goodhart)."""
from __future__ import annotations

import os
from pathlib import Path


def get_omniscient_dir() -> str:
    """Retorna directorio satelite fuera de Git (`~/.aleph/omniscient`) sin escribir en REPO_ROOT."""
    env_dir = (os.environ.get("ALEPH_OMNISCIENT_DIR") or "").strip()
    if env_dir:
        return os.path.abspath(env_dir)
    return os.path.join(str(Path.home()), ".aleph", "omniscient")


__all__ = ["get_omniscient_dir"]
