#!/usr/bin/env bash
# Runs a test or mutation command on the test host instead of this machine, in a copy of the working
# tree as git sees it (tracked files and untracked ones that are not ignored, uncommitted edits
# included), and exits with the command's own status. One run at a time: a run that finds the host busy
# says so and waits for the lock, so parallel sessions queue instead of starving each other.
#
#   scripts/remote-run.sh python -m pytest -p no:cacheprovider -o addopts="" -q
#   scripts/remote-run.sh python -m pytest -p no:cacheprovider -o addopts="" -q tests/test_fallback_decides.py
#   scripts/remote-run.sh python tools/mutate.py mutate-spec.json
#
# The host comes from REEFARR_TEST_HOST (an ssh destination), else from .worker/test-host.env in
# the main checkout, which every worktree shares (git-ignored, so the host stays out of the repository):
#
#   REEFARR_TEST_HOST=you@build-box
#   REEFARR_TEST_SSH_KEY=~/.ssh/id_ed25519
#
# With no host, or REEFARR_TEST_HOST=local, the command runs here, so a script can call this either way.
#
# The host is any Linux machine with ssh, tar, rsync and flock, and ~/reefarr-tools/env.sh, which
# puts a Python with the test dependencies first on PATH (a venv with pytest, flask, requests, PyYAML and
# ruamel.yaml, and never yt-dlp). Each checkout gets its own folder there
# (~/reefarr-runs/<name>-<hash>); every file in it is made to match the tree, deletions included.
#
# The tree goes with git's line endings, not this checkout's: a Windows working tree is CRLF and the
# test host, like the index, is LF. It is staged into a throwaway index (the real one is never touched), so
# what is sent is exactly what `git add -A` would commit, and git archive writes that out as LF.
set -euo pipefail

root="$(git rev-parse --show-toplevel)"
cd "${root}"

if [[ -z "${REEFARR_TEST_HOST:-}" ]]; then
    common="$(git rev-parse --path-format=absolute --git-common-dir)"
    config="$(dirname "${common}")/.worker/test-host.env"
    if [[ -f "${config}" ]]; then
        # shellcheck source=/dev/null
        . "${config}"
    fi
fi

host="${REEFARR_TEST_HOST:-local}"
if [[ $# -eq 0 ]]; then
    echo "usage: scripts/remote-run.sh <command> [args...]" >&2
    exit 2
fi
if [[ "${host}" == "local" ]]; then
    exec "$@"
fi

ssh_bin=ssh
key="${REEFARR_TEST_SSH_KEY:-}"
if grep -qi microsoft /proc/version 2>/dev/null && [[ -x /mnt/c/Windows/System32/OpenSSH/ssh.exe ]]; then
    # Under WSL a key on the Windows drive has the open permissions WSL's ssh refuses; Windows' own ssh
    # reads it where it is, given a Windows path.
    ssh_bin=/mnt/c/Windows/System32/OpenSSH/ssh.exe
    if [[ "${key}" =~ ^/([a-z])/(.*)$ ]]; then
        key="${BASH_REMATCH[1]^}:/${BASH_REMATCH[2]}"
    elif [[ "${key}" == /mnt/* ]]; then
        key="$(wslpath -w "${key}")"
    fi
fi
ssh_args=(-T -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30)
if [[ -n "${key}" ]]; then
    ssh_args+=(-i "${key}")
fi

# One folder per checkout: its name, and a hash of its path so two worktrees of the same name never share.
slot="$(basename "${root}")-$(printf '%s' "${root}" | sha1sum | cut -c1-10)"
work="reefarr-runs/${slot}"
stage="reefarr-runs/.stage-${slot}-$$-${RANDOM}"

# The command, quoted for the remote bash exactly as it was given here.
command=""
for argument in "$@"; do
    command+="$(printf '%q' "${argument}") "
done

# The tree as `git add -A` would commit it, in an index of its own.
index="$(mktemp)"
trap 'rm -f "${index}"' EXIT
cp "$(git rev-parse --git-path index)" "${index}"
GIT_INDEX_FILE="${index}" git -c core.safecrlf=false add -A
tree="$(GIT_INDEX_FILE="${index}" git write-tree)"

echo "remote-run: sending the tree to ${host}" >&2
git -c core.autocrlf=false archive --format=tar "${tree}" \
    | gzip -c \
    | "${ssh_bin}" "${ssh_args[@]}" "${host}" "mkdir -p '${stage}' && tar -xzf - -C '${stage}'"

# Under the lock: make the run folder match the tree, then run. The staging copy goes whatever the
# command does.
status=0
"${ssh_bin}" "${ssh_args[@]}" "${host}" "bash -s" <<REMOTE || status=$?
set -uo pipefail
trap 'rm -rf "\$HOME/${stage}"' EXIT
mkdir -p "\$HOME/reefarr-tools" "\$HOME/${work}"
exec 9>"\$HOME/reefarr-tools/run.lock"
if ! flock -n 9; then
    echo "remote-run: ${host} is running another check; waiting for it" >&2
    flock 9
fi
rsync -a --delete --exclude=__pycache__/ --exclude=.pytest_cache/ "\$HOME/${stage}/" "\$HOME/${work}/"
cd "\$HOME/${work}"
. "\$HOME/reefarr-tools/env.sh"
echo "remote-run: running on ${host}: ${command}" >&2
# Not on this script's stdin: bash -s reads the rest of the script from it. Nor on the lock's
# descriptor, which a child that outlives the run would otherwise hold.
${command} </dev/null 9>&-
exit \$?
REMOTE
exit "${status}"
