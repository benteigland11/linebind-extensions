#!/usr/bin/env python3
"""Build and optionally publish Linebind's Cloudflare R2 extension catalog.

Discovers Linebind extensions under a source directory, validates their
``linebind-extension.json`` manifests, packages each extension into a
deterministic ``.lbext`` ZIP archive, writes ``index.json`` and
``SHA256SUMS.txt``, and optionally uploads the artifacts to Cloudflare R2
via ``wrangler r2 object put``.

Pure Python 3 standard library; optionally validates manifests against
``linebind-extension.schema.json`` (via ``--schema``) when ``jsonschema`` is installed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MANIFEST_FILENAME = "linebind-extension.json"
FIXED_ZIP_TIMESTAMP = (2025, 1, 1, 0, 0, 0)
README_MAX_BYTES = 16 * 1024

ALLOWED_RUNTIMES = frozenset({"declarative", "lua", "python", "uv", "executable"})
EXTENSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VERSION_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]*$")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

IGNORED_DIR_NAMES = frozenset({
    ".git",
    "__pycache__",
    ".dart_tool",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    "node_modules",
})
IGNORED_FILE_NAMES = frozenset({
    ".DS_Store",
    "Thumbs.db",
})
IGNORED_SUFFIXES = (".pyc", ".pyo")

DEFAULT_BASE_URL = "https://releases.linebind.com/extensions"
DEFAULT_BUCKET = "linebind-releases"
DEFAULT_PREFIX = "extensions"

CACHE_CONTROL_INDEX = "public, max-age=300"
CACHE_CONTROL_PACKAGE = "public, max-age=31536000, immutable"
CACHE_CONTROL_SUMS = "public, max-age=300"


class CatalogError(ValueError):
    """Raised when extension discovery, validation, or packaging fails."""


@dataclass(frozen=True)
class DiscoveredExtension:
    root_dir: Path
    manifest_path: Path


@dataclass(frozen=True)
class PackagedExtension:
    catalog_entry: dict[str, Any]
    archive_path: Path
    archive_rel_path: str
    sha256: str
    size_bytes: int


def _validate_relative_path(raw_path: str, label: str) -> str:
    """Validate that a manifest/archive path is relative and has no traversal."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise CatalogError(f"{label} must be a non-empty string.")
    if "\x00" in raw_path:
        raise CatalogError(f"{label} contains a NUL byte.")
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("/") or WINDOWS_DRIVE_RE.match(normalized):
        raise CatalogError(f"{label} must be a relative path, got {raw_path!r}.")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise CatalogError(f"{label} contains path traversal: {raw_path!r}.")
    return "/".join(parts)


def _is_within_directory(base_dir: Path, target_path: Path) -> bool:
    base_resolved = base_dir.resolve()
    target_resolved = target_path.resolve()
    try:
        target_resolved.relative_to(base_resolved)
        return True
    except ValueError:
        return False


def _load_schema(schema_path: Path | None) -> dict[str, Any] | None:
    if schema_path is None or not schema_path.is_file():
        return None
    try:
        return json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Failed to load JSON schema {schema_path}: {exc}") from exc


def _validate_with_jsonschema(
    manifest: dict[str, Any],
    schema: dict[str, Any] | None,
    manifest_path: Path,
) -> None:
    if schema is None:
        return
    try:
        import jsonschema  # type: ignore[import-not-found]
    except ImportError:
        return
    try:
        jsonschema.validate(instance=manifest, schema=schema)
    except jsonschema.ValidationError as exc:
        raise CatalogError(
            f"Schema validation failed for {manifest_path}: {exc.message}"
        ) from exc


