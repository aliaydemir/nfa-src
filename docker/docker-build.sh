#!/bin/bash
# NFA Docker Build Script
# Builds Docker image and exports as tar.gz
#
# Usage: ./docker/docker-build.sh
# Run from repo root directory, on any machine with Docker installed
#
# Output: ~/nfa-<arch>.tar.gz and ~/nfa-<arch>.tar.gz.sha256

set -euo pipefail

# Colors
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
RED='\033[0;31m'
NC='\033[0m'

IMAGE_NAME="nfa"
IMAGE_TAG="latest"

# Detect architecture: amd64 or arm64
ARCH=$(uname -m)
case "$ARCH" in
    x86_64)  ARCH_LABEL="amd64" ;;
    aarch64) ARCH_LABEL="arm64" ;;
    *)       ARCH_LABEL="$ARCH" ;;
esac
OUTPUT_FILE="$HOME/nfa-${ARCH_LABEL}.tar.gz"

# Find repo root (script is in docker/ subfolder)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION=$(cat "$REPO_ROOT/VERSION" 2>/dev/null || echo "dev")
GIT_COMMIT=$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || printf 'unknown')

echo -e "${CYAN}╔══════════════════════════════════════╗${NC}"
echo -e "${CYAN}║$(printf '    %-34s' "NFA Docker Build v${VERSION}")║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════╝${NC}"
echo ""

# Check Docker
if ! command -v docker &> /dev/null; then
    echo -e "${RED}Error: Docker not installed${NC}"
    exit 1
fi

