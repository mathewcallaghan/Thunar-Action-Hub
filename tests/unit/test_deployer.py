import os
from pathlib import Path

import pytest

from thunar_action_hub.core.models import Action, ActionBundle, AssetConflictPolicy
from thunar_action_hub.storage.deployer import AssetDeployer, AssetDeployError
from thunar_action_hub.storage.packager import (
    ActionPackager,
    BundledIconEntry,
    BundledScriptEntry,
    LoadedArchive,
)


def test_cross_home_deployment_rewrites_enabled_and_disabled_actions(
    tmp_path: Path,
) -> None:
    alice_home = tmp_path / "alice"
    alice_icons = tmp_path / "alice_data" / "icons"
    alice_scripts = alice_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    alice_scripts.mkdir(parents=True)
    (alice_home / "Pictures").mkdir(parents=True)

    s1 = alice_scripts / "do_it.sh"
    s1.write_text("#!/bin/sh\necho alice\n", encoding="utf-8")
    s1.chmod(0o755)
    s2 = alice_scripts / "sub" / "disabled_helper.sh"
    s2.parent.mkdir(parents=True)
    s2.write_text("#!/bin/sh\necho disabled\n", encoding="utf-8")
    s2.chmod(0o755)
    icon_file = alice_home / "Pictures" / "custom.png"
    icon_file.write_bytes(b"PNG-DATA")

    packager = ActionPackager(
        home_dir=alice_home, icons_dir=alice_icons, scripts_dir=alice_scripts
    )
    archive = tmp_path / "portable.uca.tar.gz"
    packager.export_bundle(
        [
            Action(
                unique_id="1-1",
                name="Enabled",
                icon=str(icon_file),
                command=f"{s1} %f && {s1}.bak",
                enabled=True,
            ),
            Action(
                unique_id="1-2",
                name="Disabled",
                icon=str(icon_file),
                command=f"{s2} %f",
                enabled=False,
            ),
        ],
        archive,
        bundle_type="full_backup",
    )

    loaded = packager.inspect_archive(archive)

    bob_home = tmp_path / "bob"
    bob_icons = tmp_path / "bob_data" / "thunar-action-hub" / "icons"
    bob_scripts = bob_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    deployer = AssetDeployer(
        home_dir=bob_home, icons_dir=bob_icons, scripts_dir=bob_scripts
    )
    result = deployer.deploy_bundle(loaded)

    expected_s1 = bob_scripts / "do_it.sh"
    expected_s2 = bob_scripts / "sub" / "disabled_helper.sh"
    expected_icon = bob_icons / "custom.png"

    assert expected_s1.exists() and os.access(expected_s1, os.X_OK)
    assert expected_s2.exists() and os.access(expected_s2, os.X_OK)
    assert expected_icon.read_bytes() == b"PNG-DATA"

    assert (
        result.actions[0].command
        == f"{expected_s1} %f && {bob_home}/.local/share/thunar-action-hub/scripts/do_it.sh.bak"
    )
    assert result.actions[0].icon == str(expected_icon)
    assert result.disabled_records[0].action.command == f"{expected_s2} %f"
    assert result.disabled_records[0].action.icon == str(expected_icon)


