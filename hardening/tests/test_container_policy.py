"""Container and edge policy (Part 14), checked from the files that ship: docker-compose.yml, the
Dockerfiles and the reverse proxy configuration. Static checks only: no image is built or run here."""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]
ONE_SHOT = {"db-migrate", "opensearch-setup"}
DOCKERFILES = sorted(ROOT.glob("*/Dockerfile"))


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_is_hardened(name):
    s = SERVICES[name]
    uid = str(s.get("user", "")).split(":")[0]
    assert uid.isdigit() and int(uid) >= 1000, "runs as a numeric non-root user"
    assert s.get("read_only") is True, "root filesystem is read-only"
    assert s.get("cap_drop") == ["ALL"] and not s.get("cap_add"), "no Linux capabilities"
    assert "no-new-privileges:true" in s.get("security_opt", [])
    assert not s.get("privileged") and "pid" not in s and "ipc" not in s and s.get("network_mode") is None
    assert s.get("mem_limit") and s.get("cpus") and s.get("pids_limit"), "memory, CPU and process limits"
    assert s["logging"]["options"]["max-size"], "bounded logs"
    if name not in ONE_SHOT:
        assert s.get("healthcheck", {}).get("test"), "health check"
        assert s.get("restart") == "unless-stopped"
    for v in s.get("volumes", []):
        src = str(v).split(":")[0]
        assert "docker.sock" not in src and src not in ("/", "/etc", "/var", "/proc", "/sys", "/var/run", "/run"), v
    for t in s.get("tmpfs", []):
        assert "noexec" in t and "nosuid" in t


def test_each_long_running_service_has_its_own_identity():
    uids = {}
    for name, s in SERVICES.items():
        uids.setdefault(s["user"], []).append(name)
    shared = {u: n for u, n in uids.items() if len(n) > 1}
    # A one-shot job shares the identity of the service whose data it prepares, nothing else is shared.
    assert shared == {"2004:2004": ["backend", "db-migrate"], "2010:2010": ["opensearch-indexer", "opensearch-setup"]}, shared
    db_users = [s["environment"]["SOC_DB_USER"] for n, s in SERVICES.items() if "SOC_DB_USER" in s.get("environment", {}) and n not in ONE_SHOT]
    assert len(db_users) == len(set(db_users)), "each service has its own database role"


def test_only_the_collector_and_the_proxy_publish_ports_and_never_on_all_interfaces_for_the_ui():
    published = {n: s["ports"] for n, s in SERVICES.items() if s.get("ports")}
    assert set(published) == {"collector", "reverse-proxy"}
    assert published["reverse-proxy"][0].startswith("${SOC_UI_BIND_IP:?"), "the interface binds to one named private address"


def test_no_secret_values_or_static_aws_keys_in_compose():
    text = (ROOT / "docker-compose.yml").read_text()
    assert not re.search(r"AKIA[0-9A-Z]{16}|aws_secret_access_key|BEGIN [A-Z ]*PRIVATE KEY", text)
    for name, s in SERVICES.items():
        for k, v in (s.get("environment") or {}).items():
            if re.search(r"PASSWORD|SECRET|TOKEN|PRIVATE", k) and not k.endswith(("_FILE", "_ARN", "_PATH")):
                assert v in (None, "") or str(v).startswith(("/", "${")), f"{name}.{k} looks like an inline secret"
            assert k not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"), f"{name} sets a static AWS key"


def test_images_are_referenced_by_an_explicit_tag_variable():
    for name, s in SERVICES.items():
        assert re.fullmatch(r"\$\{SOC_IMAGE_REGISTRY\}/[a-z-]+:\$\{SOC_IMAGE_TAG\}", s["image"]), name
        assert "build" not in s, "images are built and scanned before deployment, not on the host"


@pytest.mark.parametrize("path", DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_policy(path):
    text = path.read_text()
    froms = re.findall(r"^FROM\s+(\S+)", text, re.M)
    assert froms and all(re.search(r"@sha256:[0-9a-f]{64}$", f) for f in froms), f"base images pinned by digest: {froms}"
    users = re.findall(r"^USER\s+(\S+)", text, re.M)
    assert users and users[-1].split(":")[0] not in ("0", "root"), "final stage does not run as root"
    assert not re.search(r"^ADD\s+https?://", text, re.M), "no remote ADD"
    assert not re.search(r"curl[^\n]*\|\s*(ba)?sh|wget[^\n]*\|\s*(ba)?sh", text), "no pipe-to-shell installs"
    assert not re.search(r"(PASSWORD|SECRET|TOKEN|API_KEY)\s*=\s*\S", text), "no secrets baked into the image"


def test_reverse_proxy_policy():
    conf = (ROOT / "reverse-proxy" / "nginx.conf").read_text()
    assert re.search(r"ssl_protocols\s+TLSv1\.2 TLSv1\.3;", conf), "TLS 1.2 and 1.3 only"
    assert "server_tokens off;" in conf
    for header in ("Strict-Transport-Security", "Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options",
                   "Referrer-Policy", "Permissions-Policy"):
        assert re.search(rf'add_header {header} "[^"]+" always;', conf), header
    csp = re.search(r'add_header Content-Security-Policy "([^"]+)"', conf).group(1)
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    script = re.search(r"script-src ([^;]+)", csp).group(1)
    assert "unsafe-inline" not in script and "unsafe-eval" not in script and "*" not in script
    assert "limit_req zone=" in conf and "client_max_body_size" in conf
    assert not re.search(r"listen\s+(\S+:)?80\b", conf), "no plain-HTTP listener"
