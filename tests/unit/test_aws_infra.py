"""Phase 5 (private AWS server): the security properties the setup depends on.

These read the Terraform, Compose and workflow files as text/YAML, so they run
without AWS or Terraform installed. `terraform validate`, shellcheck and
actionlint are run separately (docs/deploy-aws.md).
"""
import importlib.util
import io
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
TF = ROOT / "infra" / "terraform"
SERVER = ROOT / "infra" / "server"


def _tf(name: str) -> str:
    return (TF / name).read_text(encoding="utf-8")


def _blocks(kind: str) -> list[str]:
    """Every `resource "<kind>"` block in the Terraform files."""
    all_tf = re.sub(r"#.*", "", "\n".join(p.read_text(encoding="utf-8") for p in TF.glob("*.tf")))
    return re.findall(rf'resource "{kind}" "[^"]+" \{{.*?\n\}}', all_tf, re.DOTALL)


def test_the_only_inbound_rule_is_port_80_from_cloudfront_when_public():
    ingress = _blocks("aws_vpc_security_group_ingress_rule")
    assert len(ingress) == 1
    rule = ingress[0]
    assert "count             = var.public_access ? 1 : 0" in rule
    assert re.search(r"from_port\s*=\s*80\b", rule) and re.search(r"to_port\s*=\s*80\b", rule)
    assert "prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id" in rule
    assert "cidr_ipv4" not in rule  # never an open CIDR
    assert 'name = "com.amazonaws.global.cloudfront.origin-facing"' in _tf("public.tf")
    all_tf = "\n".join(p.read_text(encoding="utf-8") for p in TF.glob("*.tf"))
    assert "ingress {" not in all_tf  # no inline rules either
    # Outbound is limited to what the app needs.
    assert sorted(re.findall(r"from_port\s*=\s*(\d+)", _tf("network.tf"))) == ["443", "7687", "80"]


def test_cloudfront_serves_https_only_and_proves_requests_came_through_it():
    public = _tf("public.tf")
    assert public.count('viewer_protocol_policy     = "redirect-to-https"') == 2
    assert 'name  = "X-Origin-Verify"' in public and "random_password.origin_verify.result" in public
    assert 'name = "Managed-CachingDisabled"' in public  # the app and API are never cached
    assert "Managed-AllViewerAndCloudFrontHeaders-2022-06" in public  # forwards CloudFront-Viewer-Address
    assert "TRUST_CLOUDFRONT_VIEWER_ADDRESS = \"true\"" in public and "PUBLIC_MODE" in public


def test_budget_tracks_usage_before_credits():
    budget = _tf("budget.tf")
    assert "include_credit = false" in budget


def test_instance_requires_imdsv2_encrypts_its_disk_and_uses_session_manager():
    compute = _tf("compute.tf")
    assert re.search(r'http_tokens\s*=\s*"required"', compute)
    assert re.search(r"http_put_response_hop_limit\s*=\s*1\b", compute)
    assert re.search(r"encrypted\s*=\s*true", compute)
    assert "AmazonSSMManagedInstanceCore" in _tf("iam.tf")
    assert "key_name" not in compute  # no SSH key pair


def test_github_deploy_role_trusts_only_this_repository_branch_via_oidc():
    iam = _tf("iam.tf")
    assert "sts:AssumeRoleWithWebIdentity" in iam
    assert '"token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"' in iam
    assert '"repo:${var.github_repository}:ref:refs/heads/${var.github_branch}"' in iam
    assert "StringLike" not in iam.split("github_deploy")[1].split("aws_iam_role_policy")[0]  # no wildcards in trust


def test_instance_reads_only_its_own_parameters():
    iam = _tf("iam.tf")
    assert 'param_path_arn = "arn:aws:ssm:${var.region}:${local.account_id}:parameter/${var.project}"' in iam
    assert '"kms:ViaService" = "ssm.${var.region}.amazonaws.com"' in iam


def test_ops_bucket_is_private_encrypted_and_tls_only():
    storage = _tf("storage.tf")
    for flag in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{flag}\s*=\s*true", storage), flag
    assert '"aws:SecureTransport" = "false"' in storage
    assert 'sse_algorithm = "AES256"' in storage


def test_api_keys_are_not_in_terraform():
    all_tf = "\n".join(p.read_text(encoding="utf-8") for p in TF.glob("*.tf"))
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "API_SECRET_KEY", "POSTGRES_PASSWORD"):
        assert name not in all_tf
    # Terraform manages only the CloudFront origin secret and the public-mode settings.
    params = _blocks("aws_ssm_parameter")
    assert len(params) == 2
    assert any('"/${var.project}/ORIGIN_VERIFY_SECRET"' in p and '"SecureString"' in p for p in params)