def test_asset_conflict_policies_keep_overwrite_and_rename(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    script = scripts_dir / "tool.sh"
    script.write_text("#!/bin/sh\necho new\n", encoding="utf-8")
    script.chmod(0o755)

    icon_src = tmp_home / "icon.svg"
    icon_src.write_bytes(b"<svg>new</svg>")

    packager = ActionPackager()
    archive = tmp_path / "bundle.uca.tar.gz"
    packager.export_bundle(
        [
            Action(
                unique_id="1",
                name="Tool",
                icon=str(icon_src),
                command=f"{script} %f && {script}_extra",
            )
        ],
        archive,
    )
    loaded = packager.inspect_archive(archive)

    # Pre-populate existing differing files.
    script.write_text("#!/bin/sh\necho existing\n", encoding="utf-8")
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    icons_dir.mkdir(parents=True)
    existing_icon = icons_dir / "icon.svg"
    existing_icon.write_bytes(b"<svg>existing</svg>")

    deployer = AssetDeployer()

    keep_res = deployer.deploy_bundle(
        loaded,
        default_script_policy=AssetConflictPolicy.KEEP_EXISTING,
        default_icon_policy=AssetConflictPolicy.KEEP_EXISTING,
    )
    assert script.read_text(encoding="utf-8").endswith("existing\n")
    assert existing_icon.read_bytes() == b"<svg>existing</svg>"
    assert set(keep_res.skipped_assets) == {"scripts/tool.sh", "icons/icon.svg"}

    rename_res = deployer.deploy_bundle(
        loaded,
        default_script_policy=AssetConflictPolicy.RENAME,
        default_icon_policy=AssetConflictPolicy.RENAME,
    )
    renamed_script = scripts_dir / "tool_1.sh"
    renamed_icon = icons_dir / "icon_1.svg"
    assert renamed_script.exists() and os.access(renamed_script, os.X_OK)
    assert renamed_icon.read_bytes() == b"<svg>new</svg>"
    assert (
        rename_res.actions[0].command
        == f"{renamed_script} %f && {script}_extra"
    )
    assert rename_res.actions[0].icon == str(renamed_icon)

    deployer.deploy_bundle(
        loaded,
        default_script_policy=AssetConflictPolicy.OVERWRITE,
        default_icon_policy=AssetConflictPolicy.OVERWRITE,
    )
    assert script.read_text(encoding="utf-8").endswith("new\n")
    assert existing_icon.read_bytes() == b"<svg>new</svg>"


def test_repair_permissions_and_atomic_write_error_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployer = AssetDeployer()
    script = tmp_path / "fixme.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o644)

    deployer.repair_script_permissions(script)
    assert script.stat().st_mode & 0o777 == 0o755

    with pytest.raises(AssetDeployError):
        deployer.repair_script_permissions(tmp_path / "missing.sh")

    src_home = tmp_path / "h"
    src_scripts = src_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    src_scripts.mkdir(parents=True)
    src_script = src_scripts / "a.sh"
    src_script.write_text("#!/bin/sh\n", encoding="utf-8")
    src_script.chmod(0o755)
    archive = tmp_path / "a.uca.tar.gz"
    ActionPackager(home_dir=src_home, scripts_dir=src_scripts).export_bundle(
        [Action(unique_id="1", name="A", command=f"{src_script}")], archive
    )
    target_scripts = tmp_path / "target" / "scripts"
    loaded = ActionPackager(scripts_dir=target_scripts).inspect_archive(archive)

    monkeypatch.setattr(
        "thunar_action_hub.storage.deployer.os.replace",
        lambda *_args: (_ for _ in ()).throw(OSError("io fail")),
    )
    with pytest.raises(AssetDeployError):
        AssetDeployer(
            home_dir=tmp_path / "target", scripts_dir=target_scripts
        ).deploy_bundle(loaded)
    assert not list(target_scripts.glob(".tmp_*"))


def test_mid_bundle_deploy_failure_rolls_back_previous_assets(
    tmp_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    existing_script = scripts_dir / "existing.sh"
    existing_script.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
    existing_script.chmod(0o750)

    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    loaded = LoadedArchive(
        bundle=ActionBundle(actions=[Action(unique_id="1", name="Batch", command="ls")]),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/existing.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/existing.sh",
                target_subdir="managed",
                rel_path="existing.sh",
                sha256="a" * 64,
            ),
            BundledScriptEntry(
                archive_path="scripts/new_one.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/new_one.sh",
                target_subdir="managed",
                rel_path="new_one.sh",
                sha256="b" * 64,
            ),
        ],
        icon_entries=[
            BundledIconEntry(
                archive_path="icons/fail.png",
                portable_original="$HOME/fail.png",
                filename="fail.png",
                sha256="c" * 64,
            )
        ],
        script_payloads={
            "scripts/existing.sh": b"#!/bin/sh\necho new\n",
            "scripts/new_one.sh": b"#!/bin/sh\necho brandnew\n",
        },
        icon_payloads={"icons/fail.png": b"PNG"},
    )

    real_replace = os.replace

    def _fail_on_icon(src: Path, dst: Path) -> None:
        if dst.name == "fail.png":
            raise OSError("disk full on icon")
        real_replace(src, dst)

    monkeypatch.setattr("thunar_action_hub.storage.deployer.os.replace", _fail_on_icon)
    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)
    with pytest.raises(AssetDeployError):
        deployer.deploy_bundle(loaded)

    assert existing_script.read_text(encoding="utf-8") == "#!/bin/sh\necho old\n"
    assert (existing_script.stat().st_mode & 0o777) == 0o750
    assert not (scripts_dir / "new_one.sh").exists()


def test_deploy_result_rollback_restores_and_reports_failures(
    tmp_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    existing = scripts_dir / "keep_me.sh"
    existing.write_text("OLD", encoding="utf-8")
    existing.chmod(0o700)

    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    loaded = LoadedArchive(
        bundle=ActionBundle(actions=[Action(unique_id="1", name="T", command="ls")]),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/keep_me.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/keep_me.sh",
                target_subdir="managed",
                rel_path="keep_me.sh",
                sha256="a" * 64,
            )
        ],
        icon_entries=[
            BundledIconEntry(
                archive_path="icons/added.png",
                portable_original="$HOME/added.png",
                filename="added.png",
                sha256="b" * 64,
            )
        ],
        script_payloads={"scripts/keep_me.sh": b"NEW"},
        icon_payloads={"icons/added.png": b"PNG"},
    )

    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)
    result = deployer.deploy_bundle(loaded)
    assert existing.read_bytes() == b"NEW"
    assert (icons_dir / "added.png").exists()

    result.rollback()
    assert existing.read_bytes() == b"OLD"
    assert (existing.stat().st_mode & 0o777) == 0o700
    assert not (icons_dir / "added.png").exists()
    result.rollback()  # Idempotent no-op after completion.

    result2 = deployer.deploy_bundle(loaded)
    real_replace = os.replace

    def _fail_restore(src: Path, dst: Path) -> None:
        if dst == existing:
            raise OSError("restore denied")
        real_replace(src, dst)

    monkeypatch.setattr("thunar_action_hub.storage.deployer.os.replace", _fail_restore)
    with pytest.raises(AssetDeployError) as exc_info:
        result2.rollback()
    assert str(existing) in str(exc_info.value)
    assert "keep_me.sh.bak" in str(exc_info.value)


