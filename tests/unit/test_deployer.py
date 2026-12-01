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


def test_deploy_bundle_selective_skips_unselected_action_assets(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    scripts_dir.mkdir(parents=True)
    (tmp_home / "Pics").mkdir(parents=True)

    s1 = scripts_dir / "bare_one"
    s2 = scripts_dir / "two.sh"
    s1.write_text("#!/bin/sh\necho one\n", encoding="utf-8")
    s2.write_text("#!/bin/sh\necho two\n", encoding="utf-8")
    s1.chmod(0o755)
    s2.chmod(0o755)

    i1 = tmp_home / "Pics" / "one.png"
    i2 = tmp_home / "Pics" / "two.png"
    i1.write_bytes(b"ONE")
    i2.write_bytes(b"TWO")

    archive = tmp_path / "selective.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(unique_id="a1", name="One", icon=str(i1), command="bare_one %F"),
            Action(unique_id="a2", name="Two", icon=str(i2), command=f'"{s2} %f"'),
            Action(unique_id="a3", name="Empty", command="   "),
        ],
        archive,
    )

    s1.unlink()
    s2.unlink()
    loaded = packager.inspect_archive(archive)
    result = AssetDeployer().deploy_bundle(loaded, selected_action_ids={"a1", "a3"})

    assert [a.unique_id for a in result.actions] == ["a1", "a3"]
    assert list(result.deployed_scripts.keys()) == ["scripts/bare_one"]
    assert list(result.deployed_icons.keys()) == ["icons/one.png"]
    assert (scripts_dir / "bare_one").is_file()
    assert (icons_dir / "one.png").is_file()
    assert not (scripts_dir / "two.sh").exists()
    assert not (icons_dir / "two.png").exists()


def test_deploy_bundle_selective_ignores_bare_script_name_in_argument_position(
    tmp_path: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    backup_script = scripts_dir / "backup"
    backup_script.write_text("#!/bin/sh\necho backup\n", encoding="utf-8")
    backup_script.chmod(0o755)

    archive = tmp_path / "bare_arg.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(unique_id="a1", name="Run Backup", command="backup %F"),
            Action(unique_id="a2", name="Echo Word", command="echo backup %f"),
        ],
        archive,
    )

    backup_script.unlink()
    loaded = packager.inspect_archive(archive)
    result = AssetDeployer().deploy_bundle(loaded, selected_action_ids={"a2"})
    assert [a.unique_id for a in result.actions] == ["a2"]
    assert result.deployed_scripts == {}
    assert not backup_script.exists()


def test_deploy_bundle_quotes_paths_with_spaces_without_double_quoting(
    tmp_path: Path,
) -> None:
    src_home = tmp_path / "src_home"
    src_scripts = src_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    src_scripts.mkdir(parents=True)
    s1 = src_scripts / "one.sh"
    s2 = src_scripts / "two.sh"
    s1.write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
    s2.write_text("#!/bin/sh\necho 2\n", encoding="utf-8")
    s1.chmod(0o755)
    s2.chmod(0o755)

    archive = tmp_path / "spaces.uca.tar.gz"
    ActionPackager(home_dir=src_home, scripts_dir=src_scripts).export_bundle(
        [
            Action(unique_id="1", name="Unquoted", command=f"{s1} %f"),
            Action(unique_id="2", name="Quoted", command=f'"{s2}" %f'),
        ],
        archive,
    )

    dst_home = tmp_path / "bob home"
    dst_scripts = dst_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    dst_icons = dst_home / ".local" / "share" / "thunar-action-hub" / "icons"
    loaded = ActionPackager(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).inspect_archive(archive)
    result = AssetDeployer(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).deploy_bundle(loaded)

    expected_1 = dst_scripts / "one.sh"
    expected_2 = dst_scripts / "two.sh"
    assert result.actions[0].command == f"'{expected_1}' %f"
    assert result.actions[1].command == f'"{expected_2}" %f'