# Both Docker tags are shared. Hold the archive lock from the first
# tag mutation through docker save and publication of the verified pair.
archive_name=${OUTPUT_FILE##*/}
# The lock follows the open file description. Keep its inode across builds:
# concurrent waiters and new publishers must always lock the same file.
publish_state_dir="$HOME/.local/state/nfa-build-docker"
mkdir -p -m 700 "$publish_state_dir"
exec 9>>"$publish_state_dir/$archive_name.publish.flock"
if command -v flock >/dev/null; then
    flock -x 9
else
    # Stock macOS supplies Perl's flock() without the flock command-line tool.
    perl -MFcntl=:flock -e 'open(my $fd, ">&=", 9) or die "open lock fd: $!"; flock($fd, LOCK_EX) or die "lock: $!"'
fi

echo -e "${YELLOW}[1/3]${NC} Building Docker image..."
cd "$REPO_ROOT"
stage_dir=$(mktemp -d "${OUTPUT_FILE}.stage.XXXXXXXX")
trap 'rm -rf -- "$stage_dir"' EXIT
staged_archive="$stage_dir/$archive_name"
CHECKSUM_FILE="${OUTPUT_FILE}.sha256"

# The archive belongs to this user, but the image tags belong to the daemon.
export ARCH_LABEL VERSION GIT_COMMIT IMAGE_NAME IMAGE_TAG OUTPUT_FILE staged_archive GREEN NC YELLOW
python3 -I "$SCRIPT_DIR/build-guard.py" "$staged_archive" "$ARCH_LABEL" "$VERSION" "$GIT_COMMIT" <<'DOCKER_STEPS'
set -euo pipefail
sudo docker build \
    -f docker/Dockerfile \
    --build-arg TARGETARCH="${ARCH_LABEL}" \
    --build-arg NFA_VERSION="${VERSION}" \
    --label "org.opencontainers.image.revision=${GIT_COMMIT}" \
    -t "${IMAGE_NAME}:${IMAGE_TAG}" \
    -t "${IMAGE_NAME}:${VERSION}" \
    . 2>&1 | tail -5
echo -e "${GREEN}  ✓ Built${NC}"
echo ""

echo -e "${YELLOW}[2/3]${NC} Image info:"
sudo docker images ${IMAGE_NAME} --format '  {{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedAt}}'
echo ""

echo -e "${YELLOW}[3/3]${NC} Exporting to ${OUTPUT_FILE}..."
sudo docker save "${IMAGE_NAME}:${IMAGE_TAG}" "${IMAGE_NAME}:${VERSION}" | gzip > "$staged_archive"
DOCKER_STEPS
chmod 644 "$staged_archive"
SIZE=$(du -h "$staged_archive" | awk 'NR == 1 {print $1}')

# Store the basename in the checksum so operators can verify the transferred pair.
if command -v sha256sum >/dev/null; then
    (cd "$stage_dir" && sha256sum "$archive_name") > "$staged_archive.sha256"
elif command -v shasum >/dev/null; then
    (cd "$stage_dir" && shasum -a 256 "$archive_name") > "$staged_archive.sha256"
else
    echo -e "${YELLOW}  ⚠ SHA-256 not written (neither sha256sum nor shasum available)${NC}"
fi

# Withdraw the old checksum before swapping the archive.
if [[ -d "$OUTPUT_FILE" || -d "$CHECKSUM_FILE" ]]; then
    echo "The archive or checksum destination is a directory." >&2
    exit 1
fi
if [[ -e "$CHECKSUM_FILE" && ! -s "$staged_archive.sha256" ]]; then
    echo "Keeping the previous verified archive because the replacement has no checksum." >&2
    exit 1
fi
if [[ -f "$staged_archive.sha256" ]]; then
    chmod 644 "$staged_archive.sha256"
fi
if [[ -e "$OUTPUT_FILE" ]]; then ln "$OUTPUT_FILE" "$stage_dir/previous-archive"; fi
if [[ -e "$CHECKSUM_FILE" ]]; then mv "$CHECKSUM_FILE" "$stage_dir/previous-checksum"; fi
if ! mv -f "$staged_archive" "$OUTPUT_FILE"; then
    if [[ -e "$stage_dir/previous-checksum" ]]; then mv "$stage_dir/previous-checksum" "$CHECKSUM_FILE"; fi
    exit 1
fi
if [[ -f "$staged_archive.sha256" ]]; then
    if ! mv -f "$staged_archive.sha256" "$CHECKSUM_FILE"; then
        if [[ -e "$stage_dir/previous-archive" ]]; then
            mv "$stage_dir/previous-archive" "$OUTPUT_FILE"
        else
            rm -f "$OUTPUT_FILE"
        fi
        if [[ -e "$stage_dir/previous-checksum" ]]; then mv "$stage_dir/previous-checksum" "$CHECKSUM_FILE"; fi
        exit 1
    fi
    echo -e "${GREEN}  ✓ SHA-256 written to ${CHECKSUM_FILE}${NC}"
else
    CHECKSUM_FILE=""
fi
exec 9>&-
echo -e "${GREEN}  ✓ Exported (${SIZE})${NC}"
echo ""

echo -e "${GREEN}╔══════════════════════════════════════╗${NC}"
echo -e "${GREEN}║    Build Complete!                   ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════╝${NC}"
echo ""
echo -e "Image:  ${CYAN}${IMAGE_NAME}:${VERSION}${NC} (${SIZE})"
echo -e "Commit: ${CYAN}${GIT_COMMIT}${NC}"
echo -e "Arch:   ${CYAN}${ARCH_LABEL}${NC}"
echo -e "File:   ${CYAN}${OUTPUT_FILE}${NC}"
[ -z "${CHECKSUM_FILE}" ] || echo -e "SHA256: ${CYAN}${CHECKSUM_FILE}${NC}"
echo ""
if [ -n "${CHECKSUM_FILE}" ]; then
    echo -e "Upload: ${YELLOW}scp ~/nfa-${ARCH_LABEL}.tar.gz ~/nfa-${ARCH_LABEL}.tar.gz.sha256 user@host:~/${NC}"
else
    echo -e "Upload: ${YELLOW}scp ~/nfa-${ARCH_LABEL}.tar.gz user@host:~/${NC}"
fi
echo -e "Load:   ${YELLOW}docker load < nfa-${ARCH_LABEL}.tar.gz${NC}"
echo -e "Run:    ${YELLOW}see \"Quick start\" in DOCKER.md${NC}"
echo -e "Release: check the image once on a Cumulus switch: ${YELLOW}sudo bash docker/test-mgmt-vrf-switch.sh${NC}"