def validate_manifest(
    manifest: Any,
    root_dir: Path,
    manifest_path: Path,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate required fields and path safety for an extension manifest."""
    if not isinstance(manifest, dict):
        raise CatalogError(f"{manifest_path}: manifest root must be a JSON object.")

    schema_version = manifest.get("schemaVersion")
    if type(schema_version) is not int or schema_version != 1:
        raise CatalogError(
            f"{manifest_path}: schemaVersion must be integer 1, got {schema_version!r}."
        )

    ext_id = manifest.get("id")
    if not isinstance(ext_id, str) or not EXTENSION_ID_RE.match(ext_id) or ".." in ext_id:
        raise CatalogError(
            f"{manifest_path}: invalid extension id {ext_id!r} "
            "(must match ^[A-Za-z0-9][A-Za-z0-9._-]*$ without '..')."
        )

    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CatalogError(f"{manifest_path}: 'name' must be a non-empty string.")

    version = manifest.get("version")
    if (
        not isinstance(version, str)
        or not VERSION_SAFE_RE.match(version)
        or ".." in version
    ):
        raise CatalogError(
            f"{manifest_path}: invalid version {version!r} "
            "(must be a safe version string without path separators or '..')."
        )

    runtime = manifest.get("runtime", "declarative")
    if not isinstance(runtime, str) or runtime not in ALLOWED_RUNTIMES:
        raise CatalogError(
            f"{manifest_path}: unsupported runtime {runtime!r}; "
            f"expected one of {sorted(ALLOWED_RUNTIMES)}."
        )

    entry = manifest.get("entry")
    if runtime != "declarative":
        if entry is None:
            raise CatalogError(
                f"{manifest_path}: 'entry' is required for runtime {runtime!r}."
            )
    if entry is not None:
        rel_entry = _validate_relative_path(entry, f"{manifest_path} 'entry'")
        entry_path = root_dir / rel_entry
        if not _is_within_directory(root_dir, entry_path):
            raise CatalogError(
                f"{manifest_path}: entry {entry!r} resolves outside extension root."
            )
        if not entry_path.is_file():
            raise CatalogError(
                f"{manifest_path}: entry file {rel_entry!r} does not exist under {root_dir}."
            )

    permissions = manifest.get("permissions", [])
    if not isinstance(permissions, list) or not all(
        isinstance(item, str) for item in permissions
    ):
        raise CatalogError(f"{manifest_path}: 'permissions' must be a list of strings.")

    contributes = manifest.get("contributes", {})
    if not isinstance(contributes, dict):
        raise CatalogError(f"{manifest_path}: 'contributes' must be an object.")
    for section in ("commands", "views", "presets"):
        value = contributes.get(section, [])
        if not isinstance(value, list):
            raise CatalogError(
                f"{manifest_path}: contributes.{section} must be a list."
            )

    engines = manifest.get("engines")
    if engines is not None and not isinstance(engines, dict):
        raise CatalogError(f"{manifest_path}: 'engines' must be an object.")

    _validate_with_jsonschema(manifest, schema, manifest_path)
    return manifest


def discover_extensions(source_dir: Path) -> list[DiscoveredExtension]:
    """Discover every subdirectory under source_dir containing linebind-extension.json.

    Supports both standard ``<ext>/linebind-extension.json`` and Flutter-bundled
    ``<ext>/assets/linebind-extension.json`` layouts.
    """
    if not source_dir.is_dir():
        raise CatalogError(f"Source directory does not exist: {source_dir}")

    discovered: dict[Path, DiscoveredExtension] = {}

    for current_root, dirnames, filenames in os.walk(source_dir):
        dirnames[:] = sorted(
            d for d in dirnames if d not in IGNORED_DIR_NAMES and not d.startswith(".git")
        )
        current_path = Path(current_root)
        if MANIFEST_FILENAME not in filenames:
            continue

        manifest_path = current_path / MANIFEST_FILENAME
        # Support Flutter-bundled extensions whose manifest lives in <ext>/assets/.
        if (
            current_path.name == "assets"
            and current_path.parent != source_dir
            and current_path.parent not in discovered
            and not (current_path.parent / MANIFEST_FILENAME).is_file()
        ):
            ext_root = current_path.parent
        else:
            ext_root = current_path

        resolved_root = ext_root.resolve()
        if resolved_root not in discovered:
            discovered[resolved_root] = DiscoveredExtension(
                root_dir=ext_root,
                manifest_path=manifest_path,
            )
        # Do not descend inside an extension directory looking for nested extensions.
        dirnames[:] = []

    return sorted(discovered.values(), key=lambda item: str(item.root_dir))


def _should_skip_file(file_path: Path) -> bool:
    name = file_path.name
    if name in IGNORED_FILE_NAMES:
        return True
    if any(name.endswith(suffix) for suffix in IGNORED_SUFFIXES):
        return True
    return False


def _collect_extension_files(
    ext: DiscoveredExtension,
    manifest_bytes: bytes,
) -> list[tuple[str, bytes, bool]]:
    """Collect sorted (archive_rel_path, content_bytes, is_executable) entries."""
    root_resolved = ext.root_dir.resolve()
    entries: dict[str, tuple[bytes, bool]] = {}

    for current_root, dirnames, filenames in os.walk(ext.root_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIR_NAMES)
        current_path = Path(current_root)

        for filename in sorted(filenames):
            file_path = current_path / filename
            if _should_skip_file(file_path):
                continue
            if file_path.is_symlink():
                if not _is_within_directory(root_resolved, file_path):
                    raise CatalogError(
                        f"Symlink escapes extension root: {file_path}"
                    )
                if file_path.is_dir():
                    continue
            if not file_path.is_file():
                continue

            rel_posix = file_path.relative_to(ext.root_dir).as_posix()
            safe_rel = _validate_relative_path(rel_posix, f"archive entry {file_path}")
            is_exec = bool(os.stat(file_path).st_mode & 0o111)
            entries[safe_rel] = (file_path.read_bytes(), is_exec)

    # Ensure linebind-extension.json is always present at the archive root so
    # Linebind's .lbext installer can unpack Flutter-bundled extensions too.
    if MANIFEST_FILENAME not in entries:
        entries[MANIFEST_FILENAME] = (manifest_bytes, False)

    return [
        (rel_path, entries[rel_path][0], entries[rel_path][1])
        for rel_path in sorted(entries.keys())
    ]


def _read_readme_capped(root_dir: Path, max_bytes: int = README_MAX_BYTES) -> str:
    """Read README.md if present, capping cleanly at max_bytes UTF-8 bytes."""
    for candidate in ("README.md", "readme.md"):
        readme_path = root_dir / candidate
        if readme_path.is_file():
            raw = readme_path.read_bytes()
            if len(raw) <= max_bytes:
                return raw.decode("utf-8", errors="replace")
            # Truncate without splitting a multi-byte UTF-8 sequence.
            clipped = raw[:max_bytes]
            while clipped:
                try:
                    return clipped.decode("utf-8")
                except UnicodeDecodeError:
                    clipped = clipped[:-1]
            return ""
    return ""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_extension(
    ext: DiscoveredExtension,
    packages_dir: Path,
    base_url: str,
    schema: dict[str, Any] | None = None,
) -> PackagedExtension:
    """Validate and package a single extension into a deterministic .lbext ZIP."""
    try:
        manifest_bytes = ext.manifest_path.read_bytes()
        manifest_raw = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Failed to read {ext.manifest_path}: {exc}") from exc

    manifest = validate_manifest(manifest_raw, ext.root_dir, ext.manifest_path, schema)

    ext_id: str = manifest["id"]
    version: str = manifest["version"]
    runtime: str = manifest.get("runtime", "declarative")
    archive_name = f"{ext_id}-{version}.lbext"
    archive_rel_path = f"packages/{archive_name}"
    archive_path = packages_dir / archive_name

    files = _collect_extension_files(ext, manifest_bytes)
    packages_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as zf:
        for rel_path, content, is_exec in files:
            info = zipfile.ZipInfo(filename=rel_path, date_time=FIXED_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix
            mode = 0o755 if (runtime == "executable" and is_exec) else 0o644
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, content)

    sha256 = _sha256_file(archive_path)
    size_bytes = archive_path.stat().st_size

    contributes_raw = manifest.get("contributes", {})
    contributes = {
        "commands": list(contributes_raw.get("commands", [])),
        "views": list(contributes_raw.get("views", [])),
        "presets": list(contributes_raw.get("presets", [])),
    }

    entry: dict[str, Any] = {
        "id": ext_id,
        "name": manifest["name"],
        "version": version,
        "publisher": manifest.get("publisher", ""),
        "description": manifest.get("description", ""),
        "runtime": runtime,
    }
    if "engines" in manifest:
        entry["engines"] = manifest["engines"]
    entry["permissions"] = list(manifest.get("permissions", []))
    entry["contributes"] = contributes
    entry["readme"] = _read_readme_capped(ext.root_dir)
    entry["downloadUrl"] = f"{base_url.rstrip('/')}/{archive_rel_path}"
    entry["sha256"] = sha256
    entry["sizeBytes"] = size_bytes

    return PackagedExtension(
        catalog_entry=entry,
        archive_path=archive_path,
        archive_rel_path=archive_rel_path,
        sha256=sha256,
        size_bytes=size_bytes,
    )


def build_catalog(
    source_dir: Path,
    out_dir: Path,
    base_url: str = DEFAULT_BASE_URL,
    schema_path: Path | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Discover, validate, package all extensions, and emit index.json + SHA256SUMS.txt."""
    normalized_base_url = base_url.rstrip("/")
    schema = _load_schema(schema_path)
    discovered = discover_extensions(source_dir)
    if not discovered:
        raise CatalogError(f"No extensions with {MANIFEST_FILENAME} found in {source_dir}.")

    out_dir.mkdir(parents=True, exist_ok=True)
    packages_dir = out_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)

    packaged: list[PackagedExtension] = []
    seen_ids: set[str] = set()
    for ext in discovered:
        result = package_extension(
            ext=ext,
            packages_dir=packages_dir,
            base_url=normalized_base_url,
            schema=schema,
        )
        ext_id = result.catalog_entry["id"]
        if ext_id in seen_ids:
            raise CatalogError(f"Duplicate extension id {ext_id!r} found under {source_dir}.")
        seen_ids.add(ext_id)
        packaged.append(result)

    packaged.sort(key=lambda item: item.catalog_entry["id"])

    timestamp = generated_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    catalog: dict[str, Any] = {
        "schemaVersion": 1,
        "generatedAt": timestamp,
        "baseUrl": normalized_base_url,
        "extensions": [item.catalog_entry for item in packaged],
    }

    index_path = out_dir / "index.json"
    index_path.write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    sums_lines: list[str] = [f"{_sha256_file(index_path)}  index.json"]
    for item in sorted(packaged, key=lambda p: p.archive_rel_path):
        sums_lines.append(f"{item.sha256}  {item.archive_rel_path}")

    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

    return catalog


