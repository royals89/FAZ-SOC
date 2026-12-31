#!/usr/bin/env bash
# Checks that must pass BEFORE `terraform plan` is run against the AWS account. Makes no AWS call.
#   infrastructure/terraform/preplan-check.sh
# It verifies: the two local input files exist and are not committed, no placeholder is left in them, every
# variable without a default has a value, formatting, offline validation and the mocked-provider tests.
# Exit code 0 means "ready to ask for approval to run the plan" - it does not run the plan.
set -uo pipefail
cd "$(dirname "$0")/environments/prod"
TF="${TERRAFORM:-terraform}"
rc=0
fail() { echo "FAIL: $*"; rc=1; }
ok() { echo "ok:   $*"; }

for f in terraform.tfvars backend.hcl; do
  if [ ! -f "$f" ]; then fail "$f is missing (copy $f.example and fill it in)"; continue; fi
  if git ls-files --error-unmatch "$f" >/dev/null 2>&1; then fail "$f is tracked by git; it must stay local"; fi
  if grep -nE '<[^>]+>' "$f" | grep -vE '^\s*[0-9]+:\s*#' >/dev/null; then
    fail "$f still contains placeholders:"; grep -nE '<[^>]+>' "$f" | grep -vE '^\s*[0-9]+:\s*#' | sed 's/^/        /'
  else ok "$f has no placeholders"; fi
done

if [ -f terraform.tfvars ]; then
  missing="$(python3 - <<'PY'
import re
src = open("variables.tf").read()
required = []
for m in re.finditer(r'variable "(\w+)" \{(.*?)\n\}', src, re.S):
    if not re.search(r"^\s*default\s*=", m.group(2), re.M):
        required.append(m.group(1))
tfvars = open("terraform.tfvars").read()
print(" ".join(v for v in required if not re.search(rf"^\s*{v}\s*=", tfvars, re.M)))
PY
)"
  if [ -n "$missing" ]; then fail "required variables without a value: $missing"; else ok "every required variable has a value"; fi
  for v in monthly_budget_limit_usd operations_subscriptions interface_endpoint_services; do
    grep -qE "^\s*$v\s*=" terraform.tfvars || echo "note: $v is not set (open decision; see docs/Production_Readiness_Checklist.md)"
  done
fi

"$TF" fmt -check -recursive ../.. >/dev/null 2>&1 && ok "terraform fmt" || fail "terraform fmt -check"
if CHECKPOINT_DISABLE=1 "$TF" test >/tmp/soc-preplan-test.$$ 2>&1; then ok "terraform test: $(tail -1 /tmp/soc-preplan-test.$$ | sed 's/\x1b\[[0-9;]*m//g')"; else fail "terraform test"; tail -5 /tmp/soc-preplan-test.$$; fi
rm -f /tmp/soc-preplan-test.$$

echo
if [ "$rc" -eq 0 ]; then echo "PRE-PLAN CHECK PASSED. Running the plan still needs explicit approval and read access to the account."
else echo "PRE-PLAN CHECK FAILED. Do not run terraform plan."; fi
exit "$rc"
