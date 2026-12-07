#!/usr/bin/env python3
"""Mint GitHub App installation tokens and configure isolated EdgeVector Git smart HTTP auth."""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_ORG = "EdgeVector"
DEFAULT_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "edgevector-source-auth"
MAX_API_RESPONSE_BYTES = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Disallow HTTP redirects on authenticated GitHub App API requests."""

    def redirect_request(self, *args, **kwargs):
        return None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def normalize_pem(raw_pem: str) -> str:
    """Normalize a GitHub App PEM private key from secrets or environment variables."""
    text = raw_pem.strip().replace("\r\n", "\n").replace("\r", "\n")
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    if "-----BEGIN " not in text or "-----END " not in text:
        raise ValueError("GitHub App private key must be a valid PEM block")
    return text + "\n"


def build_app_jwt(app_id: str, private_key_pem: str, now: int | None = None) -> str:
    """Build and RS256-sign a short-lived GitHub App JWT using system OpenSSL."""
    issuer = app_id.strip()
    if not issuer or "\n" in issuer or "\r" in issuer:
        raise ValueError("GitHub App ID must be a non-empty single-line string")
    pem = normalize_pem(private_key_pem)
    issued = int(time.time()) if now is None else int(now)
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": issued - 60, "exp": issued + 480, "iss": issuer}
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    ).encode("ascii")

    with tempfile.TemporaryDirectory(prefix="ev-app-jwt-") as tmp_dir:
        os.chmod(tmp_dir, 0o700)
        key_path = Path(tmp_dir) / "app.pem"
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(pem)
        try:
            proc = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
                input=signing_input,
                capture_output=True,
                timeout=15,
            )
        except OSError as exc:
            raise RuntimeError(f"failed to invoke openssl for GitHub App JWT signing: {exc}") from None
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError("openssl failed to sign GitHub App JWT (verify app-private-key PEM)")
    return f"{signing_input.decode('ascii')}.{_b64url(proc.stdout)}"


def _github_app_request(
    url: str,
    jwt_token: str,
    method: str = "GET",
    body: dict | None = None,
) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {jwt_token}",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(MAX_API_RESPONSE_BYTES + 1)
            if len(raw) > MAX_API_RESPONSE_BYTES:
                raise RuntimeError("GitHub App API response exceeded size bound")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise RuntimeError("GitHub App API returned unexpected JSON payload")
            return parsed
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_raw = exc.read(4096)
            err_doc = json.loads(err_raw)
            if isinstance(err_doc, dict) and isinstance(err_doc.get("message"), str):
                detail = f": {err_doc['message']}"
        except (OSError, ValueError):
            pass
        raise RuntimeError(f"GitHub App API {method} {url} failed with HTTP {exc.code}{detail}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub App API {method} {url} failed: {exc.reason}") from None


def mint_installation_token(
    app_id: str,
    private_key_pem: str,
    org: str = DEFAULT_ORG,
    api_url: str | None = None,
) -> str:
    """Mint a read-only installation access token for the target organization."""
    base = (api_url or os.environ.get("GITHUB_API_URL") or DEFAULT_API_URL).strip().rstrip("/")
    target_org = org.strip() or DEFAULT_ORG
    jwt_token = build_app_jwt(app_id, private_key_pem)
    install_url = f"{base}/orgs/{urllib.parse.quote(target_org, safe='')}/installation"
    install_data = _github_app_request(install_url, jwt_token, method="GET")
    install_id = install_data.get("id")
    if not isinstance(install_id, int) or install_id <= 0:
        raise RuntimeError(
            f"GitHub App installation response for '{target_org}' did not include an installation id"
        )
    token_url = f"{base}/app/installations/{install_id}/access_tokens"
    token_data = _github_app_request(
        token_url,
        jwt_token,
        method="POST",
        body={"permissions": {"contents": "read"}},
    )
    token = token_data.get("token")
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError("GitHub App access_tokens response did not return a token")
    return token.strip()


def mask_github_secret(value: str) -> None:
    """Emit GitHub Actions log masking for dynamically minted or input tokens."""
    if os.environ.get("GITHUB_ACTIONS", "").strip().lower() != "true":
        return
    cleaned = value.strip()
    if cleaned and "\n" not in cleaned and "\r" not in cleaned:
        print(f"::add-mask::{cleaned}", flush=True)


def resolve_source_auth(
    app_id: str,
    app_private_key: str,
    source_token: str,
    fallback_token: str = "",
    org: str = DEFAULT_ORG,
    caller: str = "edgevector-source-auth",
) -> tuple[str, str]:
    """Resolve source clone credentials, preferring a GitHub App installation token."""
    cleaned_id = app_id.strip()
    cleaned_key = app_private_key.strip()
    if bool(cleaned_id) != bool(cleaned_key):
        raise ValueError(f"{caller}: app-id and app-private-key must both be non-empty")
    if cleaned_id and cleaned_key:
        token = mint_installation_token(cleaned_id, cleaned_key, org=org)
        mask_github_secret(token)
        return token, "github-app"
    cleaned_source = source_token.strip()
    if cleaned_source:
        mask_github_secret(cleaned_source)
        return cleaned_source, "source-token"
    cleaned_fallback = fallback_token.strip()
    if cleaned_fallback:
        mask_github_secret(cleaned_fallback)
        return cleaned_fallback, "github-token"
    return "", "none"


def write_edgevector_gitconfig(config_path: Path, token: str | None) -> Path:
    """Write an isolated 0600 Git config for zero-REST EdgeVector smart HTTP clones."""
    resolved = Path(config_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    lines = ["[credential]\n\thelper =\n"]
    cleaned = (token or "").strip()
    if cleaned:
        if "\n" in cleaned or "\r" in cleaned:
            raise ValueError("source token must be a single-line value")
        encoded = urllib.parse.quote(cleaned, safe="")
        lines.append(
            '[url "https://x-access-token:'
            + encoded
            + '@github.com/EdgeVector/"]\n'
            "\tinsteadOf = https://github.com/EdgeVector/\n"
        )
    if resolved.exists() or resolved.is_symlink():
        resolved.unlink()
    fd = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        handle.write("".join(lines))
    os.chmod(resolved, 0o600)
    return resolved


def _parse_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    raise SystemExit(f"edgevector-source-auth: {name} must be true or false")


def _write_kv_file(env_var: str, pairs: list[tuple[str, str]]) -> None:
    path = os.environ.get(env_var, "").strip()
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in pairs:
            if "\n" in value or "\r" in value:
                raise SystemExit(f"edgevector-source-auth: multiline value refused for {key}")
            handle.write(f"{key}={value}\n")


def _mode_setup() -> int:
    app_id = os.environ.get("EDGEVECTOR_APP_ID", "")
    app_key = os.environ.get("EDGEVECTOR_APP_PRIVATE_KEY", "")
    source_token = os.environ.get("EDGEVECTOR_SOURCE_TOKEN", "")
    org = os.environ.get("EDGEVECTOR_ORG", DEFAULT_ORG).strip() or DEFAULT_ORG
    required = _parse_bool("EDGEVECTOR_SOURCE_REQUIRED", True)
    raw_config = os.environ.get("EDGEVECTOR_SOURCE_CONFIG_PATH", "").strip()
    if not raw_config:
        base_tmp = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
        raw_config = str(base_tmp / "edgevector-source.gitconfig")
    config_path = Path(raw_config).resolve()

    try:
        token, auth_mode = resolve_source_auth(
            app_id=app_id,
            app_private_key=app_key,
            source_token=source_token,
            org=org,
            caller="edgevector-source-auth",
        )
        if required and not token:
            raise SystemExit(
                "edgevector-source-auth: missing source credentials; provide either "
                "(app-id + app-private-key) or source-token"
            )
        written = write_edgevector_gitconfig(config_path, token)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None

    _write_kv_file(
        "GITHUB_ENV",
        [
            ("GIT_CONFIG_GLOBAL", str(written)),
            ("GIT_CONFIG_NOSYSTEM", "1"),
        ],
    )
    _write_kv_file(
        "GITHUB_OUTPUT",
        [
            ("config_path", str(written)),
            ("auth_mode", auth_mode),
        ],
    )
    print(
        f"edgevector-source-auth: configured Git smart HTTP auth "
        f"(mode={auth_mode}, config={written}).",
        flush=True,
    )
    return 0


def _mode_token() -> int:
    app_id = os.environ.get("EDGEVECTOR_APP_ID", "")
    app_key = os.environ.get("EDGEVECTOR_APP_PRIVATE_KEY", "")
    org = os.environ.get("EDGEVECTOR_ORG", DEFAULT_ORG).strip() or DEFAULT_ORG
    if not app_id.strip() or not app_key.strip():
        raise SystemExit("edgevector-source-auth: EDGEVECTOR_APP_ID and EDGEVECTOR_APP_PRIVATE_KEY are required")
    try:
        token = mint_installation_token(app_id, app_key, org=org)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    print(token)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("setup", "token"), default="token")
    args = parser.parse_args()
    if args.mode == "setup":
        return _mode_setup()
    return _mode_token()


if __name__ == "__main__":
    raise SystemExit(main())