def upload_catalog_to_r2(
    out_dir: Path,
    bucket: str = DEFAULT_BUCKET,
    prefix: str = DEFAULT_PREFIX,
) -> list[list[str]]:
    """Upload packaged .lbext files, SHA256SUMS.txt, and index.json to Cloudflare R2."""
    if shutil.which("wrangler") is None:
        raise CatalogError("--upload requested but 'wrangler' CLI was not found in PATH.")

    clean_prefix = prefix.strip("/")
    def _r2_key(rel_path: str) -> str:
        return f"{bucket}/{clean_prefix}/{rel_path}" if clean_prefix else f"{bucket}/{rel_path}"

    packages_dir = out_dir / "packages"
    uploads: list[tuple[Path, str, str, str]] = []

    # Upload immutable versioned packages first so index.json never references missing blobs.
    if packages_dir.is_dir():
        for archive in sorted(packages_dir.glob("*.lbext")):
            uploads.append((
                archive,
                f"packages/{archive.name}",
                "application/zip",
                CACHE_CONTROL_PACKAGE,
            ))

    sums_path = out_dir / "SHA256SUMS.txt"
    if sums_path.is_file():
        uploads.append((
            sums_path,
            "SHA256SUMS.txt",
            "text/plain; charset=utf-8",
            CACHE_CONTROL_SUMS,
        ))

    index_path = out_dir / "index.json"
    if not index_path.is_file():
        raise CatalogError(f"Expected {index_path} before uploading.")
    uploads.append((
        index_path,
        "index.json",
        "application/json",
        CACHE_CONTROL_INDEX,
    ))

    executed_cmds: list[list[str]] = []
    for local_file, rel_key, content_type, cache_control in uploads:
        cmd = [
            "wrangler",
            "r2",
            "object",
            "put",
            _r2_key(rel_key),
            "--file",
            str(local_file),
            "--content-type",
            content_type,
            "--cache-control",
            cache_control,
        ]
        subprocess.run(cmd, check=True)
        executed_cmds.append(cmd)

    return executed_cmds