def test_deploy_bundle_preserves_quoting_inside_single_and_double_quoted_wrappers(
    tmp_path: Path,
) -> None:
    src_home = tmp_path / "src_home"
    src_scripts = src_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    src_scripts.mkdir(parents=True)
    tool = src_scripts / "tool.sh"
    tool.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    tool.chmod(0o755)

    archive = tmp_path / "wrapped.uca.tar.gz"
    ActionPackager(home_dir=src_home, scripts_dir=src_scripts).export_bundle(
        [
            Action(
                unique_id="1",
                name="SingleWrap",
                command=f"bash -c '{tool} %f'",
            ),
            Action(
                unique_id="2",
                name="DoubleWrap",
                command=f'bash -c "{tool} %f"',
            ),
        ],
        archive,
    )

    dst_home = tmp_path / "bob home"
    dst_scripts = dst_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    dst_icons = dst_home / ".local" / "share" / "thunar-action-hub" / "icons"
    loaded = ActionPackager(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).inspect_archive(archive)
    result = AssetDeployer(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).deploy_bundle(loaded)

    expected = dst_scripts / "tool.sh"
    assert result.actions[0].command == f'bash -c \'"{expected}" %f\''
    assert result.actions[1].command == f'bash -c "\'{expected}\' %f"'


def test_deploy_bundle_deduplicates_shared_icon_archive_path_under_rename(
    tmp_path: Path,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    dir_a = tmp_home / "IconsA"
    dir_b = tmp_home / "IconsB"
    dir_c = tmp_home / "IconsC"
    for d in (dir_a, dir_b, dir_c):
        d.mkdir(parents=True)
    icon_a = dir_a / "logo.png"
    icon_b = dir_b / "logo.png"
    icon_c = dir_c / "logo.png"
    icon_a.write_bytes(b"ICON-H1")
    icon_b.write_bytes(b"ICON-H2")
    icon_c.write_bytes(b"ICON-H2")

    archive = tmp_path / "shared_icon.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(unique_id="1", name="One", icon=str(icon_a), command="echo 1"),
            Action(unique_id="2", name="Two", icon=str(icon_b), command="echo 2"),
            Action(unique_id="3", name="Three", icon=str(icon_c), command="echo 3"),
        ],
        archive,
    )
    loaded = packager.inspect_archive(archive)

    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    icons_dir.mkdir(parents=True)
    (icons_dir / "2_logo.png").write_bytes(b"PREEXISTING")

    result = AssetDeployer().deploy_bundle(
        loaded,
        default_icon_policy=AssetConflictPolicy.RENAME,
    )
    assert (icons_dir / "logo.png").read_bytes() == b"ICON-H1"
    assert (icons_dir / "2_logo_1.png").read_bytes() == b"ICON-H2"
    assert not (icons_dir / "2_logo_2.png").exists()
    assert result.actions[1].icon == str(icons_dir / "2_logo_1.png")
    assert result.actions[2].icon == str(icons_dir / "2_logo_1.png")


def test_deploy_bundle_selective_detects_wrapped_and_nested_shell_scripts(
    tmp_path: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    nested = scripts_dir / "nested.sh"
    wrapped = scripts_dir / "wrapped.sh"
    py_tool = scripts_dir / "py_tool.py"
    unused = scripts_dir / "unused.sh"
    for p in (nested, wrapped, py_tool, unused):
        p.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        p.chmod(0o755)

    archive = tmp_path / "wrapped_selective.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(unique_id="a1", name="Nested", command='bash -c "nested.sh %f"'),
            Action(unique_id="a2", name="Wrapped", command="env FOO=1 wrapped.sh %f"),
            Action(unique_id="a3", name="PyFlag", command="python3 -u py_tool.py %F"),
            Action(unique_id="a4", name="EchoArg", command="echo unused.sh %f"),
        ],
        archive,
    )
    for p in (nested, wrapped, py_tool, unused):
        p.unlink()

    loaded = packager.inspect_archive(archive)
    result = AssetDeployer().deploy_bundle(loaded, selected_action_ids={"a1", "a2", "a3"})
    assert set(result.deployed_scripts.keys()) == {
        "scripts/nested.sh",
        "scripts/wrapped.sh",
        "scripts/py_tool.py",
    }
    assert nested.is_file() and os.access(nested, os.X_OK)
    assert wrapped.is_file() and os.access(wrapped, os.X_OK)
    assert py_tool.is_file() and os.access(py_tool, os.X_OK)
    assert not unused.exists()


