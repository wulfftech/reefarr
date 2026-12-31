#!/usr/bin/env bash
# Prints one version's section of CHANGELOG.md, without its heading. Fails when there is none, or
# nothing in it: a release always says what it is.
#
#   scripts/release-notes.sh 0.1.0
set -euo pipefail

version="${1:?usage: scripts/release-notes.sh <version>}"
changelog="$(dirname "$0")/../CHANGELOG.md"

notes="$(awk -v heading="## [${version}]" '
    index($0, heading) == 1 { found = 1; next }
    found && /^## \[/ { exit }
    found { print }
' "${changelog}")"

if [[ -z "${notes//[[:space:]]/}" ]]; then
    echo "CHANGELOG.md has no notes for ${version}" >&2
    exit 1
fi
printf '%s\n' "${notes}"
