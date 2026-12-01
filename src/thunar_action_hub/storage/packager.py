import hashlib
import io
import json
import os
import posixpath
import re
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from thunar_action_hub.config import (
    expand_user_path_token,
    get_custom_icons_dir,
    get_managed_scripts_dir,
)
from thunar_action_hub.core.auditor import (
    _CASE_TERMINATORS,
    _ENV_ASSIGN_RE,
    _FILE_UTILITY_COMMANDS,
    _REDIR_OPERATOR_ONLY_RE,
    _REDIR_TOKEN_RE,
    _SEPARATORS,
    _SHELL_PREFIX_KEYWORDS,
    DependencyAuditor,
    _is_explicit_path,
    _tokenize_shell,
    extract_command_targets,
)
from thunar_action_hub.core.disabled_store import SCHEMA_VERSION as DISABLED_SCHEMA_VERSION
from thunar_action_hub.core.disabled_store import split_actions
from thunar_action_hub.core.models import (
    Action,
    ActionBundle,
    DisabledActionRecord,
    generate_unique_id,
)
from thunar_action_hub.core.uca_parser import UcaParseError, UcaParser

MANIFEST_SCHEMA_VERSION = 1
MAX_ARCHIVE_MEMBERS = 500
MAX_SINGLE_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024


class PackageError(Exception):
    """Raised when creating, validating, or extracting a .uca.tar.gz bundle fails."""


@dataclass(frozen=True, slots=True)
class BundledScriptEntry:
    archive_path: str
    portable_path: str
    target_subdir: Literal["managed"]
    rel_path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class BundledIconEntry:
    archive_path: str
    portable_original: str
    filename: str
    sha256: str


@dataclass(slots=True)
class LoadedArchive:
    bundle: ActionBundle
    script_entries: list[BundledScriptEntry] = field(default_factory=list)
    icon_entries: list[BundledIconEntry] = field(default_factory=list)
    script_payloads: dict[str, bytes] = field(default_factory=dict)
    icon_payloads: dict[str, bytes] = field(default_factory=dict)
    raw_actions_xml: str = ""
    raw_disabled_json: str | None = None


@dataclass(frozen=True, slots=True)
class ActionCollision:
    incoming: Action
    matched_by_id: Action | None
    matched_by_name: Action | None


@dataclass(frozen=True, slots=True)
class AssetCollision:
    asset_kind: Literal["script", "icon"]
    archive_path: str
    target_path: Path
    existing_sha256: str
    incoming_sha256: str


@dataclass(slots=True)
class CollisionReport:
    action_collisions: list[ActionCollision] = field(default_factory=list)
    script_collisions: list[AssetCollision] = field(default_factory=list)
    icon_collisions: list[AssetCollision] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        return bool(
            self.action_collisions or self.script_collisions or self.icon_collisions
        )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_home_in_text(text: str, home_dir: Path) -> str:
    home_str = str(home_dir.resolve(strict=False)).rstrip("/")
    if not home_str:
        return text
    pattern = re.compile(re.escape(home_str) + r"(?=/|$|[\s\"'=;|&])")
    return pattern.sub("$HOME", text)


