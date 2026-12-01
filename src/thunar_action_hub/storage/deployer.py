import logging
import os
import re
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from thunar_action_hub.config import get_custom_icons_dir, get_managed_scripts_dir
from thunar_action_hub.core.models import Action, AssetConflictPolicy, DisabledActionRecord
from thunar_action_hub.resources import bundled_icon_path
from thunar_action_hub.storage.packager import (
    BundledIconEntry,
    BundledScriptEntry,
    LoadedArchive,
    _validate_destination_path,
)

logger = logging.getLogger(__name__)


class AssetDeployError(Exception):
    """Raised when deploying bundled scripts/icons or repairing permissions fails."""


@dataclass(slots=True)
class _DeployedAssetRecord:
    path: Path
    existed: bool
    previous_bytes: bytes | None = None
    previous_mode: int | None = None


def _write_recovery_bak(target: Path, data: bytes) -> Path | None:
    bak_path = target.with_name(f"{target.name}.bak")
    try:
        _atomic_write_bytes(bak_path, data, mode=0o600)
        return bak_path
    except AssetDeployError:
        return None


def _rollback_deployed_assets(records: list[_DeployedAssetRecord]) -> None:
    failures: list[str] = []
    for rec in reversed(records):
        try:
            if rec.existed and rec.previous_bytes is not None:
                mode = rec.previous_mode if rec.previous_mode is not None else 0o644
                _atomic_write_bytes(rec.path, rec.previous_bytes, mode=mode)
            else:
                rec.path.unlink(missing_ok=True)
        except (OSError, AssetDeployError) as exc:
            bak_note = ""
            if rec.existed and rec.previous_bytes is not None:
                bak_path = _write_recovery_bak(rec.path, rec.previous_bytes)
                if bak_path is not None:
                    bak_note = f" (recovery backup at '{bak_path}')"
            logger.exception("Asset rollback failed for '%s'%s", rec.path, bak_note)
            failures.append(f"'{rec.path}'{bak_note}: {exc}")
    if failures:
        raise AssetDeployError(f"Asset rollback failed for: {'; '.join(failures)}")


@dataclass(slots=True)
class DeployResult:
    actions: list[Action] = field(default_factory=list)
    disabled_records: list[DisabledActionRecord] = field(default_factory=list)
    deployed_scripts: dict[str, Path] = field(default_factory=dict)
    deployed_icons: dict[str, Path] = field(default_factory=dict)
    skipped_assets: list[str] = field(default_factory=list)
    _rollback_records: list[_DeployedAssetRecord] = field(
        default_factory=list, repr=False, compare=False
    )

    def rollback(self) -> None:
        if not self._rollback_records:
            return
        records = list(self._rollback_records)
        self._rollback_records.clear()
        _rollback_deployed_assets(records)


def _atomic_write_bytes(target: Path, data: bytes, *, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=target.parent,
            prefix=f".tmp_{target.name}_",
        )
        tmp_path = Path(tmp_name)
        os.close(fd)
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise AssetDeployError(f"Failed to deploy asset '{target}': {exc}") from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _next_available_path(target: Path) -> Path:
    stem = target.stem
    suffix = target.suffix
    idx = 1
    while True:
        candidate = target.with_name(f"{stem}_{idx}{suffix}")
        if not candidate.exists():
            return candidate
        idx += 1


def _replace_command_token(command: str, old_token: str, new_token: str) -> str:
    if not old_token or old_token == new_token:
        return command
    pattern = re.compile(
        r"(?:(?<=^)|(?<=[\s\"'=;|&]))"
        + re.escape(old_token)
        + r"(?:(?=$)|(?=[\s\"'=;|&]))"
    )
    return pattern.sub(lambda _m: new_token, command)


def _expand_home_placeholders(text: str, home_dir: Path) -> str:
    home_str = str(home_dir.resolve(strict=False)).rstrip("/")
    pattern = re.compile(r"(?:\$\{HOME\}|\$HOME)(?=/|$|[\s\"'=;|&])")
    return pattern.sub(lambda _m: home_str, text)


