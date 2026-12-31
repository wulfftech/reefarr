#!/usr/bin/env bash
# Starts an image the way docker-compose.yml does and checks that it works: the user, the programs
# it needs, the daily yt-dlp update's directory, and the web UI's health check. It reaches no
# Sonarr and downloads nothing.
#
#   scripts/smoke-image.sh <image> [version]
set -euo pipefail

image="${1:?usage: scripts/smoke-image.sh <image> [version]}"
version="${2:-}"
name="reefarr-smoke-$$"

trap 'docker rm -f "${name}" > /dev/null 2>&1 || true' EXIT

fail() {
    echo "FAIL: $1" >&2
    docker logs "${name}" 2>&1 | tail -n 40 >&2 || true
    exit 1
}

# no config.yml on purpose: the web UI starts without one, and says so on its pages
docker run -d --name "${name}" --init --network none -e SONARR_API_KEY=not-a-key \
    "${image}" web --port 8600 > /dev/null

[[ "$(docker exec "${name}" id -u)" == 10001 ]] || fail "it does not run as uid 10001"
docker exec "${name}" ffmpeg -hide_banner -version > /dev/null || fail "no ffmpeg"
docker exec "${name}" ffprobe -hide_banner -version > /dev/null || fail "no ffprobe"
langs="$(docker exec "${name}" tesseract --list-langs)" || fail "no tesseract"
grep -qx eng <<< "${langs}" || fail "tesseract has no English"
docker exec "${name}" python -c 'import yt_dlp, Cryptodome' || fail "yt-dlp does not import"
# the MSYS_ variable stops Git Bash on Windows rewriting the container's path as one of its own
MSYS_NO_PATHCONV=1 docker exec "${name}" test -w /opt/venv/bin || fail "yt-dlp can't be updated"
docker exec "${name}" python -m reefarr --help > /dev/null || fail "the command line does not start"

running="$(docker exec "${name}" python -c 'import reefarr; print(reefarr.__version__)')"
[[ -z "${version}" || "${running}" == "${version}" ]] || fail "it is ${running}, not ${version}"

for _ in $(seq 1 30); do
    if docker exec "${name}" python -m reefarr.health web 8600 > /dev/null 2>&1; then
        echo "OK: ${image} is ${running}, $(docker exec "${name}" uname -m)"
        exit 0
    fi
    sleep 1
done
fail "the web UI did not answer within 30 seconds"
