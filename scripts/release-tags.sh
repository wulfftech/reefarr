#!/usr/bin/env bash
# The image tags one version moves, given the versions already released on stdin (v0.1.0, one a
# line): always its own, and :0.1 and :latest only when nothing higher is released. So a 0.1.5
# after 0.2.0, or an old release run again, takes neither back.
#
#   gh release list --json tagName --jq '.[].tagName' | scripts/release-tags.sh 0.1.0
set -euo pipefail

version="${1:?usage: scripts/release-tags.sh <version>}"
minor="${version%.*}"
released="$(grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' | sed 's/^v//' || true)"

highest() {
    printf '%s\n' "${version}" "$@" | sort -V | tail -n 1
}

echo "${version}"
# shellcheck disable=SC2086 # one version a word, and nothing else gets past the grep above
[[ "$(highest $(grep -E "^${minor//./\\.}\." <<< "${released}" || true))" != "${version}" ]] || echo "${minor}"
# shellcheck disable=SC2086
[[ "$(highest ${released})" != "${version}" ]] || echo latest
