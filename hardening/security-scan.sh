#!/usr/bin/env bash
# Repeatable security scan. Needs: pip-audit, bandit, checkov on PATH (pip install pip-audit bandit checkov)
# and npm. Reads only; changes nothing. Exit code 1 if any step reports a finding.
#
# Covers: known vulnerabilities in pinned Python and npm dependencies, static analysis of Python,
# Terraform and Dockerfile policy, and the container/compose policy tests.
# Does NOT cover: container image contents (needs built images and an image scanner; Milestone 10),
# and anything in a live AWS account.
set -u
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
rc=0
step() { printf '\n== %s ==\n' "$1"; }

step "pip-audit: pinned Python dependencies"
for proj in backend workers collector pipeline ai; do
  req="$(mktemp)"
  "$PY" - "$proj/pyproject.toml" > "$req" <<'PYEOF'
import sys, tomllib
d = tomllib.load(open(sys.argv[1], "rb"))["project"]
deps = list(d.get("dependencies", []))
for extra, items in d.get("optional-dependencies", {}).items():
    if extra != "test":
        deps += items
print("\n".join(x for x in deps if not x.startswith("soc-")))
PYEOF
  if [ -s "$req" ]; then
    echo "-- $proj"
    # CVE-2026-137940 (pillow 13.0.0, pulled in by reportlab): no fixed release exists yet. The report worker
    # never opens image files. Remove this exception when a fixed pillow is published.
    pip-audit --progress-spinner off --ignore-vuln CVE-2026-137940 -r "$req" || rc=1
  fi
  rm -f "$req"
done

step "npm audit: web interface"
(cd frontend && npm audit --audit-level=low) || rc=1

step "bandit: Python static analysis (medium severity and above)"
bandit -q -r backend/soc_backend workers/soc_workers collector/soc_collector pipeline/soc_pipeline ai/soc_ai -ll || rc=1

step "checkov: Terraform"
checkov --config-file hardening/.checkov.yaml -d infrastructure/terraform --framework terraform || rc=1

step "checkov: Dockerfiles"
checkov --config-file hardening/.checkov.yaml -d . --framework dockerfile --skip-path frontend/node_modules || rc=1

step "container and compose policy tests"
"$PY" -m pytest -q hardening/tests || rc=1

echo
[ "$rc" -eq 0 ] && echo "security scan: no findings" || echo "security scan: FINDINGS above"
exit "$rc"