@pytest.mark.parametrize(
    ("bad_rel_path", "bad_icon"),
    [
        ("../../.bashrc", "ok.png"),
        ("/tmp/malicious.sh", "ok.png"),
        ("sub/../evil.sh", "ok.png"),
        ("good.sh", "sub/evil.png"),
        ("good.sh", "../../evil.png"),
    ],
)
def test_deploy_bundle_preflight_blocks_traversal_and_writes_zero_files(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
    bad_rel_path: str,
    bad_icon: str,
) -> None:
    outside_bashrc = tmp_home / ".bashrc"
    outside_bashrc.write_text("SAFE_BASHRC", encoding="utf-8")
    outside_tmp = tmp_path / "malicious.sh"
    assert not outside_tmp.exists()

    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    loaded = LoadedArchive(
        bundle=ActionBundle(actions=[Action(unique_id="1", name="Evil", command="ls")]),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/first_ok.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/first_ok.sh",
                target_subdir="managed",
                rel_path="first_ok.sh",
                sha256="a" * 64,
            ),
            BundledScriptEntry(
                archive_path="scripts/evil.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/evil.sh",
                target_subdir="managed",
                rel_path=bad_rel_path,
                sha256="b" * 64,
            ),
        ],
        icon_entries=[
            BundledIconEntry(
                archive_path="icons/evil.png",
                portable_original="$HOME/evil.png",
                filename=bad_icon,
                sha256="c" * 64,
            )
        ],
        script_payloads={
            "scripts/first_ok.sh": b"#!/bin/sh\necho first\n",
            "scripts/evil.sh": b"#!/bin/sh\necho pwn\n",
        },
        icon_payloads={"icons/evil.png": b"PNG"},
    )

    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)
    with pytest.raises(AssetDeployError):
        deployer.deploy_bundle(loaded)

    assert outside_bashrc.read_text(encoding="utf-8") == "SAFE_BASHRC"
    assert not outside_tmp.exists()
    assert not (scripts_dir / "first_ok.sh").exists()
    assert not (icons_dir / "ok.png").exists()
    assert not (icons_dir / "sub" / "evil.png").exists()


def test_deploy_bundle_rejects_preexisting_symlink_escape(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    outside = tmp_path / "outside.sh"
    outside.write_text("KEEP_ME", encoding="utf-8")
    (scripts_dir / "link.sh").symlink_to(outside)

    loaded = LoadedArchive(
        bundle=ActionBundle(),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/link.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/link.sh",
                target_subdir="managed",
                rel_path="link.sh",
                sha256="a" * 64,
            )
        ],
        script_payloads={"scripts/link.sh": b"OVERWRITTEN"},
    )
    deployer = AssetDeployer(
        home_dir=tmp_home,
        icons_dir=xdg_data_home / "thunar-action-hub" / "icons",
        scripts_dir=scripts_dir,
    )
    with pytest.raises(AssetDeployError):
        deployer.deploy_bundle(loaded)
    assert outside.read_text(encoding="utf-8") == "KEEP_ME"


def test_asset_deployer_deploys_atomically_without_terminating_processes(
    tmp_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Asset deployment must not execute external processes")

    monkeypatch.setattr("subprocess.run", _forbidden)
    monkeypatch.setattr("subprocess.Popen", _forbidden)
    monkeypatch.setattr("os.system", _forbidden)

    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    loaded = LoadedArchive(
        bundle=ActionBundle(actions=[Action(unique_id="u-1", name="Deploy", command="ls")]),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/mig.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/mig.sh",
                target_subdir="managed",
                rel_path="mig.sh",
                sha256="a" * 64,
            )
        ],
        script_payloads={"scripts/mig.sh": b"#!/bin/sh\necho migrated\n"},
    )

    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)
    result = deployer.deploy_bundle(loaded)
    deployed = scripts_dir / "mig.sh"
    assert deployed.is_file()
    assert os.access(deployed, os.X_OK)
    assert result.deployed_scripts == {"scripts/mig.sh": deployed}
    assert list(scripts_dir.glob(".tmp_*")) == []


def test_materialize_bundled_icons_deploys_to_icons_dir_for_uca_xml(
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)

    actions = [
        Action(unique_id="1", name="Term", icon="tah-terminal", command="echo 1"),
        Action(unique_id="2", name="Theme", icon="utilities-terminal", command="echo 2"),
    ]
    materialized = deployer.materialize_bundled_icons(actions)
    expected_icon = icons_dir / "tah-terminal.svg"
    assert expected_icon.is_file()
    assert (expected_icon.stat().st_mode & 0o777) == 0o644
    assert materialized[0].icon == str(expected_icon)
    assert materialized[1].icon == "utilities-terminal"