def _find_managed_scripts_for_action(
    action: Action,
    *,
    home_dir: Path,
    scripts_dir: Path,
    auditor: DependencyAuditor,
) -> list[Path]:
    managed_root = scripts_dir.resolve(strict=False)
    audit_status = auditor.audit_action(action)

    found: list[Path] = []
    seen: set[Path] = set()

    def _maybe_add(candidate: Path) -> None:
        try:
            resolved = candidate.resolve(strict=False)
            if (
                resolved not in seen
                and resolved.is_relative_to(managed_root)
                and resolved.is_file()
            ):
                seen.add(resolved)
                found.append(resolved)
        except OSError as exc:
            raise PackageError(f"Failed to inspect script '{candidate}': {exc}") from exc

    for path_str in audit_status.resolved_scripts:
        _maybe_add(Path(path_str))

    for target in extract_command_targets(action.command):
        if _is_explicit_path(target):
            _maybe_add(expand_user_path_token(target, home_dir))
        elif ".." not in Path(target).parts and "\\" not in target:
            _maybe_add(managed_root / target)

    at_command_pos = True
    current_head: str | None = None
    for raw_tok in _tokenize_command_for_scripts(action.command):
        if raw_tok in _SEPARATORS:
            at_command_pos = True
            current_head = None
            continue
        cleaned_tok = _strip_command_placeholders(raw_tok).strip()
        if not cleaned_tok or cleaned_tok.startswith("-"):
            continue
        if at_command_pos and (
            _ENV_ASSIGN_RE.match(cleaned_tok) or cleaned_tok in _SHELL_PREFIX_KEYWORDS
        ):
            continue
        if at_command_pos:
            current_head = (
                Path(cleaned_tok).name if _is_explicit_path(cleaned_tok) else cleaned_tok
            )
        if _is_explicit_path(cleaned_tok):
            if at_command_pos or current_head not in _FILE_UTILITY_COMMANDS:
                _maybe_add(expand_user_path_token(cleaned_tok, home_dir))
            at_command_pos = False
        elif at_command_pos:
            if ".." not in Path(cleaned_tok).parts and "\\" not in cleaned_tok:
                _maybe_add(managed_root / cleaned_tok)
            at_command_pos = False

    return found


def _tokenize_command_for_scripts(command: str) -> list[str]:
    stripped = command.strip()
    if not stripped:
        return []
    try:
        raw_tokens = _tokenize_shell(stripped)
    except ValueError:
        return [tok.strip("'\"") for tok in stripped.split()]

    cleaned: list[str] = []
    idx = 0
    length = len(raw_tokens)
    while idx < length:
        tok = raw_tokens[idx]
        if tok in _SEPARATORS or tok in _CASE_TERMINATORS:
            cleaned.append(tok)
            idx += 1
            continue
        if _REDIR_TOKEN_RE.match(tok):
            if _REDIR_OPERATOR_ONLY_RE.match(tok):
                idx += 2
            else:
                idx += 1
            continue
        cleaned.append(tok)
        idx += 1
    return cleaned


def _strip_command_placeholders(token: str) -> str:
    return re.sub(
        r"%(?:%|[fFdDnNuU])",
        lambda m: "%" if m.group(0) == "%%" else "",
        token,
    )


def _looks_like_file_path(value: str) -> bool:
    trimmed = value.strip()
    if not trimmed:
        return False
    return "/" in trimmed or trimmed.startswith(("~", "$HOME", "${HOME}"))


def _validate_tar_member(member: tarfile.TarInfo) -> None:
    name = member.name
    if not name or "\x00" in name or "\\" in name:
        raise PackageError(f"Unsafe archive member name: {name!r}")
    if (
        name == "."
        or name.startswith("./")
        or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
    ):
        raise PackageError(f"Unsafe or non-canonical archive member path rejected: {name!r}")
    posix_path = PurePosixPath(name)
    if not posix_path.parts:
        raise PackageError(f"Empty or root-relative archive member rejected: {name!r}")
    if name.startswith("/") or ":" in posix_path.parts[0]:
        raise PackageError(f"Absolute or drive-prefixed archive path rejected: {name!r}")
    if any(part == ".." for part in posix_path.parts):
        raise PackageError(f"Path traversal archive member rejected: {name!r}")
    normalized = posixpath.normpath(name)
    if normalized in {"", ".", ".."} or normalized.startswith(("../", "/")):
        raise PackageError(f"Archive member escapes archive root: {name!r}")
    if member.issym() or member.islnk() or member.isfifo() or member.ischr() or member.isdev():
        raise PackageError(f"Unsupported special/link archive member rejected: {name!r}")
    if not (member.isreg() or member.isdir()):
        raise PackageError(f"Unsupported archive member type for {name!r}")
    if member.size < 0 or member.size > MAX_SINGLE_FILE_BYTES:
        raise PackageError(f"Archive member '{name}' exceeds size bounds ({member.size} bytes)")


