import io
import json
import tarfile
import tempfile
from pathlib import Path

import pytest

from thunar_action_hub.core.models import Action, ActionBundle
from thunar_action_hub.storage.packager import (
    ActionPackager,
    BundledIconEntry,
    BundledScriptEntry,
    LoadedArchive,
    PackageError,
    sha256_bytes,
)


def _build_malicious_tar(archive_path: Path, builder: list[tuple[tarfile.TarInfo, bytes]]) -> None:
    with tarfile.open(archive_path, "w:gz") as tar:
        for info, data in builder:
            tar.addfile(info, io.BytesIO(data))


def test_selective_export_and_inspect_round_trip(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    managed_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    ext_bin = tmp_home / "bin"
    pics = tmp_home / "Pictures"
    managed_dir.mkdir(parents=True)
    ext_bin.mkdir(parents=True)
    pics.mkdir(parents=True)

    m1 = managed_dir / "run.sh"
    m1.write_text("#!/bin/sh\necho managed1\n", encoding="utf-8")
    m1.chmod(0o755)

    m2 = managed_dir / "sub" / "helper.sh"
    m2.parent.mkdir(parents=True)
    m2.write_text("#!/bin/sh\necho managed2\n", encoding="utf-8")
    m2.chmod(0o755)

    ext_script = ext_bin / "external_only.sh"
    ext_script.write_text("#!/bin/sh\necho ext\n", encoding="utf-8")
    ext_script.chmod(0o755)

    icon1 = pics / "logo.png"
    icon1.write_bytes(b"PNG-LOGO-1")
    icon2_dir = tmp_home / "Icons"
    icon2_dir.mkdir()
    icon2 = icon2_dir / "logo.png"
    icon2.write_bytes(b"PNG-LOGO-2")

    actions = [
        Action(
            unique_id="1-1",
            name="Run Managed",
            icon=str(icon1),
            command=f"{m1} %f",
            enabled=True,
        ),
        Action(
            unique_id="1-2",
            name="Run Managed Sub",
            icon=str(icon2),
            command=f'bash -c "{m2} %f"',
            enabled=False,
        ),
        Action(
            unique_id="1-3",
            name="External Bin Script",
            icon="utilities-terminal",
            command=f"{ext_script} %f",
            enabled=True,
        ),
    ]

    archive_path = tmp_path / "export.uca.tar.gz"
    packager = ActionPackager()
    bundle = packager.export_bundle(actions, archive_path, bundle_type="selective")

    assert archive_path.exists()
    assert set(bundle.scripts.keys()) == {"scripts/run.sh", "scripts/sub/helper.sh"}
    assert len(bundle.icons) == 2
    assert bundle.warnings == []

    loaded = packager.inspect_archive(archive_path)
    assert len(loaded.bundle.actions) == 2
    assert len(loaded.bundle.disabled_records) == 1
    assert loaded.bundle.actions[0].icon == "$HOME/Pictures/logo.png"
    assert loaded.bundle.actions[1].icon == "utilities-terminal"
    assert loaded.bundle.disabled_records[0].action.enabled is False


def test_full_backup_writes_disabled_store_even_when_empty(
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "backup.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [Action(unique_id="10-1", name="One", command="echo 1")],
        archive_path,
        bundle_type="full_backup",
    )
    loaded = packager.inspect_archive(archive_path)
    assert loaded.bundle.bundle_type == "full_backup"
    assert loaded.raw_disabled_json is not None


def test_collision_detection_checks_actions_and_differing_assets(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    script = scripts_dir / "tool.sh"
    script.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
    script.chmod(0o755)

    icon_src = tmp_home / "my.png"
    icon_src.write_bytes(b"ICON-V1")

    packager = ActionPackager()
    archive = tmp_path / "bundle.uca.tar.gz"
    incoming_action = Action(
        unique_id="100-1",
        name="My Tool",
        icon=str(icon_src),
        command=f"{script} %f",
    )
    packager.export_bundle([incoming_action], archive)
    loaded = packager.inspect_archive(archive)

    deployed_icon = xdg_data_home / "thunar-action-hub" / "icons" / "my.png"
    deployed_icon.parent.mkdir(parents=True)
    deployed_icon.write_bytes(b"ICON-V1")
    no_asset_conflict = packager.detect_collisions(loaded, [])
    assert not no_asset_conflict.has_conflicts

    script.write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
    deployed_icon.write_bytes(b"ICON-V2")
    existing = [Action(unique_id="100-1", name="Other", command="ls")]
    report = packager.detect_collisions(loaded, existing)
    assert report.has_conflicts
    assert len(report.action_collisions) == 1
    assert len(report.script_collisions) == 1
    assert len(report.icon_collisions) == 1


def test_rejects_traversal_symlinks_checksum_mismatch_and_leaks_no_tempdirs(
    tmp_path: Path,
) -> None:
    packager = ActionPackager()
    before_tmp = set(Path(tempfile.gettempdir()).glob("uca_hub_stage_*"))

    with pytest.raises(PackageError):
        packager.inspect_archive(tmp_path / "missing.uca.tar.gz")

    traversal_tar = tmp_path / "traversal.uca.tar.gz"
    info_trav = tarfile.TarInfo(name="../evil.txt")
    info_trav.size = 3
    _build_malicious_tar(traversal_tar, [(info_trav, b"bad")])
    with pytest.raises(PackageError):
        packager.inspect_archive(traversal_tar)

    abs_tar = tmp_path / "abs.uca.tar.gz"
    info_abs = tarfile.TarInfo(name="/etc/evil")
    info_abs.size = 3
    _build_malicious_tar(abs_tar, [(info_abs, b"bad")])
    with pytest.raises(PackageError):
        packager.inspect_archive(abs_tar)

    sym_tar = tmp_path / "symlink.uca.tar.gz"
    info_sym = tarfile.TarInfo(name="scripts/bin/link.sh")
    info_sym.type = tarfile.SYMTYPE
    info_sym.linkname = "/etc/passwd"
    _build_malicious_tar(sym_tar, [(info_sym, b"")])
    with pytest.raises(PackageError):
        packager.inspect_archive(sym_tar)

    good_tar = tmp_path / "good.uca.tar.gz"
    packager.export_bundle([Action(unique_id="1", name="A", command="ls")], good_tar)
    tampered_tar = tmp_path / "tampered.uca.tar.gz"
    with tarfile.open(good_tar, "r:gz") as src, tarfile.open(tampered_tar, "w:gz") as dst:
        for member in src.getmembers():
            raw = src.extractfile(member)
            data = raw.read() if raw is not None else b""
            if member.name == "manifest.json":
                manifest = json.loads(data.decode("utf-8"))
                manifest["checksums"]["actions.xml"] = "0" * 64
                data = json.dumps(manifest).encode("utf-8")
            new_info = tarfile.TarInfo(name=member.name)
            new_info.size = len(data)
            dst.addfile(new_info, io.BytesIO(data))
    with pytest.raises(PackageError):
        packager.inspect_archive(tampered_tar)

    after_tmp = set(Path(tempfile.gettempdir()).glob("uca_hub_stage_*"))
    assert before_tmp == after_tmp


def test_export_bundle_includes_only_managed_scripts_and_skips_external_bin(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    managed_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    ext_bin = tmp_home / "bin"
    ext_local_bin = tmp_home / ".local" / "bin"
    managed_dir.mkdir(parents=True, exist_ok=True)
    ext_bin.mkdir(parents=True, exist_ok=True)
    ext_local_bin.mkdir(parents=True, exist_ok=True)

    managed_spec = managed_dir / "spectrogram"
    managed_spec.write_text("#!/bin/sh\necho spectrogram\n", encoding="utf-8")
    managed_spec.chmod(0o755)

    ext_script = ext_bin / "external_tool"
    ext_script.write_text("#!/bin/sh\necho external\n", encoding="utf-8")
    ext_script.chmod(0o755)

    ext_local = ext_local_bin / "local_only"
    ext_local.write_text("#!/bin/sh\necho local\n", encoding="utf-8")
    ext_local.chmod(0o755)

    archive_path = tmp_path / "managed_only.uca.tar.gz"
    packager = ActionPackager()
    bundle = packager.export_bundle(
        [
            Action(
                unique_id="m-1",
                name="Managed Bare",
                command="spectrogram %F",
                enabled=True,
            ),
            Action(
                unique_id="m-2",
                name="Managed Explicit",
                command=f"bash {managed_spec} %F",
                enabled=True,
            ),
            Action(
                unique_id="e-1",
                name="External Bin",
                command="~/bin/external_tool %F",
                enabled=True,
            ),
            Action(
                unique_id="e-2",
                name="External Local Bin",
                command="~/.local/bin/local_only %F",
                enabled=True,
            ),
        ],
        archive_path,
        bundle_type="selective",
    )

    assert set(bundle.scripts.keys()) == {"scripts/spectrogram"}
    assert bundle.warnings == []

    loaded = packager.inspect_archive(archive_path)
    assert len(loaded.bundle.actions) == 4
    assert list(loaded.script_payloads.keys()) == ["scripts/spectrogram"]
    assert loaded.script_payloads["scripts/spectrogram"] == b"#!/bin/sh\necho spectrogram\n"


def _write_crafted_manifest_bundle(
    archive_path: Path,
    *,
    scripts: list[dict[str, str]] | None = None,
    icons: list[dict[str, str]] | None = None,
    script_payload: bytes = b"#!/bin/sh\necho pwn\n",
    icon_payload: bytes = b"PNG",
) -> None:
    xml_bytes = b'<?xml version="1.0" encoding="UTF-8"?>\n<actions />\n'
    checksums: dict[str, str] = {"actions.xml": sha256_bytes(xml_bytes)}
    members: list[tuple[tarfile.TarInfo, bytes]] = []

    script_entries = scripts or []
    for entry in script_entries:
        arc = entry["archive_path"]
        checksums[arc] = sha256_bytes(script_payload)
        entry["sha256"] = checksums[arc]
        info = tarfile.TarInfo(name=arc)
        info.size = len(script_payload)
        members.append((info, script_payload))

    icon_entries = icons or []
    for entry in icon_entries:
        arc = entry["archive_path"]
        checksums[arc] = sha256_bytes(icon_payload)
        entry["sha256"] = checksums[arc]
        info = tarfile.TarInfo(name=arc)
        info.size = len(icon_payload)
        members.append((info, icon_payload))

    manifest_bytes = json.dumps(
        {
            "schema_version": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "bundle_type": "selective",
            "scripts": script_entries,
            "icons": icon_entries,
            "checksums": checksums,
            "warnings": [],
        }
    ).encode("utf-8")

    manifest_info = tarfile.TarInfo(name="manifest.json")
    manifest_info.size = len(manifest_bytes)
    xml_info = tarfile.TarInfo(name="actions.xml")
    xml_info.size = len(xml_bytes)

    _build_malicious_tar(
        archive_path,
        [(manifest_info, manifest_bytes), (xml_info, xml_bytes), *members],
    )


@pytest.mark.parametrize(
    "bad_rel_path",
    [
        "../../.bashrc",
        "/tmp/malicious.sh",
        "sub/./evil.sh",
        "sub/../evil.sh",
        r"sub\evil.sh",
        "C:evil.sh",
        "evil\x00.sh",
        ".",
        "..",
        "/",
    ],
)
def test_inspect_rejects_malicious_manifest_script_paths_before_hashing(
    tmp_path: Path,
    tmp_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_rel_path: str,
) -> None:
    outside_target = tmp_home / ".bashrc"
    outside_target.write_text("ORIGINAL", encoding="utf-8")
    hashed_paths: list[Path] = []
    monkeypatch.setattr(
        "thunar_action_hub.storage.packager.sha256_file",
        lambda p: hashed_paths.append(p) or "0" * 64,
    )

    archive_path = tmp_path / "malicious_script.uca.tar.gz"
    _write_crafted_manifest_bundle(
        archive_path,
        scripts=[
            {
                "archive_path": "scripts/payload.sh",
                "portable_path": "$HOME/.local/share/thunar-action-hub/scripts/payload.sh",
                "target_subdir": "managed",
                "rel_path": bad_rel_path,
            }
        ],
    )

    packager = ActionPackager()
    with pytest.raises(PackageError):
        packager.inspect_archive(archive_path)
    assert hashed_paths == []
    assert outside_target.read_text(encoding="utf-8") == "ORIGINAL"


@pytest.mark.parametrize(
    "bad_icon_filename",
    [
        "sub/evil.png",
        "../../evil.png",
        "/tmp/evil.png",
        r"sub\evil.png",
        "C:evil.png",
        "evil\x00.png",
        ".",
    ],
)
def test_inspect_rejects_malicious_manifest_icon_filenames(
    tmp_path: Path,
    bad_icon_filename: str,
) -> None:
    archive_path = tmp_path / "malicious_icon.uca.tar.gz"
    _write_crafted_manifest_bundle(
        archive_path,
        icons=[
            {
                "archive_path": "icons/evil.png",
                "portable_original": "$HOME/Pictures/evil.png",
                "filename": bad_icon_filename,
            }
        ],
    )

    with pytest.raises(PackageError):
        ActionPackager().inspect_archive(archive_path)


def test_detect_collisions_blocks_symlink_escape_and_never_hashes_outside_roots(
    tmp_path: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("SECRET", encoding="utf-8")
    (scripts_dir / "escape.sh").symlink_to(secret)

    hashed_paths: list[Path] = []
    monkeypatch.setattr(
        "thunar_action_hub.storage.packager.sha256_file",
        lambda p: hashed_paths.append(p) or "0" * 64,
    )

    loaded = LoadedArchive(
        bundle=ActionBundle(),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/escape.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/escape.sh",
                target_subdir="managed",
                rel_path="escape.sh",
                sha256="a" * 64,
            )
        ],
    )
    with pytest.raises(PackageError):
        ActionPackager().detect_collisions(loaded, [])
    assert hashed_paths == []

    bad_icon_loaded = LoadedArchive(
        bundle=ActionBundle(),
        icon_entries=[
            BundledIconEntry(
                archive_path="icons/evil.png",
                portable_original="$HOME/evil.png",
                filename="sub/evil.png",
                sha256="b" * 64,
            )
        ],
    )
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(PackageError):
        ActionPackager().detect_collisions(bad_icon_loaded, [])
    assert hashed_paths == []
