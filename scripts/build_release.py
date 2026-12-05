"""Build a private, secret-free SprintHost release archive."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / "release"
ARCHIVE = RELEASE / "medmarshrut-production.zip"
FORBIDDEN_NAMES = {".env", "fix.php", "owner-credentials.txt", "id_rsa", "id_ed25519"}
FORBIDDEN_PARTS = {"__pycache__", ".venv", "node_modules", ".git", "backups", "secrets"}


def files():
    for folder in ("core", "routeguard", "backend_static", "data"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and not FORBIDDEN_PARTS.intersection(path.relative_to(ROOT).parts):
                yield path, "routeguard_app/" + path.relative_to(ROOT).as_posix()
    for name in ("manage.py", "requirements.txt"):
        yield ROOT / name, "routeguard_app/" + name
    for name in (".htaccess", "site.wsgi"):
        yield ROOT / "deploy" / "sprinthost" / "public_html" / name, "public_html/" + name
    for path in (ROOT / "deploy" / "sprinthost" / "private").rglob("*"):
        if path.is_file():
            yield path, "private/" + path.name


def main():
    RELEASE.mkdir(exist_ok=True)
    entries = sorted(files(), key=lambda entry: entry[1])
    names = [name for _, name in entries]
    if len(names) != len(set(names)):
        raise RuntimeError("Duplicate release path")
    for path, name in entries:
        parts = Path(name).parts
        if not path.is_file() or FORBIDDEN_PARTS.intersection(parts) or any(part.lower() in FORBIDDEN_NAMES for part in parts):
            raise RuntimeError(f"Unsafe release entry: {name}")
        if path.is_symlink():
            raise RuntimeError(f"Symlink in release: {name}")
    if "routeguard_app/backend_static/app/index.html" not in names:
        raise RuntimeError("Frontend production build is missing")
    if not any(name.startswith("routeguard_app/backend_static/app/assets/") for name in names):
        raise RuntimeError("Frontend assets are missing")
    manifest = {name: hashlib.sha256(path.read_bytes()).hexdigest() for path, name in entries}
    with ZipFile(ARCHIVE, "w", ZIP_DEFLATED, compresslevel=9) as bundle:
        for path, name in entries:
            bundle.write(path, name)
        bundle.writestr("manifest.json", json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    with ZipFile(ARCHIVE) as bundle:
        for name, digest in manifest.items():
            if hashlib.sha256(bundle.read(name)).hexdigest() != digest:
                raise RuntimeError(f"Release checksum mismatch: {name}")
    print(f"Archive: {ARCHIVE}")
    print(f"SHA256: {hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()}")
    print(f"Files: {len(entries)}; no .env, installer, keys or credentials")


if __name__ == "__main__":
    main()