def _validate_destination_path(
    rel_value: str,
    allowed_root: Path,
    *,
    allow_subdirs: bool,
    error_cls: type[Exception],
) -> Path:
    if not rel_value:
        raise error_cls("Destination path must not be empty")
    if "\x00" in rel_value or "\\" in rel_value:
        raise error_cls(f"Unsafe characters in destination path: {rel_value!r}")
    if (
        rel_value.startswith("/")
        or os.path.splitdrive(rel_value)[0]
        or ":" in rel_value.split("/", 1)[0]
    ):
        raise error_cls(f"Absolute or drive-prefixed destination path rejected: {rel_value!r}")

    segments = rel_value.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise error_cls(f"Unsafe path segment in destination path: {rel_value!r}")

    if not allow_subdirs and (len(segments) != 1 or Path(rel_value).name != rel_value):
        raise error_cls(f"Subdirectories are not allowed in destination path: {rel_value!r}")

    root_resolved = allowed_root.resolve(strict=False)
    target_resolved = (allowed_root / rel_value).resolve(strict=False)
    if target_resolved == root_resolved or not target_resolved.is_relative_to(root_resolved):
        raise error_cls(
            f"Destination path escapes allowed directory '{allowed_root}': {rel_value!r}"
        )
    return target_resolved


def _parse_manifest_scripts(
    raw_scripts: object,
    *,
    scripts_dir: Path | None = None,
) -> list[BundledScriptEntry]:
    if raw_scripts is None:
        return []
    if not isinstance(raw_scripts, list):
        raise PackageError("Invalid 'scripts' field in manifest.json")
    resolved_scripts_dir = (
        scripts_dir if scripts_dir is not None else get_managed_scripts_dir()
    )
    entries: list[BundledScriptEntry] = []
    seen_archive_paths: set[str] = set()
    seen_rel_paths: set[str] = set()
    for item in raw_scripts:
        if not isinstance(item, Mapping):
            raise PackageError("Invalid script entry in manifest.json")
        subdir = item.get("target_subdir")
        if subdir != "managed":
            raise PackageError(f"Invalid script target_subdir in manifest.json: {subdir!r}")
        archive_path = item.get("archive_path")
        portable_path = item.get("portable_path")
        rel_path = item.get("rel_path")
        digest = item.get("sha256")
        if not (
            isinstance(archive_path, str)
            and archive_path
            and isinstance(portable_path, str)
            and portable_path
            and isinstance(rel_path, str)
            and rel_path
            and isinstance(digest, str)
            and digest
        ):
            raise PackageError("Incomplete script metadata in manifest.json")
        if archive_path in seen_archive_paths:
            raise PackageError(f"Duplicate script archive_path in manifest.json: {archive_path!r}")
        seen_archive_paths.add(archive_path)

        norm_rel = PurePosixPath(rel_path).as_posix()
        if norm_rel in seen_rel_paths:
            raise PackageError(
                f"Duplicate script destination rel_path in manifest.json: {rel_path!r}"
            )
        seen_rel_paths.add(norm_rel)

        _validate_destination_path(
            rel_path,
            resolved_scripts_dir,
            allow_subdirs=True,
            error_cls=PackageError,
        )
        entries.append(
            BundledScriptEntry(
                archive_path=archive_path,
                portable_path=portable_path,
                target_subdir="managed",
                rel_path=rel_path,
                sha256=digest,
            )
        )
    return entries


