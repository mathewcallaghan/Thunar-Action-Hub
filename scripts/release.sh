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
        echo "Error: No version tag provided." >&2
        exit 1
    fi
fi

VERSION="${VERSION#"${VERSION%%[![:space:]]*}"}"
VERSION="${VERSION%"${VERSION##*[![:space:]]}"}"

if [ -z "$VERSION" ]; then
    echo "Error: Version tag cannot be empty." >&2
    exit 1
fi

if [[ "$VERSION" != v* ]]; then
    VERSION="v$VERSION"
fi

if ! [[ "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
    echo "Error: Invalid semver tag '$VERSION'. Expected format: vMAJOR.MINOR.PATCH (e.g. v0.1.0)." >&2
    exit 1
fi

# 2. Pre-flight Git State Checks
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "Error: Not inside a git repository." >&2
    exit 1
fi

CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$CURRENT_BRANCH" != "main" ]; then
    echo "Error: Releases must be created from 'main' (current branch: '$CURRENT_BRANCH')." >&2
    exit 1
fi

if [ -n "$(git status --porcelain)" ]; then
    echo "Error: Working directory is not clean. Commit or stash changes before releasing." >&2
    exit 1
fi

if git rev-parse -q --verify "refs/tags/$VERSION" >/dev/null 2>&1; then
    echo "Error: Tag '$VERSION' already exists locally." >&2
    exit 1
fi

if ! ORIGIN_URL="$(git remote get-url origin 2>/dev/null)"; then
    echo "Error: Git remote 'origin' is not configured." >&2
    exit 1
fi

if ! REMOTE_TAG="$(git ls-remote --tags origin "refs/tags/$VERSION")"; then
    echo "Error: Failed to query remote tags from 'origin'." >&2
    exit 1
fi

if [ -n "$REMOTE_TAG" ]; then
    echo "Error: Tag '$VERSION' already exists on remote 'origin'." >&2
    exit 1
fi

# 3. Audit Suite Gate
echo "Running pre-release audit suite..."
./scripts/audit.sh

# 4. Dry-Run Confirmation
cat << SUMMARY

=== RELEASE CONFIRMATION ===
Target Version: $VERSION
Target Branch:  main
Audit Passed:   YES
Action:         Create annotated tag & push to origin

SUMMARY

if ! read -r -p "Proceed with release? [y/N]: " CONFIRM; then
    echo ""
    echo "Release cancelled."
    exit 0
fi

if [[ "$CONFIRM" != "y" && "$CONFIRM" != "Y" ]]; then
    echo "Release cancelled."
    exit 0
fi

# 5. Tag & Push
git tag -a "$VERSION" -m "Release $VERSION"
git push origin main
git push origin "$VERSION"

WORKFLOW_URL="https://github.com/thunar-action-hub/thunar-action-hub/actions/workflows/release.yml"
if [[ "$ORIGIN_URL" =~ ^https?://github\.com/([^/]+/[^/.]+)(\.git)?$ ]]; then
    WORKFLOW_URL="https://github.com/${BASH_REMATCH[1]}/actions/workflows/release.yml"
elif [[ "$ORIGIN_URL" =~ ^git@github\.com:([^/]+/[^/.]+)(\.git)?$ ]]; then
    WORKFLOW_URL="https://github.com/${BASH_REMATCH[1]}/actions/workflows/release.yml"
fi

echo "Release $VERSION pushed successfully."
echo "Monitor the release build at: $WORKFLOW_URL"