def test_deploy_bundle_rewrites_partially_quoted_and_escaped_script_paths(
    tmp_path: Path,
) -> None:
    src_home = tmp_path / "alice"
    src_scripts = src_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    src_scripts.mkdir(parents=True)

    dollar_script = src_scripts / "cost$1.sh"
    spaced_script = src_scripts / "my tool.sh"
    dollar_script.write_text("#!/bin/sh\necho dollar\n", encoding="utf-8")
    spaced_script.write_text("#!/bin/sh\necho spaced\n", encoding="utf-8")
    dollar_script.chmod(0o755)
    spaced_script.chmod(0o755)

    archive = tmp_path / "special_quoting.uca.tar.gz"
    ActionPackager(home_dir=src_home, scripts_dir=src_scripts).export_bundle(
        [
            Action(
                unique_id="1",
                name="Dollar",
                command="~/'.local/share/thunar-action-hub/scripts/cost$1.sh' %F",
            ),
            Action(
                unique_id="2",
                name="EscapedSpace",
                command=r"~/.local/share/thunar-action-hub/scripts/my\ tool.sh %F",
            ),
            Action(
                unique_id="3",
                name="WrappedDollar",
                command='bash -c "~/\'.local/share/thunar-action-hub/scripts/cost$1.sh\' %f"',
            ),
        ],
        archive,
    )

    dst_home = tmp_path / "bob"
    dst_scripts = dst_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    dst_icons = dst_home / ".local" / "share" / "thunar-action-hub" / "icons"
    dst_scripts.mkdir(parents=True)
    (dst_scripts / "cost$1.sh").write_text("#!/bin/sh\necho existing\n", encoding="utf-8")
    (dst_scripts / "my tool.sh").write_text("#!/bin/sh\necho existing\n", encoding="utf-8")

    loaded = ActionPackager(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).inspect_archive(archive)
    result = AssetDeployer(
        home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
    ).deploy_bundle(loaded, default_script_policy=AssetConflictPolicy.RENAME)

    renamed_dollar = dst_scripts / "cost$1_1.sh"
    renamed_spaced = dst_scripts / "my tool_1.sh"
    assert renamed_dollar.is_file() and os.access(renamed_dollar, os.X_OK)
    assert renamed_spaced.is_file() and os.access(renamed_spaced, os.X_OK)
    assert result.actions[0].command == f"'{renamed_dollar}' %F"
    assert result.actions[1].command == f"'{renamed_spaced}' %F"
    escaped_dollar = str(renamed_dollar).replace("$", "\\$")
    assert result.actions[2].command == f"bash -c \"'{escaped_dollar}' %f\""


def test_deploy_bundle_rewrites_bare_managed_scripts_only_in_command_position(
    tmp_path: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)
    backup_script = scripts_dir / "backup"
    nested_script = scripts_dir / "nested.sh"
    py_script = scripts_dir / "py_tool.py"
    for p in (backup_script, nested_script, py_script):
        p.write_text("#!/bin/sh\necho incoming\n", encoding="utf-8")
        p.chmod(0o755)

    archive = tmp_path / "bare_commands.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(
                unique_id="b1",
                name="BareAndEcho",
                command="backup %F && echo backup",
            ),
            Action(
                unique_id="b2",
                name="NestedAndEcho",
                command='bash -c "nested.sh %f && echo nested.sh"',
            ),
            Action(
                unique_id="b3",
                name="PyBare",
                command="python3 -u py_tool.py %F",
            ),
        ],
        archive,
    )

    for p in (backup_script, nested_script, py_script):
        p.write_text("#!/bin/sh\necho local\n", encoding="utf-8")

    loaded = packager.inspect_archive(archive)
    result = AssetDeployer().deploy_bundle(
        loaded, default_script_policy=AssetConflictPolicy.RENAME
    )

    renamed_backup = scripts_dir / "backup_1"
    renamed_nested = scripts_dir / "nested_1.sh"
    renamed_py = scripts_dir / "py_tool_1.py"
    assert result.actions[0].command == f"{renamed_backup} %F && echo backup"
    assert result.actions[1].command == f'bash -c "{renamed_nested} %f && echo nested.sh"'
    assert result.actions[2].command == f"python3 -u {renamed_py} %F"