def test_aws_compose_publishes_only_the_frontend():
    compose = yaml.safe_load((SERVER / "docker-compose.aws.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    published = {name: s.get("ports", []) for name, s in services.items() if s.get("ports")}
    # 80 is reachable only from CloudFront (security group); 3000 only on the server's loopback.
    assert published == {"frontend": ["80:3000", "127.0.0.1:3000:3000"]}
    assert services["worker"]["command"] == ["python", "-m", "rootcause.worker"]
    assert services["graph-seed"]["profiles"] == ["seed"]
    for name in ("api", "worker"):
        assert services[name]["environment"]["APP_ENV"] == "production"
        assert services[name]["env_file"] == ".env"


def test_deploy_workflow_uses_oidc_and_no_stored_aws_keys():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    wf = yaml.safe_load(text)
    assert list(wf[True]) == ["workflow_dispatch"]  # PyYAML reads the "on" key as True
    assert wf["permissions"] == {"id-token": "write", "contents": "read"}
    assert wf["jobs"]["deploy"]["if"] == "github.ref == 'refs/heads/main'"
    assert "role-to-assume" in text
    assert not re.search(r"aws-access-key-id|aws-secret-access-key|AWS_SECRET_ACCESS_KEY", text)


def test_deploys_wait_for_a_new_servers_first_boot():
    # Found by the 2026-11-29 rebuild test: a server Terraform just created needs
    # Session Manager and its first boot (Docker, Compose) before a deploy runs.
    ps1 = (ROOT / "scripts" / "aws" / "deploy.ps1").read_text(encoding="utf-8")
    assert ps1.index("Wait-SsmOnline") < ps1.index("Invoke-OnInstance")
    wf_text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert "describe-instance-information" in wf_text
    for text in (ps1, wf_text):
        assert "cloud-init status --wait" in text
        assert "docker compose version" in text

    # The workflow's Session Manager request must still be valid JSON.
    steps = yaml.safe_load(wf_text)["jobs"]["deploy"]["steps"]
    run = next(s["run"] for s in steps if s.get("name") == "Deploy on the server (Session Manager)")
    body = run.split("<<EOF\n", 1)[1].split("\nEOF", 1)[0]
    request = json.loads(re.sub(r"\$\{[^}]*\}|\$[A-Z_]+", "x", body))
    commands = request["Parameters"]["commands"]
    assert commands[0] == "set -e" and commands[1].startswith("cloud-init status --wait")


def test_terraform_state_and_values_are_gitignored_and_scripts_keep_lf():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in ("*.tfstate", "terraform.tfvars", "**/.terraform/"):
        assert pattern in gitignore
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh       text eol=lf" in attributes and "infra/server/**" in attributes
    assert (TF / ".terraform.lock.hcl").exists()


def test_aws_scripts_hide_native_errors_only_through_the_helper():
    # Windows PowerShell 5.1 turns `& exe 2>$null` into a fatal error under
    # $ErrorActionPreference = 'Stop'; Invoke-NativeQuiet is the one safe place.
    scripts = ROOT / "scripts" / "aws"
    common = (scripts / "_common.ps1").read_text(encoding="utf-8")
    helper = re.search(r"function Invoke-NativeQuiet \{.*?\n\}", common, re.S).group(0)
    assert "$ErrorActionPreference = 'Continue'" in helper
    for path in scripts.glob("*.ps1"):
        text = path.read_text(encoding="utf-8").replace(helper, "")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        # Single-quoted strings are shell commands sent to the server, not PowerShell.
        code = re.sub(r"'[^'\n]*'", "''", code)
        assert not re.search(r"2>\s*(\$null|&1)", code), path.name
        # 5.1 can also prefix text it pipes into a program with a byte-order
        # mark, which corrupts a password sent to `docker login --password-stdin`.
        assert not re.search(r"\$\w+\s*\|\s*(&|docker|aws)\b", code), path.name


# --- write_env.py: Parameter Store JSON -> the server's .env ---

@pytest.fixture()
def write_env():
    spec = importlib.util.spec_from_file_location("write_env", SERVER / "write_env.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(write_env, monkeypatch, tmp_path, params):
    out = tmp_path / ".env"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"Parameters": params})))
    monkeypatch.setattr("sys.argv", ["write_env.py", str(out), "rootcause"])
    return write_env.main(), out


REQUIRED = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "API_SECRET_KEY", "POSTGRES_PASSWORD"]


def test_write_env_writes_sorted_settings(write_env, monkeypatch, tmp_path):
    params = [{"Name": f"/rootcause/{n}", "Value": f"v-{n}"} for n in REQUIRED + ["NEO4J_URI"]]
    code, out = _run(write_env, monkeypatch, tmp_path, params)
    assert code == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines == sorted(f"{n}=v-{n}" for n in REQUIRED + ["NEO4J_URI"])


def test_write_env_fails_without_a_required_secret(write_env, monkeypatch, tmp_path, capsys):
    params = [{"Name": f"/rootcause/{n}", "Value": "v"} for n in REQUIRED if n != "COHERE_API_KEY"]
    code, out = _run(write_env, monkeypatch, tmp_path, params)
    assert code == 1 and not out.exists()
    assert "COHERE_API_KEY" in capsys.readouterr().err


def test_write_env_refuses_values_that_would_break_the_file(write_env, monkeypatch, tmp_path, capsys):
    params = [{"Name": f"/rootcause/{n}", "Value": "v"} for n in REQUIRED]
    params.append({"Name": "/rootcause/NEO4J_PASSWORD", "Value": "line1\nINJECTED=1"})
    code, out = _run(write_env, monkeypatch, tmp_path, params)
    assert code == 1 and not out.exists()
    err = capsys.readouterr().err
    assert "NEO4J_PASSWORD" in err and "line1" not in err  # never prints the value
