import os
import subprocess
from pathlib import Path

import thunar_action_hub

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_packaging_scripts_and_workflows_exist_and_parse() -> None:
    audit_script = REPO_ROOT / "scripts" / "audit.sh"
    build_script = REPO_ROOT / "scripts" / "build_appimage.sh"
    icon_svg = REPO_ROOT / "assets" / "thunar-action-hub.svg"
    ci_yml = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    release_yml = REPO_ROOT / ".github" / "workflows" / "release.yml"

    for path in (audit_script, build_script, icon_svg, ci_yml, release_yml):
        assert path.exists(), f"Missing expected packaging file: {path}"

    assert os.access(audit_script, os.X_OK)
    assert os.access(build_script, os.X_OK)

    for script in (audit_script, build_script):
        res = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr

    audit_text = audit_script.read_text(encoding="utf-8")
    assert "--cov-fail-under=85" in audit_text

    build_text = build_script.read_text(encoding="utf-8")
    assert "APPIMAGE_EXTRACT_AND_RUN=1" in build_text
    assert "--windowed" in build_text
    assert "--collect-data thunar_action_hub" in build_text
    assert "--copy-metadata thunar-action-hub" in build_text
    assert "--hidden-import defusedxml.ElementTree" in build_text
    assert "--hidden-import defusedxml.common" in build_text
    assert "sha256sum -c -" in build_text
    assert "continuous" not in build_text
    assert "--runtime-file" in build_text
    assert "type2-runtime/releases/download/${RUNTIME_VERSION}" in build_text
    assert 'export GIO_MODULE_DIR=""' in build_text
    assert 'export GIO_EXTRA_MODULES=""' in build_text
    assert 'export QT_IM_MODULE="${QT_IM_MODULE:-compose}"' in build_text
    assert 'export XMODIFIERS="${XMODIFIERS:-@im=none}"' in build_text
    assert "libxkbcommon*.so*' -delete" not in build_text
    assert (
        'export TAH_ORIG_LD_LIBRARY_PATH="${TAH_ORIG_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-}}"'
        in build_text
    )
    assert (
        'export LD_LIBRARY_PATH="${HERE}/usr/lib:${HERE}/usr/bin/_internal:'
        '${HERE}/usr/bin${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"'
        in build_text
    )
    assert 'export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"' in build_text
    assert "export QT_NO_XDG_DESKTOP_PORTAL=1" in build_text
    assert "libxkbcommon*.so*" in build_text
    assert "libxkbcommon-x11.so.0" in build_text
    assert "libxcb-cursor.so.0" in build_text
    assert "libxcb-cursor*.so*" in build_text
    assert "libxcb-xkb*.so*" in build_text
    assert 'exec "$HERE/usr/bin/thunar-action-hub" "$@"' in build_text
    assert "icon-small.svg" in build_text
    assert "icon-large.svg" in build_text
    assert "--version" in build_text
    assert "--check" in build_text

    ci_text = ci_yml.read_text(encoding="utf-8")
    assert "./scripts/audit.sh" in ci_text
    assert "libxcb-cursor0" in ci_text
    assert "libxkbcommon-x11-0" in ci_text
    assert "libxcb-xkb1" in ci_text
    assert "libfuse2" in ci_text

    release_text = release_yml.read_text(encoding="utf-8")
    assert "ubuntu-22.04" in release_text
    assert "libxcb-cursor0" in release_text
    assert "libxkbcommon-x11-0" in release_text
    assert "libxcb-xkb1" in release_text
    assert "libfuse2" in release_text
    assert "continuous" not in release_text
    assert "sha256sum -c -" in release_text
    assert "SHA256SUMS.txt" in release_text
    assert "./scripts/build_appimage.sh" in release_text
    assert "APPIMAGETOOL=" in release_text

    release_script = REPO_ROOT / "scripts" / "release.sh"
    assert release_script.exists()
    assert os.access(release_script, os.X_OK)
    res_rel = subprocess.run(
        ["bash", "-n", str(release_script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_rel.returncode == 0, res_rel.stderr
    rel_script_text = release_script.read_text(encoding="utf-8")
    assert 'if [ "${VERSION#v}" != "$PKG_VER" ]; then' in rel_script_text
    assert "ERROR: Tag '${VERSION}' does not match package version" in rel_script_text
    assert thunar_action_hub.__version__ in (
        REPO_ROOT / "src" / "thunar_action_hub" / "__init__.py"
    ).read_text(encoding="utf-8")
