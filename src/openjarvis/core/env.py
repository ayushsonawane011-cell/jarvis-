"""Lightweight ``.env`` loader using the Python standard library.

Loads key-value pairs from ``.env`` files into ``os.environ`` without
overwriting variables that are already set in the environment. This keeps
API keys (``OPENAI_API_KEY``, ``ELEVENLABS_API_KEY``, etc.) out of source code
and config files while requiring no extra third-party dependency.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable, List

from openjarvis.core.paths import _find_source_root, get_config_dir

logger = logging.getLogger(__name__)


def parse_env_line(line: str) -> tuple[str, str] | None:
    """Parse a single ``.env`` line into ``(key, value)``, or ``None``.

    Supports blank lines, ``#`` comments, optional ``export `` prefixes, and
    single- or double-quoted values.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("export "):
        stripped = stripped[7:].strip()
    if "=" not in stripped:
        return None

    key, raw_value = stripped.split("=", 1)
    key = key.strip()
    if not key or any(ch.isspace() for ch in key):
        return None

    value = raw_value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        quote = value[0]
        value = value[1:-1]
        if quote == '"':
            value = value.replace('\\"', '"').replace("\\n", "\n")
    else:
        # Strip inline comments only when separated by whitespace.
        for sep in (" #", "\t#"):
            idx = value.find(sep)
            if idx != -1:
                value = value[:idx].rstrip()
                break

    return key, value


def load_env_file(path: Path, *, override: bool = False) -> int:
    """Load variables from a single ``.env`` file into ``os.environ``.

    Returns the number of variables set. Never logs secret values.
    """
    if not path.is_file():
        return 0

    loaded = 0
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.debug("Could not read .env file %s: %s", path, exc)
        return 0

    for line in content.splitlines():
        parsed = parse_env_line(line)
        if parsed is None:
            continue
        key, value = parsed
        if override or key not in os.environ:
            os.environ[key] = value
            loaded += 1

    if loaded:
        logger.debug("Loaded %d variable(s) from %s", loaded, path)
    return loaded


def default_env_paths() -> List[Path]:
    """Return candidate ``.env`` locations in priority order (first wins)."""
    candidates: List[Path] = [Path.cwd() / ".env"]

    source_root = _find_source_root()
    if source_root is not None:
        candidates.append(source_root / ".env")

    try:
        candidates.append(get_config_dir() / ".env")
    except Exception:
        pass

    # Deduplicate while preserving priority order.
    unique: List[Path] = []
    seen: set[Path] = set()
    for p in candidates:
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def load_env_files(
    paths: Iterable[Path] | None = None,
    *,
    override: bool = False,
) -> int:
    """Load ``.env`` files into ``os.environ`` without overwriting existing vars.

    Precedence: existing environment variables > cwd ``.env`` > repo ``.env`` >
    ``~/.openjarvis/.env``.
    """
    total = 0
    for path in paths if paths is not None else default_env_paths():
        total += load_env_file(path, override=override)
    return total


__all__ = ["default_env_paths", "load_env_file", "load_env_files", "parse_env_line"]