def _script_aliases(entry: BundledScriptEntry) -> list[str]:
    candidates = [
        entry.portable_path,
        f"$HOME/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
        f"${{HOME}}/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
        f"~/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
    ]
    aliases: list[str] = []
    for cand in candidates:
        if cand not in aliases:
            aliases.append(cand)
    return aliases


class AssetDeployer:
    def __init__(
        self,
        home_dir: Path | None = None,
        icons_dir: Path | None = None,
        scripts_dir: Path | None = None,
    ) -> None:
        self._explicit_home = home_dir
        self._explicit_icons_dir = icons_dir
        self._explicit_scripts_dir = scripts_dir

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

    def repair_script_permissions(self, script_path: Path) -> Path:
        if not script_path.exists() or not script_path.is_file():
            raise AssetDeployError(f"Script does not exist: {script_path}")
        try:
            os.chmod(script_path, 0o755)
        except OSError as exc:
            raise AssetDeployError(
                f"Failed to set executable permissions on '{script_path}': {exc}"
            ) from exc
        return script_path

    def ensure_bundled_icon(self, icon_value: str) -> Path | None:
        source = bundled_icon_path(icon_value)
        if source is None:
            return None
        dest = _validate_destination_path(
            source.name,
            self.icons_dir,
            allow_subdirs=False,
            error_cls=AssetDeployError,
        )
        try:
            payload = source.read_bytes()
            if dest.exists() and dest.is_file() and dest.read_bytes() == payload:
                return dest
        except OSError as exc:
            raise AssetDeployError(
                f"Failed to read bundled icon '{source}': {exc}"
            ) from exc
        _atomic_write_bytes(dest, payload, mode=0o644)
        return dest

    def materialize_bundled_icons(self, actions: Sequence[Action]) -> list[Action]:
        updated: list[Action] = []
        for action in actions:
            deployed = self.ensure_bundled_icon(action.icon)
            if deployed is not None:
                updated.append(replace(action, icon=str(deployed)))
            else:
                updated.append(action)
        return updated

    def deploy_bundle(
        self,
        loaded: LoadedArchive,
        *,
        script_policies: Mapping[str, AssetConflictPolicy] | None = None,
        icon_policies: Mapping[str, AssetConflictPolicy] | None = None,
        default_script_policy: AssetConflictPolicy = AssetConflictPolicy.OVERWRITE,
        default_icon_policy: AssetConflictPolicy = AssetConflictPolicy.OVERWRITE,
        selected_action_ids: set[str] | None = None,
    ) -> DeployResult:
        home = self.home_dir
        icons_root = self.icons_dir
        scripts_root = self.scripts_dir
        script_policy_map = script_policies or {}
        icon_policy_map = icon_policies or {}

        validated_scripts: list[tuple[BundledScriptEntry, Path]] = []
        for s_entry in loaded.script_entries:
            target_path = _validate_destination_path(
                s_entry.rel_path,
                scripts_root,
                allow_subdirs=True,
                error_cls=AssetDeployError,
            )
            validated_scripts.append((s_entry, target_path))

        validated_icons: list[tuple[BundledIconEntry, Path]] = []
        for i_entry in loaded.icon_entries:
            target_path = _validate_destination_path(
                i_entry.filename,
                icons_root,
                allow_subdirs=False,
                error_cls=AssetDeployError,
            )
            validated_icons.append((i_entry, target_path))

        deployed_scripts: dict[str, Path] = {}
        script_rewrites: list[tuple[list[str], Path]] = []
        skipped_assets: list[str] = []
        deployed_icons: dict[str, Path] = {}
        icon_rewrites: dict[str, Path] = {}
        rollback_records: list[_DeployedAssetRecord] = []

        try:
            for s_entry, target_path in validated_scripts:
                policy = script_policy_map.get(s_entry.archive_path, default_script_policy)
                payload = loaded.script_payloads[s_entry.archive_path]

                final_path, wrote, rollback_rec = self._deploy_single_asset(
                    target_path, payload, policy=policy, mode=0o755
                )
                if rollback_rec is not None:
                    rollback_records.append(rollback_rec)
                deployed_scripts[s_entry.archive_path] = final_path
                if not wrote:
                    skipped_assets.append(s_entry.archive_path)
                script_rewrites.append((_script_aliases(s_entry), final_path))

            for i_entry, target_path in validated_icons:
                policy = icon_policy_map.get(i_entry.archive_path, default_icon_policy)
                payload = loaded.icon_payloads[i_entry.archive_path]

                final_path, wrote, rollback_rec = self._deploy_single_asset(
                    target_path, payload, policy=policy, mode=0o644
                )
                if rollback_rec is not None:
                    rollback_records.append(rollback_rec)
                deployed_icons[i_entry.archive_path] = final_path
                if not wrote:
                    skipped_assets.append(i_entry.archive_path)
                icon_rewrites[i_entry.portable_original] = final_path
        except AssetDeployError as exc:
            try:
                _rollback_deployed_assets(rollback_records)
            except AssetDeployError as rb_exc:
                raise AssetDeployError(
                    f"Asset deployment failed ({exc}) and rollback failed: {rb_exc}"
                ) from exc
            raise

        rewritten_actions: list[Action] = []
        for action in loaded.bundle.actions:
            if selected_action_ids is not None and action.unique_id not in selected_action_ids:
                continue
            rewritten_actions.append(
                self._rewrite_action_paths(action, home, script_rewrites, icon_rewrites)
            )

        rewritten_disabled: list[DisabledActionRecord] = []
        for record in loaded.bundle.disabled_records:
            if (
                selected_action_ids is not None
                and record.action.unique_id not in selected_action_ids
            ):
                continue
            rewritten_disabled.append(
                DisabledActionRecord(
                    action=self._rewrite_action_paths(
                        record.action, home, script_rewrites, icon_rewrites
                    ),
                    insert_after_id=record.insert_after_id,
                    relative_index=record.relative_index,
                )
            )

        return DeployResult(
            actions=rewritten_actions,
            disabled_records=rewritten_disabled,
            deployed_scripts=deployed_scripts,
            deployed_icons=deployed_icons,
            skipped_assets=skipped_assets,
            _rollback_records=rollback_records,
        )

    def _deploy_single_asset(
        self,
        target_path: Path,
        payload: bytes,
        *,
        policy: AssetConflictPolicy,
        mode: int,
    ) -> tuple[Path, bool, _DeployedAssetRecord | None]:
        if target_path.exists():
            if policy == AssetConflictPolicy.KEEP_EXISTING:
                return target_path, False, None
            if policy == AssetConflictPolicy.RENAME:
                renamed = _next_available_path(target_path)
                _atomic_write_bytes(renamed, payload, mode=mode)
                return renamed, True, _DeployedAssetRecord(path=renamed, existed=False)
            try:
                prev_bytes = target_path.read_bytes()
                prev_mode = stat.S_IMODE(target_path.stat().st_mode)
            except OSError as exc:
                raise AssetDeployError(
                    f"Failed to snapshot existing asset '{target_path}': {exc}"
                ) from exc
            _atomic_write_bytes(target_path, payload, mode=mode)
            return (
                target_path,
                True,
                _DeployedAssetRecord(
                    path=target_path,
                    existed=True,
                    previous_bytes=prev_bytes,
                    previous_mode=prev_mode,
                ),
            )
        _atomic_write_bytes(target_path, payload, mode=mode)
        return target_path, True, _DeployedAssetRecord(path=target_path, existed=False)

    def _rewrite_action_paths(
        self,
        action: Action,
        home_dir: Path,
        script_rewrites: list[tuple[list[str], Path]],
        icon_rewrites: dict[str, Path],
    ) -> Action:
        command = action.command
        for aliases, deployed_path in script_rewrites:
            for alias in aliases:
                command = _replace_command_token(command, alias, str(deployed_path))
        command = _expand_home_placeholders(command, home_dir)

        icon = action.icon
        if icon in icon_rewrites:
            icon = str(icon_rewrites[icon])
        else:
            deployed_bundled = self.ensure_bundled_icon(icon)
            if deployed_bundled is not None:
                icon = str(deployed_bundled)
            else:
                icon = _expand_home_placeholders(icon, home_dir)

        return replace(action, command=command, icon=icon)