def _default_schema_path() -> Path | None:
    repo_root = Path(__file__).resolve().parents[1]
    for candidate in (
        repo_root / "linebind-extension.schema.json",
        repo_root / "sdk" / "linebind-extension.schema.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Package Linebind extensions into deterministic .lbext archives and generate index.json."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("extensions"),
        help="Root directory containing extension subdirectories (default: extensions).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("dist/extensions"),
        help="Output directory for index.json, SHA256SUMS.txt, and packages/ (default: dist/extensions).",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Public base URL for downloadUrl links (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=_default_schema_path(),
        help="Optional path to linebind-extension.schema.json (used when jsonschema is installed).",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Upload generated catalog and .lbext packages to Cloudflare R2 via wrangler.",
    )
    parser.add_argument(
        "--bucket",
        default=DEFAULT_BUCKET,
        help=f"Cloudflare R2 bucket name when --upload is set (default: {DEFAULT_BUCKET}).",
    )
    parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=f"Key prefix inside the R2 bucket when --upload is set (default: {DEFAULT_PREFIX}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        catalog = build_catalog(
            source_dir=args.source,
            out_dir=args.out,
            base_url=args.base_url,
            schema_path=args.schema,
        )
        print(
            f"Packaged {len(catalog['extensions'])} extension(s) into {args.out} "
            f"(index.json + SHA256SUMS.txt):"
        )
        for ext in catalog["extensions"]:
            print(
                f"  - {ext['id']}@{ext['version']} ({ext['runtime']}, "
                f"{ext['sizeBytes']} bytes, sha256={ext['sha256'][:12]}...)"
            )
        if args.upload:
            cmds = upload_catalog_to_r2(
                out_dir=args.out,
                bucket=args.bucket,
                prefix=args.prefix,
            )
            print(
                f"Uploaded {len(cmds)} object(s) to R2 bucket "
                f"'{args.bucket}' under prefix '{args.prefix}'."
            )
    except (CatalogError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