def test_deploy_bundle_escapes_dollar_and_quotes_inside_double_quoted_wrapper(
    tmp_path: Path,
) -> None:
    import subprocess

    src_home = tmp_path / "alice"
    src_scripts = src_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    src_scripts.mkdir(parents=True)
    tool = src_scripts / "tool.sh"
    tool.write_text("#!/bin/sh\nprintf '%s|%s' \"$0\" \"$1\"\n", encoding="utf-8")
    tool.chmod(0o755)

    archive = tmp_path / "nested_dq.uca.tar.gz"
    ActionPackager(home_dir=src_home, scripts_dir=src_scripts).export_bundle(
        [
            Action(
                unique_id="1",
                name="Wrapped",
                command=f'sh -c "{tool} %f"',
            ),
        ],
        archive,
    )

    for home_name in ("bob$home", "bob's$home"):
        dst_home = tmp_path / home_name
        dst_scripts = dst_home / ".local" / "share" / "thunar-action-hub" / "scripts"
        dst_icons = dst_home / ".local" / "share" / "thunar-action-hub" / "icons"
        loaded = ActionPackager(
            home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
        ).inspect_archive(archive)
        result = AssetDeployer(
            home_dir=dst_home, icons_dir=dst_icons, scripts_dir=dst_scripts
        ).deploy_bundle(loaded)

        cmd = result.actions[0].command.replace("%f", "ARG1")
        proc = subprocess.run(
            ["/bin/sh", "-c", cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == f"{dst_scripts / 'tool.sh'}|ARG1"


def test_deploy_bundle_rolls_back_all_assets_when_bundled_icon_fails(
    tmp_home: Path,
    xdg_data_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    icons_dir = xdg_data_home / "thunar-action-hub" / "icons"
    scripts_dir.mkdir(parents=True)
    existing_script = scripts_dir / "existing.sh"
    existing_script.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
    existing_script.chmod(0o750)

    loaded = LoadedArchive(
        bundle=ActionBundle(
            actions=[
                Action(unique_id="1", name="First", icon="tah-terminal", command="echo 1"),
                Action(unique_id="2", name="Second", icon="tah-pdf", command="echo 2"),
            ]
        ),
        script_entries=[
            BundledScriptEntry(
                archive_path="scripts/existing.sh",
                portable_path="$HOME/.local/share/thunar-action-hub/scripts/existing.sh",
                target_subdir="managed",
                rel_path="existing.sh",
                sha256="a" * 64,
            )
        ],
        icon_entries=[
            BundledIconEntry(
                archive_path="icons/custom.png",
                portable_original="$HOME/custom.png",
                filename="custom.png",
                sha256="b" * 64,
            )
        ],
        script_payloads={"scripts/existing.sh": b"#!/bin/sh\necho new\n"},
        icon_payloads={"icons/custom.png": b"PNG"},
    )

    real_replace = os.replace

    def _fail_on_second_bundled(src: Path, dst: Path) -> None:
        if dst.name == "tah-pdf.svg":
            raise OSError("disk full on bundled icon")
        real_replace(src, dst)

    monkeypatch.setattr("thunar_action_hub.storage.deployer.os.replace", _fail_on_second_bundled)
    deployer = AssetDeployer(home_dir=tmp_home, icons_dir=icons_dir, scripts_dir=scripts_dir)
    with pytest.raises(AssetDeployError):
        deployer.deploy_bundle(loaded)

    assert existing_script.read_text(encoding="utf-8") == "#!/bin/sh\necho old\n"
    assert (existing_script.stat().st_mode & 0o777) == 0o750
    assert not (icons_dir / "custom.png").exists()
    assert not (icons_dir / "tah-terminal.svg").exists()
    assert not (icons_dir / "tah-pdf.svg").exists()


def test_deploy_bundle_expands_home_safely_with_spaces_and_single_quotes(
    tmp_path: Path,
) -> None:
    import subprocess

    bob_home = tmp_path / "John Smith"
    bob_scripts = bob_home / ".local" / "share" / "thunar-action-hub" / "scripts"
    bob_icons = bob_home / ".local" / "share" / "thunar-action-hub" / "icons"
    ext_bin = bob_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "hello.sh"
    ext_script.write_text("#!/bin/sh\nprintf '%s' \"$1\"\n", encoding="utf-8")
    ext_script.chmod(0o755)
    (bob_home / "Pictures").mkdir(parents=True)
    (bob_home / "Pictures" / "pic.png").write_bytes(b"PNG")

    loaded = LoadedArchive(
        bundle=ActionBundle(
            actions=[
                Action(
                    unique_id="1",
                    name="UnquotedHome",
                    icon="$HOME/Pictures/pic.png",
                    command="$HOME/bin/hello.sh %f",
                ),
                Action(
                    unique_id="2",
                    name="DoubleQuotedHome",
                    command='"$HOME/bin/hello.sh" %f',
                ),
                Action(
                    unique_id="3",
                    name="SingleQuotedRuntime",
                    command="sh -c 'printf \"%s\" \"$HOME\"'",
                ),
            ]
        )
    )

    result = AssetDeployer(
        home_dir=bob_home, icons_dir=bob_icons, scripts_dir=bob_scripts
    ).deploy_bundle(loaded)

    assert result.actions[0].icon == str(bob_home / "Pictures" / "pic.png")
    assert result.actions[2].command == "sh -c 'printf \"%s\" \"$HOME\"'"

    for idx in (0, 1):
        cmd = result.actions[idx].command.replace("%f", "VAL")
        proc = subprocess.run(
            ["/bin/sh", "-c", cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == "VAL"


def test_selective_import_deploys_transitive_helper_scripts(
    tmp_path: Path,
    xdg_data_home: Path,
) -> None:
    scripts_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    scripts_dir.mkdir(parents=True)

    leaf = scripts_dir / "lib" / "leaf.sh"
    leaf.parent.mkdir(parents=True)
    leaf.write_text("#!/bin/sh\necho leaf\n", encoding="utf-8")
    leaf.chmod(0o755)

    mid = scripts_dir / "mid.sh"
    mid.write_text('#!/bin/sh\n"$(dirname "$0")/lib/leaf.sh"\n', encoding="utf-8")
    mid.chmod(0o755)

    entry = scripts_dir / "entry.sh"
    entry.write_text("#!/bin/sh\n# ignore comment unrelated.sh\nmid.sh\n", encoding="utf-8")
    entry.chmod(0o755)

    unrelated = scripts_dir / "unrelated.sh"
    unrelated.write_text("#!/bin/sh\necho nope\n", encoding="utf-8")
    unrelated.chmod(0o755)

    archive = tmp_path / "transitive.uca.tar.gz"
    packager = ActionPackager()
    packager.export_bundle(
        [
            Action(unique_id="a1", name="Entry", command=f"{entry} %f"),
            Action(unique_id="a2", name="HelperMid", command=f"{mid} %f"),
            Action(unique_id="a3", name="HelperLeaf", command=f"{leaf} %f"),
            Action(unique_id="a4", name="Unrelated", command=f"{unrelated} %f"),
        ],
        archive,
    )

    for p in (entry, mid, leaf, unrelated):
        p.unlink()

    loaded = packager.inspect_archive(archive)
    result = AssetDeployer().deploy_bundle(loaded, selected_action_ids={"a1"})
    assert set(result.deployed_scripts.keys()) == {
        "scripts/entry.sh",
        "scripts/mid.sh",
        "scripts/lib/leaf.sh",
    }
    assert entry.is_file()
    assert mid.is_file()
    assert leaf.is_file()
    assert not unrelated.exists()
