#!/usr/bin/env bash
# ============================================================================
# Update esp-web-tools vendor files
#
# Downloads all dist/web/ files from unpkg.com for self-hosting.
# Run from anywhere — the script resolves its own directory.
#
# Usage:
#   ./update.sh              # update to latest
#   ./update.sh 10.2.1       # pin to specific version
#   ./update.sh --check      # check for new version without downloading
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKAGE="esp-web-tools"
CURRENT_VERSION=$(grep '^version:' "$SCRIPT_DIR/VERSION" 2>/dev/null | awk '{print $2}' || echo "unknown")

# ── Resolve target version ──────────────────────────────────────────────────

if [[ "${1:-}" == "--check" ]]; then
    LATEST=$(curl -sL "https://registry.npmjs.org/$PACKAGE/latest" | grep -o '"version":"[^"]*"' | head -1 | cut -d'"' -f4)
    echo "Current: $CURRENT_VERSION"
    echo "Latest:  $LATEST"
    if [[ "$CURRENT_VERSION" == "$LATEST" ]]; then
        echo "Up to date."
    else
        echo "Update available. Run: $0 $LATEST"
    fi
    exit 0
fi

TARGET_VERSION="${1:-latest}"

# Resolve "latest" to actual version number
if [[ "$TARGET_VERSION" == "latest" ]]; then
    TARGET_VERSION=$(curl -sL "https://registry.npmjs.org/$PACKAGE/latest" | grep -o '"version":"[^"]*"' | head -1 | cut -d'"' -f4)
fi

echo "Package:  $PACKAGE"
echo "Current:  $CURRENT_VERSION"
echo "Target:   $TARGET_VERSION"

if [[ "$CURRENT_VERSION" == "$TARGET_VERSION" ]]; then
    echo "Already at $TARGET_VERSION — nothing to do."
    exit 0
fi

# ── List files in dist/web/ ─────────────────────────────────────────────────

BASE_URL="https://unpkg.com/${PACKAGE}@${TARGET_VERSION}/dist/web"

echo ""
echo "Fetching file list from $BASE_URL/ ..."

FILES=$(curl -sL "$BASE_URL/" \
    | grep -oP 'href="[^"]*\.js"' \
    | sed 's/href="//;s/"//' \
    | grep -oP '[^/]+\.js$' \
    | sort -u)

FILE_COUNT=$(echo "$FILES" | wc -l)
echo "Found $FILE_COUNT JS files."

if [[ "$FILE_COUNT" -lt 5 ]]; then
    echo "ERROR: Expected at least 5 files, got $FILE_COUNT. Something is wrong."
    exit 1
fi

# ── Download ────────────────────────────────────────────────────────────────

echo ""
echo "Downloading to $SCRIPT_DIR ..."

# Remove old JS files (keep VERSION, LICENSE, update.sh)
find "$SCRIPT_DIR" -name '*.js' -delete

FAILED=0
for f in $FILES; do
    if curl -sL "$BASE_URL/$f" -o "$SCRIPT_DIR/$f"; then
        echo "  OK: $f"
    else
        echo "  FAIL: $f"
        FAILED=$((FAILED + 1))
    fi
done

if [[ "$FAILED" -gt 0 ]]; then
    echo ""
    echo "ERROR: $FAILED file(s) failed to download."
    exit 1
fi

# ── Update LICENSE ──────────────────────────────────────────────────────────

curl -sL "https://unpkg.com/${PACKAGE}@${TARGET_VERSION}/LICENSE" \
    -o "$SCRIPT_DIR/LICENSE" 2>/dev/null || true

# ── Update VERSION file ────────────────────────────────────────────────────

cat > "$SCRIPT_DIR/VERSION" <<EOF
package: esp-web-tools
version: $TARGET_VERSION
license: Apache-2.0
repository: https://github.com/esphome/esp-web-tools
source: https://unpkg.com/${PACKAGE}@${TARGET_VERSION}/dist/web/
downloaded: $(date +%Y-%m-%d)

To update, run: ./update.sh
EOF

# ── Summary ─────────────────────────────────────────────────────────────────

TOTAL_SIZE=$(du -sh "$SCRIPT_DIR"/*.js | tail -1 | awk '{print $1}')
echo ""
echo "Updated $CURRENT_VERSION -> $TARGET_VERSION ($FILE_COUNT files)"
echo ""
echo "IMPORTANT: Test the flash page after updating!"
echo "  The esp-web-tools build output uses hashed filenames (e.g. install-dialog-C5LjR_e6.js)."
echo "  These change between versions, but the entry point (install-button.js) stays the same,"
echo "  so no template changes should be needed."