def _parse_manifest_icons(
    raw_icons: object,
    *,
    icons_dir: Path | None = None,
) -> list[BundledIconEntry]:
    if raw_icons is None:
        return []
    if not isinstance(raw_icons, list):
        raise PackageError("Invalid 'icons' field in manifest.json")
    resolved_icons_dir = icons_dir if icons_dir is not None else get_custom_icons_dir()
    entries: list[BundledIconEntry] = []
    seen_filenames: dict[str, str] = {}
    for item in raw_icons:
        if not isinstance(item, Mapping):
            raise PackageError("Invalid icon entry in manifest.json")
        archive_path = item.get("archive_path")
        portable_original = item.get("portable_original")
        filename = item.get("filename")
        digest = item.get("sha256")
        if not (
            isinstance(archive_path, str)
            and archive_path
            and isinstance(portable_original, str)
            and portable_original
            and isinstance(filename, str)
            and filename
            and isinstance(digest, str)
            and digest
        ):
            raise PackageError("Incomplete icon metadata in manifest.json")
        if filename in seen_filenames and seen_filenames[filename] != archive_path:
            raise PackageError(f"Conflicting icon filename in manifest.json: {filename!r}")
        seen_filenames[filename] = archive_path

        _validate_destination_path(
            filename,
            resolved_icons_dir,
            allow_subdirs=False,
            error_cls=PackageError,
        )
        entries.append(
            BundledIconEntry(
                archive_path=archive_path,
                portable_original=portable_original,
                filename=filename,
                sha256=digest,
            )
        )
    return entries


