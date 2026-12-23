#!/usr/bin/env bash
# Cut a release: set the version, run the tests, commit, tag and (with --push) push.
# Pushing the tag starts the Release workflow, which builds and publishes it on GitHub.
#
#   scripts/release.sh 0.2.0            prepare v0.2.0 locally
#   scripts/release.sh 0.2.0 --push     ... and push main and the tag
set -euo pipefail
cd "$(dirname "$0")/.."
NEW="${1:?usage: scripts/release.sh X.Y.Z [--push]}"
NEW="${NEW#v}"
[[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "The version must look like 1.2.3"; exit 1; }
[[ "$(git branch --show-current)" == "main" ]] || { echo "Releases are cut from main."; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "Commit or stash your changes first."; exit 1; }
if git rev-parse -q --verify "refs/tags/v$NEW" >/dev/null; then echo "v$NEW already exists."; exit 1; fi

sed -i '' -E "s/^__version__ = \".*\"/__version__ = \"$NEW\"/" localcua/__init__.py
PY="${PYTHON:-python3}"
[[ -z "${PYTHON:-}" && -x .venv/bin/python ]] && PY=.venv/bin/python
"$PY" -m pytest -q
if ! git diff --quiet localcua/__init__.py; then
  git commit -q -m "Prepare release of version $NEW" localcua/__init__.py
fi
git tag -a "v$NEW" -m "localcua $NEW"

if [[ "${2:-}" == "--push" ]]; then
  git push origin main "v$NEW"
  echo "Pushed v$NEW: the Release workflow now builds and publishes it."
else
  echo "Tagged v$NEW. Publish it with:  git push origin main v$NEW"
fi
