"""Resolve optional read-only adapters. Never search PATH or execute an arbitrary checkout."""

from __future__ import annotations

import builtins
import hashlib
import json
import os
from pathlib import Path
import sys
import types
import uuid

# Reviewed public sources. Normalize Git's CRLF checkout conversion only.
PROVIDERS = {
    "haptictrace": {
        "env": "TAT_HAPTICTRACE",
        "release": "v0.2.0",
        "url": "https://github.com/wzhs-114/HapticTrace/releases/tag/v0.2.0",
        "files": {
            "engine/signals.py": "0a181088517980a735e25a1b562cc75fcdec7ea70db713577f12b9853e62c5d5",
            "engine/wasapi.py": "08df7a0ca30f6be31927342804f20ff8731b3317b9070fa209f7973137407c98",
        },
    },
    "audio_qa": {
        "env": "TAT_AUDIO_QA",
        "release": "1ecc066",
        "url": "https://github.com/wzhs-114/arknights-web-audio-qa/tree/1ecc066362d4e21fbb70734663c9e14e0c95819f",
        "files": {"audio_link.py": "6815bb5cfc23c57c4da30406d791ef32da1e4160d32392a15aa72021f9a11956"},
    },
}


def config_path():
    return Path.home() / ".trace-aligned-testing" / "providers.json"


def _settings():
    path = config_path()
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32_768:
        raise ValueError("invalid provider configuration")
    try:
        values = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        raise ValueError("invalid provider configuration") from None
    if not isinstance(values, dict) or not values.keys() <= PROVIDERS.keys() or any(
            not isinstance(v, str) or not v for v in values.values()):
        raise ValueError("invalid provider configuration")
    return values


def _checked(name, options):
    spec = PROVIDERS[name]
    value = options.get(name)
    if value is None:
        value = os.environ.get(spec["env"])
    if value is None:
        value = _settings().get(name)
    if not value:
        raise ValueError("not configured")
    root = Path(value)
    if not root.is_absolute() or root.drive.startswith("\\"):
        raise ValueError("expected an absolute local provider directory")
    if not root.is_dir() or root.is_symlink():
        raise ValueError("provider directory unavailable")
    root = root.resolve()
    if root.drive.startswith("\\"):
        raise ValueError("expected a local provider directory")
    verified = {}
    for relative, expected in spec["files"].items():
        path = root / relative
        if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root)
                or path.stat().st_size > 512_000):
            raise ValueError("missing or invalid provider source")
        source = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(source).hexdigest() != expected:
            raise ValueError("unsupported or modified provider source")
        verified[relative] = source
    return root, verified


def status(name, options):
    spec = PROVIDERS[name]
    result = dict(version=spec["release"], source=spec["url"])
    try:
        _checked(name, options)
    except (OSError, ValueError, RuntimeError) as exc:
        problem = str(exc) if isinstance(exc, ValueError) else "source unavailable"
        flag = "--" + name.replace("_", "-")
        return dict(result, available=False, detail=f"{problem}. Set {flag} to the verified root. {spec['url']}")
    return dict(result, available=True, detail="Verified optional source files only.")


def link(options):
    """Remember explicit verified roots in a new local file, never replace a user's settings."""
    paths = {}
    for name in PROVIDERS:
        if options.get(name) is not None:
            root, _ = _checked(name, options)
            paths[name] = str(root)
    if not paths:
        raise ValueError("select --haptictrace and/or --audio-qa")
    config = config_path()
    existing = _settings()
    if any(k in existing and existing[k] != v for k, v in paths.items()):
        raise ValueError("provider already linked elsewhere. Review providers.json or use a per-run path")
    if existing.keys() >= paths.keys():
        return {"linked": sorted(paths), "changed": False}
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.parent.is_symlink():
        raise ValueError("unexpected provider directory")
    tmp = config.with_name(f"providers-{uuid.uuid4().hex}.part")
    with tmp.open("x", encoding="utf-8") as handle:
        json.dump({**existing, **paths}, handle, indent=2)
        handle.write("\n")
    try:
        if existing != _settings():
            raise ValueError("provider configuration changed. Retry after review")
        tmp.replace(config)
    finally:
        tmp.unlink(missing_ok=True)
    return {"linked": sorted(paths), "changed": True}


def load(name, options):
    """Load the checked bytes, with no imports from the provider directory or its bytecode."""
    root, sources = _checked(name, options)
    modules = {}

    def import_checked(module, globals=None, locals=None, fromlist=(), level=0):
        if module == "signals" and level == 0 and "signals" in modules:
            return modules["signals"]
        return builtins.__import__(module, globals, locals, fromlist, level)

    for filename, source in sources.items():
        key = "_tat_provider_" + uuid.uuid4().hex
        mod = types.ModuleType(key)
        mod.__file__ = str(root / filename)
        mod.__builtins__ = dict(vars(builtins), __import__=import_checked)
        # Dataclasses can look up annotations in sys.modules during definition.
        sys.modules[key] = mod
        try:
            exec(compile(source, filename, "exec", dont_inherit=True), mod.__dict__)
        finally:
            sys.modules.pop(key, None)
        modules[Path(filename).stem] = mod
    return types.SimpleNamespace(**modules)
