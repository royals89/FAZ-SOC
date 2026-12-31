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


# --- image build and supply chain (Milestone 10) ---------------------------------------------------

def _build_list():
    script = (ROOT / "deployment" / "images" / "build-images.sh").read_text()
    block = script[script.index('IMAGES="') + 8:]
    return [ln.split("|") for ln in block[:block.index('"')].strip().splitlines()]


def test_every_image_compose_pulls_is_built_and_has_a_registry_repository():
    built = {name for name, _, _ in _build_list()}
    pulled = {s["image"].split("/")[1].split(":")[0] for s in SERVICES.values()}
    assert pulled <= built, f"compose pulls images the build script does not build: {pulled - built}"
    variables = (ROOT / "infrastructure/terraform/environments/prod/variables.tf").read_text()
    repos = set(re.findall(r'"([a-z-]+)"', re.search(r'variable "ecr_repositories" \{.*?default\s*=\s*\[(.*?)\]', variables, re.S).group(1)))
    assert built == repos, f"build list and ECR repositories differ: {built ^ repos}"
    for name, dockerfile, context in _build_list():
        assert (ROOT / dockerfile).is_file() and (ROOT / context).is_dir(), name


@pytest.mark.parametrize("image", ["collector", "backend", "workers", "ai"])
def test_python_images_install_only_hash_locked_packages(image):
    text = (ROOT / image / "Dockerfile").read_text()
    installs = re.findall(r"pip install ([^\n&]+)", text)
    assert installs, image
    assert any("--require-hashes" in i and "requirements.lock" in i for i in installs), "third-party packages come from the lock file"
    for i in installs:
        assert "--require-hashes" in i or ("--no-deps" in i and "--no-index" in i), f"this install could fetch unpinned packages: {i}"
    lock = (ROOT / image / "requirements.lock").read_text()
    pins = re.findall(r"^([A-Za-z0-9_.\-\[\]]+)==\S+ \\$", lock, re.M)
    assert pins and lock.count("--hash=sha256:") >= len(pins), "every locked package has at least one hash"
    assert not re.search(r"^(soc-|-e |git\+|https?://)", lock, re.M), "no local, editable or URL requirements in a lock file"


def test_frontend_image_installs_from_the_lock_file():
    text = (ROOT / "frontend" / "Dockerfile").read_text()
    assert "npm ci" in text and "npm install" not in text and (ROOT / "frontend" / "package-lock.json").is_file()


def test_root_build_context_is_an_allow_list():
    lines = [ln.strip() for ln in (ROOT / ".dockerignore").read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines[0] == "*", "exclude everything first"
    allowed = {ln[1:].rstrip("/") for ln in lines if ln.startswith("!")}
    copied = set()
    for image in ("backend", "workers", "ai"):
        for src in re.findall(r"^COPY (?!--from)(\S+)", (ROOT / image / "Dockerfile").read_text(), re.M):
            copied.add(src.split("/")[0])
    assert copied <= allowed, f"Dockerfiles copy paths the build context excludes: {copied - allowed}"
    assert not ({".git", "frontend", "docs", "infrastructure"} & allowed)


def test_every_service_that_calls_aws_gets_the_endpoint_settings():
    for name, s in SERVICES.items():
        env = s.get("environment") or {}
        if "AWS_REGION" in env:
            for key in ("AWS_ENDPOINT_URL_CLOUDWATCH", "AWS_ENDPOINT_URL_KINESIS", "AWS_ENDPOINT_URL_SQS", "AWS_ENDPOINT_URL_S3"):
                assert key in env, f"{name} calls AWS but does not receive {key}"


def test_host_install_writes_a_broker_entry_for_every_credentials_mount(tmp_path):
    import json
    import subprocess
    mounts = set(re.findall(r"/run/soc/creds/([a-z-]+):/run/creds:ro", (ROOT / "docker-compose.yml").read_text()))
    keys = {("collector-publisher" if m == "kinesis-publisher" else m) for m in mounts}
    main_tf = (ROOT / "infrastructure/terraform/environments/prod/main.tf").read_text()
    roles_block = main_tf[main_tf.index("function_roles = {"):]
    defined = set(re.findall(r"^    ([a-z-]+) = \{", roles_block[:roles_block.index("\n  }\n")], re.M))
    assert keys == defined, f"credential mounts and Terraform function roles differ: {keys ^ defined}"
    roles = tmp_path / "roles.json"
    roles.write_text(json.dumps({k: f"arn:aws:iam::111111111111:role/soc-prod-{k}" for k in defined}))
    out = tmp_path / "root"
    r = subprocess.run([str(ROOT / "deployment/host/install-host.sh"), "--roles", str(roles), "--prefix", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    lines = [ln.split() for ln in (out / "etc/soc/broker.conf").read_text().splitlines() if not ln.startswith("#")]
    assert {ln[0] for ln in lines} == mounts and all(ln[2].isdigit() for ln in lines)
    assert (out / "opt/soc/docker-compose.yml").read_text() == (ROOT / "docker-compose.yml").read_text()
    roles.write_text(json.dumps({"backend": "arn:aws:iam::111111111111:role/x"}))
    bad = subprocess.run([str(ROOT / "deployment/host/install-host.sh"), "--roles", str(roles), "--prefix", str(tmp_path / "r2")],
                         capture_output=True, text=True)
    assert bad.returncode != 0 and not (tmp_path / "r2/etc/soc/broker.conf").exists()


def test_settings_example_lists_every_compose_variable_and_no_secret():
    compose = (ROOT / "docker-compose.yml").read_text()
    used = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
    example = (ROOT / "deployment/compose/soc.env.example").read_text()
    listed = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]*)=", example, re.M))
    assert used <= listed, f"compose variables missing from the settings example: {sorted(used - listed)}"
    assert listed <= used, f"settings example lists variables compose does not read: {sorted(listed - used)}"
    assert not re.search(r"^(AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|\w*PASSWORD\w*|\w*_SECRET)=", example, re.M)
