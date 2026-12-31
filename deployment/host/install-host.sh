#!/usr/bin/env bash
# Install the SOC application files on the EC2 host. Run as root ON THE HOST, from a checkout of this
# repository at the commit being deployed, after cloud-init (host-bootstrap) has finished.
#
#   deployment/host/install-host.sh --roles <function_role_arns.json> [--prefix <dir>]
#
#   --roles    output of:  terraform output -json function_role_arns   (run where Terraform runs, copy the file over)
#   --prefix   install under this directory instead of / (used by the test; no systemctl calls are made then)
#
# It installs: /opt/soc/docker-compose.yml, the credential broker (script, systemd service and timer) and
# /etc/soc/broker.conf. It does NOT write settings or secrets: /opt/soc/.env, /etc/soc/collector.env, the TLS
# certificate and key, the RDS certificate bundle and the OIDC client secret are placed by the operator
# (docs/Deployment_Guide.md, step 5). It does not start any container.
#
# STATUS: file handling tested locally with --prefix. NOT TESTED on a real host.
set -euo pipefail
cd "$(dirname "$0")/../.."

roles=""; prefix=""
while [ $# -gt 0 ]; do
  case "$1" in
    --roles) roles="$2"; shift 2 ;;
    --prefix) prefix="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -f "$roles" ] || { echo "--roles <file> is required (terraform output -json function_role_arns)" >&2; exit 2; }
if [ -z "$prefix" ]; then
  [ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 2; }
  command -v aws >/dev/null 2>&1 || { echo "AWS CLI v2 is not installed; the credential broker needs it" >&2; exit 2; }
  command -v docker >/dev/null 2>&1 || { echo "Docker is not installed; check /var/log/soc-bootstrap.log" >&2; exit 2; }
fi

install -d -m 0750 "$prefix/opt/soc" "$prefix/opt/soc/bin" "$prefix/etc/soc"
install -d -m 0755 "$prefix/etc/systemd/system"
install -m 0640 docker-compose.yml "$prefix/opt/soc/docker-compose.yml"
install -m 0750 deployment/host/soc-credential-broker.sh "$prefix/opt/soc/bin/soc-credential-broker.sh"
install -m 0644 deployment/host/soc-credential-broker.service deployment/host/soc-credential-broker.timer "$prefix/etc/systemd/system/"

# One broker line per function role: <credentials directory> <role ARN> <group that may read the file>.
# The directory name is the one docker-compose.yml mounts (/run/soc/creds/<name>); the group is that container's GID.
python3 - "$roles" docker-compose.yml > "$prefix/etc/soc/broker.conf.new" <<'PY'
import json, re, sys
arns = json.load(open(sys.argv[1]))
compose = open(sys.argv[2]).read()
gids = {}
for block in re.split(r"\n  (?=[a-z-]+:\n)", compose):
    user = re.search(r'^\s+user: "(\d+):(\d+)"', block, re.M)
    mount = re.search(r"/run/soc/creds/([a-z-]+):/run/creds:ro", block)
    if user and mount:
        gids.setdefault(mount.group(1), user.group(2))
role_key = {"kinesis-publisher": "collector-publisher"}      # directory name -> Terraform role key, where they differ
arns = {name: arns.get(role_key.get(name, name)) for name in gids}
missing = sorted(n for n, a in arns.items() if not a)
if missing:
    sys.exit(f"no role ARN for: {', '.join(missing)} (is the Terraform output complete?)")
print("# Written by deployment/host/install-host.sh. <service> <role ARN> <gid>")
for name in sorted(gids):
    arn = arns[name]
    if not re.fullmatch(r"arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+", arn):
        sys.exit(f"not a role ARN for {name}: {arn}")
    print(name, arn, gids[name])
PY
chmod 0640 "$prefix/etc/soc/broker.conf.new"
mv -f "$prefix/etc/soc/broker.conf.new" "$prefix/etc/soc/broker.conf"
echo "installed compose file, credential broker and $(grep -vc '^#' "$prefix/etc/soc/broker.conf") broker entries"

if [ -z "$prefix" ]; then
  systemctl daemon-reload
  systemctl enable --now soc-credential-broker.timer
  systemctl start soc-credential-broker.service || { echo "credential broker failed: journalctl -u soc-credential-broker" >&2; exit 1; }
  ls -l /run/soc/creds/*/credentials.json
fi