class ActionPackager:
    def __init__(
        self,
        home_dir: Path | None = None,
        icons_dir: Path | None = None,
        scripts_dir: Path | None = None,
    ) -> None:
        self._explicit_home = home_dir
        self._explicit_icons_dir = icons_dir
        self._explicit_scripts_dir = scripts_dir
        self._parser = UcaParser()
        self._auditor = DependencyAuditor(home_dir=home_dir, scripts_dir=scripts_dir)

    @property
    def home_dir(self) -> Path:
        return self._explicit_home if self._explicit_home is not None else Path.home()

    @property
    def icons_dir(self) -> Path:
        return (
            self._explicit_icons_dir
            if self._explicit_icons_dir is not None
            else get_custom_icons_dir()
        )

    @property
    def scripts_dir(self) -> Path:
        return (
            self._explicit_scripts_dir
            if self._explicit_scripts_dir is not None
            else get_managed_scripts_dir()
        )

    def export_bundle(
        self,
        actions: Sequence[Action],
        output_path: Path,
        *,
        bundle_type: Literal["selective", "full_backup"] = "selective",
    ) -> ActionBundle:
        home = self.home_dir.resolve(strict=False)
        managed_dir = self.scripts_dir.resolve(strict=False)

        warnings: list[str] = []
        script_entries: list[BundledScriptEntry] = []
        script_files: dict[str, bytes] = {}
        seen_script_archive: set[str] = set()

        icon_entries: list[BundledIconEntry] = []
        icon_files: dict[str, bytes] = {}
        seen_icon_orig: dict[str, str] = {}
        used_icon_archive_paths: set[str] = set()

        normalized_actions: list[Action] = []
        for action in actions:
            managed_paths = _find_managed_scripts_for_action(
                action,
                home_dir=home,
                scripts_dir=managed_dir,
                auditor=self._auditor,
            )
            for expanded in managed_paths:
                rel = expanded.relative_to(managed_dir).as_posix()
                archive_path = f"scripts/{rel}"
                portable_path = _normalize_home_in_text(str(expanded), home)
                if archive_path not in seen_script_archive:
                    seen_script_archive.add(archive_path)
                    try:
                        payload = expanded.read_bytes()
                    except OSError as exc:
                        raise PackageError(
                            f"Failed to read script '{expanded}': {exc}"
                        ) from exc
                    script_files[archive_path] = payload
                    script_entries.append(
                        BundledScriptEntry(
                            archive_path=archive_path,
                            portable_path=portable_path,
                            target_subdir="managed",
                            rel_path=rel,
                            sha256=sha256_bytes(payload),
                        )
                    )

            portable_icon = _normalize_home_in_text(action.icon, home)
            if _looks_like_file_path(action.icon):
                icon_candidate = expand_user_path_token(action.icon, home)
                try:
                    icon_is_file = icon_candidate.exists() and icon_candidate.is_file()
                except OSError as exc:
                    raise PackageError(
                        f"Failed to inspect icon '{icon_candidate}': {exc}"
                    ) from exc
                if icon_is_file:
                    if portable_icon not in seen_icon_orig:
                        try:
                            icon_payload = icon_candidate.read_bytes()
                        except OSError as exc:
                            raise PackageError(
                                f"Failed to read icon '{icon_candidate}': {exc}"
                            ) from exc
                        icon_digest = sha256_bytes(icon_payload)
                        base_name = icon_candidate.name
                        archive_path = f"icons/{base_name}"
                        suffix_idx = 2
                        while (
                            archive_path in used_icon_archive_paths
                            and sha256_bytes(icon_files[archive_path]) != icon_digest
                        ):
                            archive_path = f"icons/{suffix_idx}_{base_name}"
                            suffix_idx += 1
                        if archive_path not in used_icon_archive_paths:
                            used_icon_archive_paths.add(archive_path)
                            icon_files[archive_path] = icon_payload
                        seen_icon_orig[portable_icon] = archive_path
                        icon_entries.append(
                            BundledIconEntry(
                                archive_path=archive_path,
                                portable_original=portable_icon,
                                filename=PurePosixPath(archive_path).name,
                                sha256=icon_digest,
                            )
                        )

            normalized_actions.append(
                replace(
                    action,
                    command=_normalize_home_in_text(action.command, home),
                    icon=portable_icon,
                )
            )

        enabled_actions, disabled_records = split_actions(normalized_actions)
        actions_xml = self._parser.serialize(enabled_actions, include_disabled=False)
        actions_xml_bytes = actions_xml.encode("utf-8")

        include_disabled_json = bundle_type == "full_backup" or bool(disabled_records)
        disabled_bytes: bytes | None = None
        if include_disabled_json:
            disabled_payload = {
                "schema_version": DISABLED_SCHEMA_VERSION,
                "disabled_actions": [rec.to_dict() for rec in disabled_records],
            }
            disabled_bytes = (
                json.dumps(disabled_payload, indent=2, ensure_ascii=False) + "\n"
            ).encode("utf-8")

        checksums: dict[str, str] = {"actions.xml": sha256_bytes(actions_xml_bytes)}
        if disabled_bytes is not None:
            checksums["disabled_actions.json"] = sha256_bytes(disabled_bytes)
        for path_key, data in script_files.items():
            checksums[path_key] = sha256_bytes(data)
        for path_key, data in icon_files.items():
            checksums[path_key] = sha256_bytes(data)

        created_at = datetime.now(UTC).isoformat()
        manifest = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "created_at": created_at,
            "bundle_type": bundle_type,
            "home_placeholder": "$HOME",
            "scripts": [
                {
                    "archive_path": entry.archive_path,
                    "portable_path": entry.portable_path,
                    "target_subdir": entry.target_subdir,
                    "rel_path": entry.rel_path,
                    "sha256": entry.sha256,
                }
                for entry in script_entries
            ],
            "icons": [
                {
                    "archive_path": entry.archive_path,
                    "portable_original": entry.portable_original,
                    "filename": entry.filename,
                    "sha256": entry.sha256,
                }
                for entry in icon_entries
            ],
            "checksums": checksums,
            "warnings": warnings,
        }
        manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )

        self._write_archive_atomically(
            output_path,
            manifest_bytes=manifest_bytes,
            actions_xml_bytes=actions_xml_bytes,
            disabled_bytes=disabled_bytes,
            script_files=script_files,
            icon_files=icon_files,
        )

        return ActionBundle(
            schema_version=MANIFEST_SCHEMA_VERSION,
            created_at=created_at,
            bundle_type=bundle_type,
            actions=enabled_actions,
            disabled_records=disabled_records,
            scripts={entry.archive_path: entry.portable_path for entry in script_entries},
            icons={entry.archive_path: entry.portable_original for entry in icon_entries},
            checksums=checksums,
            warnings=warnings,
        )

    def _write_archive_atomically(
        self,
        output_path: Path,
        *,
        manifest_bytes: bytes,
        actions_xml_bytes: bytes,
        disabled_bytes: bytes | None,
        script_files: Mapping[str, bytes],
        icon_files: Mapping[str, bytes],
    ) -> None:
        tmp_path: Path | None = None
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=output_path.parent,
                prefix=f".tmp_{output_path.name}_",
            )
            tmp_path = Path(tmp_name)
            os.close(fd)
            with open(tmp_path, "wb") as raw_file:
                with tarfile.open(fileobj=raw_file, mode="w:gz") as tar:
                    self._add_bytes_to_tar(tar, "manifest.json", manifest_bytes, mode=0o644)
                    self._add_bytes_to_tar(tar, "actions.xml", actions_xml_bytes, mode=0o644)
                    if disabled_bytes is not None:
                        self._add_bytes_to_tar(
                            tar, "disabled_actions.json", disabled_bytes, mode=0o644
                        )
                    for archive_name, payload in sorted(script_files.items()):
                        self._add_bytes_to_tar(tar, archive_name, payload, mode=0o755)
                    for archive_name, payload in sorted(icon_files.items()):
                        self._add_bytes_to_tar(tar, archive_name, payload, mode=0o644)
                raw_file.flush()
                os.fsync(raw_file.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, output_path)
            tmp_path = None
        except OSError as exc:
            raise PackageError(f"Failed to write archive '{output_path}': {exc}") from exc
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    @staticmethod
    def _add_bytes_to_tar(
        tar: tarfile.TarFile,
        arcname: str,
        payload: bytes,
        *,
        mode: int,
    ) -> None:
        info = tarfile.TarInfo(name=arcname)
        info.size = len(payload)
        info.mode = mode
        tar.addfile(info, io.BytesIO(payload))

    def inspect_archive(self, archive_path: Path) -> LoadedArchive:
        if not archive_path.exists():
            raise PackageError(f"Archive does not exist: {archive_path}")

        extracted_files: dict[str, bytes] = {}
        try:
            total_size = 0
            seen_members: set[str] = set()
            with tarfile.open(archive_path, "r:gz") as tar:
                for member_count, member in enumerate(tar, start=1):
                    if member_count > MAX_ARCHIVE_MEMBERS:
                        raise PackageError(
                            "Archive exceeds maximum member limit "
                            f"(>{MAX_ARCHIVE_MEMBERS})"
                        )
                    _validate_tar_member(member)
                    canonical_name = member.name.rstrip("/")
                    if canonical_name in seen_members:
                        raise PackageError(
                            f"Duplicate archive member rejected: {member.name!r}"
                        )
                    seen_members.add(canonical_name)
                    if member.isdir():
                        continue
                    total_size += member.size
                    if total_size > MAX_TOTAL_UNCOMPRESSED_BYTES:
                        raise PackageError(
                            "Archive exceeds maximum uncompressed size limit"
                        )
                    source = tar.extractfile(member)
                    if source is None:
                        raise PackageError(f"Unable to read archive member '{member.name}'")
                    with source:
                        data = source.read(MAX_SINGLE_FILE_BYTES + 1)
                    if len(data) > MAX_SINGLE_FILE_BYTES or len(data) != member.size:
                        raise PackageError(
                            f"Archive member '{member.name}' size mismatch"
                        )
                    extracted_files[member.name] = data
        except PackageError:
            raise
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise PackageError(f"Invalid or corrupt archive '{archive_path}': {exc}") from exc

        manifest_raw = extracted_files.get("manifest.json")
        if manifest_raw is None:
            raise PackageError("Archive is missing manifest.json")
        try:
            manifest_obj: object = json.loads(manifest_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackageError(f"Invalid manifest.json: {exc}") from exc
        if not isinstance(manifest_obj, dict):
            raise PackageError("manifest.json must be a JSON object")
        if manifest_obj.get("schema_version") != MANIFEST_SCHEMA_VERSION:
            raise PackageError("Unsupported manifest schema_version")

        bundle_type_raw = manifest_obj.get("bundle_type", "selective")
        if bundle_type_raw not in {"selective", "full_backup"}:
            raise PackageError(f"Invalid bundle_type in manifest.json: {bundle_type_raw!r}")
        bundle_type: Literal["selective", "full_backup"] = (
            "full_backup" if bundle_type_raw == "full_backup" else "selective"
        )

        checksums_raw = manifest_obj.get("checksums")
        if not isinstance(checksums_raw, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in checksums_raw.items()
        ):
            raise PackageError("Invalid 'checksums' map in manifest.json")
        checksums: dict[str, str] = dict(checksums_raw)

        for rel_path, expected_digest in checksums.items():
            payload = extracted_files.get(rel_path)
            if payload is None:
                raise PackageError(f"Archive missing checksummed file: {rel_path}")
            actual_digest = sha256_bytes(payload)
            if actual_digest != expected_digest:
                raise PackageError(f"Checksum mismatch for '{rel_path}'")

        for extracted_name in extracted_files:
            if extracted_name != "manifest.json" and extracted_name not in checksums:
                raise PackageError(
                    f"Archive contains unchecksummed or unexpected member: {extracted_name!r}"
                )

        xml_bytes = extracted_files.get("actions.xml")
        if xml_bytes is None or "actions.xml" not in checksums:
            raise PackageError("Archive is missing actions.xml or its checksum")
        try:
            raw_actions_xml = xml_bytes.decode("utf-8")
            actions = self._parser.parse_string(raw_actions_xml)
        except (UnicodeDecodeError, UcaParseError) as exc:
            raise PackageError(f"Invalid actions.xml in archive: {exc}") from exc

        disabled_records: list[DisabledActionRecord] = []
        raw_disabled_json: str | None = None
        if "disabled_actions.json" in extracted_files:
            if "disabled_actions.json" not in checksums:
                raise PackageError("Archive disabled_actions.json is missing checksum")
            try:
                raw_disabled_json = extracted_files["disabled_actions.json"].decode("utf-8")
                disabled_obj: object = json.loads(raw_disabled_json)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PackageError(f"Invalid disabled_actions.json in archive: {exc}") from exc
            if not isinstance(disabled_obj, dict) or not isinstance(
                disabled_obj.get("disabled_actions"), list
            ):
                raise PackageError("Invalid disabled_actions.json structure in archive")
            for entry in disabled_obj["disabled_actions"]:
                if not isinstance(entry, dict):
                    raise PackageError("Invalid disabled action record in archive")
                try:
                    disabled_records.append(DisabledActionRecord.from_dict(entry))
                except ValueError as exc:
                    raise PackageError(f"Invalid disabled action record: {exc}") from exc

        script_entries = _parse_manifest_scripts(
            manifest_obj.get("scripts"), scripts_dir=self.scripts_dir
        )
        icon_entries = _parse_manifest_icons(
            manifest_obj.get("icons"), icons_dir=self.icons_dir
        )

        script_payloads: dict[str, bytes] = {}
        for s_entry in script_entries:
            payload = extracted_files.get(s_entry.archive_path)
            if payload is None:
                raise PackageError(f"Archive missing script '{s_entry.archive_path}'")
            if sha256_bytes(payload) != s_entry.sha256:
                raise PackageError(f"Script checksum mismatch for '{s_entry.archive_path}'")
            script_payloads[s_entry.archive_path] = payload

        icon_payloads: dict[str, bytes] = {}
        for i_entry in icon_entries:
            payload = extracted_files.get(i_entry.archive_path)
            if payload is None:
                raise PackageError(f"Archive missing icon '{i_entry.archive_path}'")
            if sha256_bytes(payload) != i_entry.sha256:
                raise PackageError(f"Icon checksum mismatch for '{i_entry.archive_path}'")
            icon_payloads[i_entry.archive_path] = payload

        warnings_raw = manifest_obj.get("warnings", [])
        warnings = (
            [str(w) for w in warnings_raw]
            if isinstance(warnings_raw, list)
            else []
        )

        seen_uids: set[str] = set()
        deduped_actions: list[Action] = []
        for act in actions:
            if act.unique_id in seen_uids:
                deduped_actions.append(replace(act, unique_id=generate_unique_id()))
            else:
                seen_uids.add(act.unique_id)
                deduped_actions.append(act)

        deduped_disabled: list[DisabledActionRecord] = []
        for rec in disabled_records:
            if rec.action.unique_id in seen_uids:
                deduped_disabled.append(
                    replace(rec, action=replace(rec.action, unique_id=generate_unique_id()))
                )
            else:
                seen_uids.add(rec.action.unique_id)
                deduped_disabled.append(rec)

        created_at = str(manifest_obj.get("created_at", ""))
        bundle = ActionBundle(
            schema_version=MANIFEST_SCHEMA_VERSION,
            created_at=created_at,
            bundle_type=bundle_type,
            actions=deduped_actions,
            disabled_records=deduped_disabled,
            scripts={e.archive_path: e.portable_path for e in script_entries},
            icons={e.archive_path: e.portable_original for e in icon_entries},
            checksums=checksums,
            warnings=warnings,
        )
        return LoadedArchive(
            bundle=bundle,
            script_entries=script_entries,
            icon_entries=icon_entries,
            script_payloads=script_payloads,
            icon_payloads=icon_payloads,
            raw_actions_xml=raw_actions_xml,
            raw_disabled_json=raw_disabled_json,
        )

    def detect_collisions(
        self,
        loaded: LoadedArchive,
        existing_actions: Sequence[Action],
    ) -> CollisionReport:
        by_id = {action.unique_id: action for action in existing_actions}
        by_name: dict[str, Action] = {}
        for action in existing_actions:
            if action.name and action.name not in by_name:
                by_name[action.name] = action

        incoming_all = [
            *loaded.bundle.actions,
            *[rec.action for rec in loaded.bundle.disabled_records],
        ]
        action_collisions: list[ActionCollision] = []
        for incoming in incoming_all:
            id_match = by_id.get(incoming.unique_id)
            name_match: Action | None
            if id_match is not None and id_match.name == incoming.name:
                name_match = id_match
            else:
                name_match = by_name.get(incoming.name) if incoming.name else None
            if id_match is not None or name_match is not None:
                action_collisions.append(
                    ActionCollision(
                        incoming=incoming,
                        matched_by_id=id_match,
                        matched_by_name=name_match,
                    )
                )

        scripts_dir = self.scripts_dir
        script_collisions: list[AssetCollision] = []
        for entry in loaded.script_entries:
            target_path = _validate_destination_path(
                entry.rel_path,
                scripts_dir,
                allow_subdirs=True,
                error_cls=PackageError,
            )
            try:
                is_existing_script = target_path.exists() and target_path.is_file()
                existing_digest = sha256_file(target_path) if is_existing_script else None
            except OSError as exc:
                raise PackageError(
                    f"Failed to inspect existing script '{target_path}': {exc}"
                ) from exc
            if existing_digest is not None and existing_digest != entry.sha256:
                script_collisions.append(
                    AssetCollision(
                        asset_kind="script",
                        archive_path=entry.archive_path,
                        target_path=target_path,
                        existing_sha256=existing_digest,
                        incoming_sha256=entry.sha256,
                    )
                )

        icons_dir = self.icons_dir
        icon_collisions: list[AssetCollision] = []
        seen_icon_archives: set[str] = set()
        for icon_entry in loaded.icon_entries:
            target_path = _validate_destination_path(
                icon_entry.filename,
                icons_dir,
                allow_subdirs=False,
                error_cls=PackageError,
            )
            if icon_entry.archive_path in seen_icon_archives:
                continue
            seen_icon_archives.add(icon_entry.archive_path)
            try:
                is_existing_icon = target_path.exists() and target_path.is_file()
                existing_digest = sha256_file(target_path) if is_existing_icon else None
            except OSError as exc:
                raise PackageError(
                    f"Failed to inspect existing icon '{target_path}': {exc}"
                ) from exc
            if existing_digest is not None and existing_digest != icon_entry.sha256:
                icon_collisions.append(
                    AssetCollision(
                        asset_kind="icon",
                        archive_path=icon_entry.archive_path,
                        target_path=target_path,
                        existing_sha256=existing_digest,
                        incoming_sha256=icon_entry.sha256,
                    )
                )

        return CollisionReport(
            action_collisions=action_collisions,
            script_collisions=script_collisions,
            icon_collisions=icon_collisions,
        )
