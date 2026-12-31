#!/usr/bin/env bash
# Regenerate the hash-locked Python dependency files used by the container images.
#   deployment/images/lock-dependencies.sh            regenerate all lock files
#   deployment/images/lock-dependencies.sh --check    fail if a lock file is out of date with pyproject.toml
#
# Needs `uv` and access to PyPI. One lock file per image, covering every package the image installs
# (direct and transitive) with SHA-256 hashes, for Python 3.13 on x86-64 Linux (the image platform).
# Run it when a pyproject.toml dependency changes or to take security updates, then run the tests.
set -euo pipefail
cd "$(dirname "$0")/../.."
PY_VERSION=3.13
PLATFORM=x86_64-manylinux_2_28
BUILD_TOOLS="setuptools"   # build backend; the newest release is taken at lock time and then pinned with hashes, so image builds need no unpinned download
check=0; [ "${1:-}" = "--check" ] && check=1

# image -> "project[extra] ..." whose dependencies it installs (see each Dockerfile)
declare -A IMAGES=(
  [collector]="collector"
  [backend]="backend"
  [workers]="collector backend workers ai"
  [ai]="collector backend workers ai[runtime]"
)

deps() {  # print the third-party requirements of the given projects
  python3 - "$@" <<'PY'
import re, sys, tomllib
out = set()
for spec in sys.argv[1:]:
    m = re.fullmatch(r"(\w+)(?:\[(\w+)\])?", spec)
    proj = tomllib.load(open(f"{m.group(1)}/pyproject.toml", "rb"))["project"]
    reqs = list(proj.get("dependencies", []))
    if m.group(2):
        reqs += proj["optional-dependencies"][m.group(2)]
    out.update(r for r in reqs if not r.startswith("soc-"))   # soc-* are this repository's own packages
print("\n".join(sorted(out)))
PY
}

rc=0
for image in "${!IMAGES[@]}"; do
  in="$(mktemp)"; out="$(mktemp)"
  # shellcheck disable=SC2086
  { deps ${IMAGES[$image]}; printf '%s\n' $BUILD_TOOLS; } > "$in"
  lock="$image/requirements.lock"
  args=(--generate-hashes --python-version "$PY_VERSION" --python-platform "$PLATFORM" --no-header --no-annotate --quiet)
  if [ "$check" -eq 1 ]; then
    # Resolve against the existing lock: unchanged inputs give an identical file.
    cp "$lock" "$out"
    uv pip compile "${args[@]}" "$in" -o "$out"
    if ! diff -q "$lock" "$out" >/dev/null; then echo "OUT OF DATE: $lock"; rc=1; else echo "ok: $lock"; fi
  else
    uv pip compile "${args[@]}" --upgrade "$in" -o "$lock"
    echo "wrote $lock ($(grep -c '^[a-zA-Z0-9]' "$lock") packages)"
  fi
  rm -f "$in" "$out"
done
exit "$rc"
