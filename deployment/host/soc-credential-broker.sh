#!/usr/bin/env bash
# Host-side credential broker for SOC containers.
#
# Containers cannot reach instance metadata (IMDSv2 hop limit 1). This script,
# run on the HOST by a systemd timer, assumes each per-function role with the
# instance role and writes short-lived credentials to a tmpfs file that is
# mounted read-only into exactly one container.
#
#   /etc/soc/broker.conf   lines of:  <service>  <role-arn>  <numeric-gid>
#   /run/soc/creds/<service>/credentials.json     (0440 root:<gid>)
#
# STATUS: NOT TESTED against AWS (no deployment approved). Needs AWS CLI v2 on the host.
set -euo pipefail

CONF="${SOC_BROKER_CONF:-/etc/soc/broker.conf}"
OUT="${SOC_BROKER_DIR:-/run/soc/creds}"
DURATION="${SOC_BROKER_DURATION:-3600}"
rc=0

while read -r service role gid _; do
  case "$service" in ''|\#*) continue ;; esac
  dir="$OUT/$service"
  install -d -m 0750 -o root -g "$gid" "$dir"
  tmp="$(mktemp "$dir/.credentials.XXXXXX")"
  if aws sts assume-role --role-arn "$role" --role-session-name "soc-$service-$(hostname -s)" \
       --duration-seconds "$DURATION" --query Credentials --output json > "$tmp"; then
    chown root:"$gid" "$tmp"
    chmod 0440 "$tmp"
    mv -f "$tmp" "$dir/credentials.json"
  else
    echo "ERROR: assume-role failed for $service ($role)" >&2
    : > "$tmp"
    unlink "$tmp"
    rc=1
  fi
done < "$CONF"
exit "$rc"
