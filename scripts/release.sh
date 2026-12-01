#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

usage() {
    echo "Usage: $0 [version-tag]"
    echo "Example: $0 v0.1.0"
}

if [ "$#" -gt 1 ]; then
    usage >&2
    exit 1
fi

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    usage
    exit 0
fi

# 1. Version Resolution
if [ "$#" -eq 1 ]; then
    VERSION="$1"
else
    if ! read -r -p "Enter release version tag (e.g. v0.1.0): " VERSION; then
        echo ""
        echo "ERROR: No version tag provided." >&2
        exit 1
    fi
fi

VERSION="${VERSION#"${VERSION%%[![:space:]]*}"}"
VERSION="${VERSION%"${VERSION##*[![:space:]]}"}"

if [ -z "$VERSION" ]; then
    echo "ERROR: Version tag cannot be empty." >&2
    exit 1
fi

if [[ ! "$VERSION" =~ ^v ]]; then
    VERSION="v${VERSION}"
fi

if [[ ! "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
    echo "ERROR: Invalid semver format '${VERSION}'. Expected format: vX.Y.Z (e.g. v0.1.0)" >&2
    exit 1
fi

# 2. Pre-flight Git State Checks
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "ERROR: Not inside a git repository." >&2
    exit 1
fi

CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$CURRENT_BRANCH" != "main" ] && [ "$CURRENT_BRANCH" != "master" ]; then
    echo "ERROR: Must be on 'main' or 'master' branch to release (current: '${CURRENT_BRANCH}')." >&2
    exit 1
fi

if [ -n "$(git status --porcelain)" ]; then
    echo "ERROR: Working tree has uncommitted changes. Please commit or stash before releasing." >&2
    exit 1
fi

if git rev-parse -q --verify "refs/tags/${VERSION}" >/dev/null 2>&1; then
    echo "ERROR: Tag '${VERSION}' already exists locally." >&2
    exit 1
fi

if ! ORIGIN_URL="$(git remote get-url origin 2>/dev/null)"; then
    echo "ERROR: Git remote 'origin' is not configured." >&2
    exit 1
fi

if ! REMOTE_TAG="$(git ls-remote --tags origin "refs/tags/${VERSION}")"; then
    echo "ERROR: Failed to query remote tags from 'origin'." >&2
    exit 1
fi

if [ -n "$REMOTE_TAG" ]; then
    echo "ERROR: Tag '${VERSION}' already exists on remote 'origin'." >&2
    exit 1
fi

PKG_VER="$(python3 - << 'PY'
import pathlib
import re
import tomllib

pyproject = pathlib.Path("pyproject.toml")
if pyproject.is_file():
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    ver = data.get("project", {}).get("version")
    if isinstance(ver, str) and ver.strip():
        print(ver.strip())
        raise SystemExit(0)

for init_file in sorted(pathlib.Path("src").rglob("__init__.py")):
    match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_file.read_text(encoding="utf-8"))
    if match:
        print(match.group(1).strip())
        raise SystemExit(0)
PY
)"

if [ -z "$PKG_VER" ]; then
    echo "ERROR: Could not determine package version from pyproject.toml or src/*/__init__.py." >&2
    exit 1
fi

if [ "${VERSION#v}" != "$PKG_VER" ]; then
    echo "ERROR: Tag '${VERSION}' does not match package version '${PKG_VER}'." >&2
    echo "Update __version__ in src/thunar_action_hub/__init__.py to '${VERSION#v}', commit, and re-run." >&2
    exit 1
fi

# 3. Audit Suite Gate
echo "===> Running pre-release audit suite..."
./scripts/audit.sh

# 4. Dry-Run Confirmation
echo ""
echo "=== RELEASE CONFIRMATION ==="
echo "Target Tag:      ${VERSION}"
echo "Target Branch:   ${CURRENT_BRANCH}"
echo "Package Version: ${PKG_VER}"
echo "Audit Suite:     PASSED"
echo "============================="

if ! read -r -p "Proceed with creating and pushing tag '${VERSION}'? [y/N]: " CONFIRM; then
    echo ""
    echo "Release cancelled."
    exit 0
fi

if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "Release cancelled."
    exit 0
fi

# 5. Tag & Push
echo "===> Tagging ${VERSION}..."
git tag -a "$VERSION" -m "Release ${VERSION}"

echo "===> Pushing branch and tag to GitHub..."
git push origin "$CURRENT_BRANCH"
git push origin "$VERSION"

echo ""
if [[ "$ORIGIN_URL" =~ ^https?://github\.com/([^/]+/[^/.]+)(\.git)?$ ]]; then
    echo "Release ${VERSION} published! Monitor workflow: https://github.com/${BASH_REMATCH[1]}/actions/workflows/release.yml"
elif [[ "$ORIGIN_URL" =~ ^git@github\.com:([^/]+/[^/.]+)(\.git)?$ ]]; then
    echo "Release ${VERSION} published! Monitor workflow: https://github.com/${BASH_REMATCH[1]}/actions/workflows/release.yml"
else
    echo "Release ${VERSION} published! Check progress under GitHub Actions."
fi
