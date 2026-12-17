#!/usr/bin/env python3
"""Signed stable registry verification and dependency checks for app-promote-stable."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lastdb_contract import decode  # noqa: E402
from semver_range import semver_satisfies

CALLER = "app-promote-stable"
PROD_INDEX_URL = "https://lastdb-app-registry-prod-152335099025.s3.us-east-1.amazonaws.com/v1/lists"
PROD_REGISTRY_PUBLIC_KEY_B64 = "3xySKyIR6nD2GjBXq15Jp6UtkasK2+OAhCUEvBd60sw="
# The current LastDB reader pins a second production list key for rotation.
PROD_TREE_ROTATION_KEY_B64 = "Aq5Vuc7hp+XjgHxDxqaB2CpC72/8mclG90QrG9NUMkA="
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")


def load_shared_checks():
    helper_path = Path(__file__).resolve().parent.parent / "app-publish" / "github_checks.py"
    spec = importlib.util.spec_from_file_location("edgevector_app_github_checks", helper_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"{CALLER}: missing shared checks helper at {helper_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_registry_index_url(env_name: str, shared, api_version: int = 1) -> str:
    if env_name == "prod":
        if api_version >= 6:
            return "https://index.lastdb.com/lists/v3"
        return PROD_INDEX_URL
    if env_name == "dev":
        return shared.resolve_dev_url("registry_index", "LASTDB_REGISTRY_INDEX_URL", CALLER)
    raise SystemExit(f"{CALLER}: unsupported environment '{env_name}'")


def _resolve_registry_list_key(env_name: str, shared) -> bytes:
    if env_name == "prod":
        key_b64 = PROD_REGISTRY_PUBLIC_KEY_B64
    elif env_name == "dev":
        key_b64 = (
            os.environ.get("LASTDB_REGISTRY_LIST_KEY", "").strip()
            or shared.read_dev_env_field("registry_list_key", CALLER)
            or PROD_REGISTRY_PUBLIC_KEY_B64
        )
    else:
        raise SystemExit(f"{CALLER}: unsupported environment '{env_name}'")
    try:
        raw_key = base64.b64decode(key_b64, validate=True)
    except ValueError:
        raise SystemExit(f"{CALLER}: invalid base64 registry list public key for '{env_name}'") from None
    if len(raw_key) != 32:
        raise SystemExit(f"{CALLER}: registry list public key for '{env_name}' must be 32 bytes")
    return raw_key


def _verify_ed25519_signature(pub_raw: bytes, message: bytes, sig_bytes: bytes) -> None:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        _verify_ed25519_openssl(pub_raw, message, sig_bytes)
        return
    try:
        Ed25519PublicKey.from_public_bytes(pub_raw).verify(sig_bytes, message)
    except InvalidSignature:
        raise SystemExit(f"{CALLER}: releases.signed.json Ed25519 signature verification failed") from None


# macOS ships LibreSSL as /usr/bin/openssl, which has no `pkeyutl -rawin` and so cannot
# verify Ed25519. Prefer an OpenSSL 3 binary: an explicit OPENSSL, then Homebrew's
# openssl@3, then whatever `openssl` is on PATH.
OPENSSL_CANDIDATES = (
    "/opt/homebrew/opt/openssl@3/bin/openssl",
    "/usr/local/opt/openssl@3/bin/openssl",
)


def _openssl_binary() -> str:
    candidates = [os.environ.get("OPENSSL", ""), *OPENSSL_CANDIDATES, shutil.which("openssl") or ""]
    tried: list[str] = []
    for candidate in candidates:
        if not candidate or not os.access(candidate, os.X_OK):
            continue
        try:
            version = subprocess.run([candidate, "version"], stdin=subprocess.DEVNULL, capture_output=True,
                                     text=True, timeout=15).stdout.strip()
        except OSError:
            continue
        tried.append(f"{candidate} ({version or 'no version'})")
        if version.startswith("OpenSSL ") and not version.startswith(("OpenSSL 0.", "OpenSSL 1.")):
            return candidate
    found = "; ".join(tried) or "none"
    raise SystemExit(
        f"{CALLER}: Ed25519 verification needs Python `cryptography` or OpenSSL 3 (set OPENSSL); found: {found}"
    )


def _verify_ed25519_openssl(pub_raw: bytes, message: bytes, sig_bytes: bytes) -> None:
    openssl = _openssl_binary()
    spki_b64 = base64.b64encode(ED25519_SPKI_PREFIX + pub_raw).decode("ascii")
    pub_pem = f"-----BEGIN PUBLIC KEY-----\n{spki_b64}\n-----END PUBLIC KEY-----\n"
    with tempfile.TemporaryDirectory(prefix="ldb-sig-") as tmp_dir:
        tmp = Path(tmp_dir)
        pub_path = tmp / "pub.pem"
        msg_path = tmp / "digest.txt"
        sig_path = tmp / "sig.bin"
        pub_path.write_text(pub_pem, encoding="ascii")
        msg_path.write_bytes(message)
        sig_path.write_bytes(sig_bytes)
        try:
            proc = subprocess.run(
                [
                    openssl, "pkeyutl", "-verify", "-rawin", "-pubin",
                    "-inkey", str(pub_path),
                    "-in", str(msg_path),
                    "-sigfile", str(sig_path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except OSError as exc:
            raise SystemExit(f"{CALLER}: failed to invoke openssl for signature verification: {exc}") from None
        if proc.returncode != 0:
            detail = " ".join((proc.stdout + proc.stderr).split())[:300]
            raise SystemExit(
                f"{CALLER}: releases.signed.json Ed25519 signature verification failed ({openssl}: {detail})"
            )


def _signed_bytes(label: str, data: bytes) -> bytes:
    return label.encode("ascii") + b"\x00" + hashlib.sha256(data).digest()


def _verify_key(key: str, signature: str, data: bytes) -> None:
    raw = base64.b64decode(key, validate=True)
    sig = base64.b64decode(signature, validate=True)
    if len(raw) != 32 or len(sig) != 64:
        raise SystemExit(f"{CALLER}: invalid publisher key or signature length")
    _verify_ed25519_signature(raw, data, sig)


def _release(entry: dict, channel: str, api_version: int) -> dict:
    raw = base64.b64decode(entry["statement"], validate=True)
    statement = decode("AppReleaseStatement", json.loads(raw), CALLER, tree=True)
    if (statement["kind"] != "app.release" or statement["channel"] != channel
            or statement["api_version"] != api_version):
        raise SystemExit(f"{CALLER}: release does not belong to the requested list")
    signer = entry["publisher_key"]
    delegation = statement.get("publisher_delegation")
    if delegation is not None:
        delegate = delegation["delegate_key"]
        if delegate == signer or delegation.get("app_id") not in (None, statement["app_id"]):
            raise SystemExit(f"{CALLER}: invalid or incorrectly scoped publisher delegation")
        # The legacy delegation statement is a flat map of strings with fixed ASCII keys.
        grant = {"kind": "lastdb:app-publisher-delegation:v1", "publisher_key": signer, "delegate_key": delegate}
        if delegation.get("app_id") is not None:
            grant["app_id"] = statement["app_id"]
        canonical = json.dumps(grant, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        _verify_key(signer, delegation["root_sig"], canonical)
        signer = delegate
    _verify_key(signer, entry["publisher_sig"], _signed_bytes("app.release", raw))
    return {**statement, "status": entry["status"], "publisher_key": entry["publisher_key"]}


def _read_tree(doc: dict, channel: str, api_version: int) -> dict:
    if doc["kind"] != "registry.list" or doc["api_version"] != api_version:
        raise SystemExit(f"{CALLER}: signed tree kind or API differs from the requested list")
    generated = datetime.fromisoformat(doc["generated_at"].replace("Z", "+00:00"))
    expires = datetime.fromisoformat(doc["expires_at"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    if expires <= now or expires <= generated or generated > now + timedelta(minutes=5):
        raise SystemExit(f"{CALLER}: expired or incorrectly dated registry list")
    for group in ("apps", "releases"):
        doc[group] = [_release(entry, channel, api_version) for entry in doc.get(group, [])]
    return doc


def verify_signed_bundle(bundle: object, env_name: str, shared, channel: str = "stable", api_version: int = 1) -> dict:
    tree = api_version >= 6
    envelope = decode("SignedInterfaceListEnvelope", bundle, CALLER, tree=tree)
    try:
        raw_payload = base64.b64decode(envelope["payload"], validate=True)
    except ValueError:
        raise SystemExit(f"{CALLER}: releases.signed.json payload is invalid base64") from None
    digest_hex = hashlib.sha256(raw_payload).hexdigest()
    pub_raw = _resolve_registry_list_key(env_name, shared)
    sig_env = envelope["signature"]
    if tree and env_name == "prod" and sig_env["key_id"] != hashlib.sha256(pub_raw).hexdigest():
        pub_raw = base64.b64decode(PROD_TREE_ROTATION_KEY_B64, validate=True)
    expected_key_id = hashlib.sha256(pub_raw).hexdigest()
    if sig_env["alg"] != "ed25519":
        raise SystemExit(f"{CALLER}: unexpected releases.signed.json signature algorithm '{sig_env['alg']}'")
    if sig_env["payload_sha256"] != digest_hex:
        raise SystemExit(f"{CALLER}: releases.signed.json payload_sha256 digest mismatch")
    if sig_env["key_id"] != expected_key_id:
        raise SystemExit(f"{CALLER}: releases.signed.json key_id mismatch for '{env_name}'")
    try:
        sig_bytes = base64.b64decode(sig_env["sig"], validate=True)
    except ValueError:
        raise SystemExit(f"{CALLER}: releases.signed.json signature is invalid base64") from None
    if len(sig_bytes) != 64:
        raise SystemExit(f"{CALLER}: releases.signed.json signature must be 64 bytes")
    signed = _signed_bytes("registry.list", raw_payload) if tree else digest_hex.encode("ascii")
    _verify_ed25519_signature(pub_raw, signed, sig_bytes)
    try:
        payload_doc = json.loads(raw_payload)
    except ValueError:
        raise SystemExit(f"{CALLER}: releases.signed.json payload is not valid JSON") from None
    doc = decode("VersionedInterfaceListDoc", payload_doc, CALLER, tree=tree)
    if not tree and doc["list_version"] != 2:
        raise SystemExit(f"{CALLER}: releases.signed.json unexpected list_version '{doc['list_version']}'")
    if doc["channel"] != channel:
        raise SystemExit(f"{CALLER}: releases.signed.json unexpected channel '{doc['channel']}'")
    if doc.get("environment") != env_name:
        raise SystemExit(
            f"{CALLER}: releases.signed.json environment '{doc.get('environment')}' != '{env_name}'"
        )
    return _read_tree(doc, channel, api_version) if tree else doc


def fetch_signed_list(env_name: str, shared, channel: str = "stable", api_version: int = 1) -> dict:
    """Fetch <index>/<channel>/api/<api_version>/releases.signed.json and return its verified payload."""
    url = f"{resolve_registry_index_url(env_name, shared, api_version)}/{channel}/api/{api_version}/releases.signed.json"
    req = urllib.request.Request(url, headers={"User-Agent": f"edgevector-{CALLER}"}, method="GET")
    try:
        with urllib.request.build_opener(shared.NoRedirect).open(req, timeout=30) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise SystemExit(f"{CALLER}: {channel} releases bundle exceeded size bound")
            bundle = json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SystemExit(
                f"{CALLER}: {channel}/api/{api_version} catalogue not published (HTTP 404)"
            ) from None
        raise SystemExit(
            f"{CALLER}: failed to read {env_name} {channel}/api/{api_version} catalogue "
            f"(HTTP {exc.code})"
        ) from None
    except ValueError:
        raise SystemExit(f"{CALLER}: {channel} releases bundle is not valid JSON") from None
    doc = verify_signed_bundle(bundle, env_name, shared, channel, api_version)
    if doc.get("api_version") != api_version:
        raise SystemExit(
            f"{CALLER}: {channel}/api/{api_version} catalogue api_version "
            f"'{doc.get('api_version')}' does not match requested {api_version}"
        )
    return doc


def iter_listed_entries(doc: dict):
    # The CLI selects the current app first. Older versions can also satisfy
    # ranges, but a historical release must not shadow the active app.
    for entry in list(doc.get("apps") or []) + list(doc.get("releases") or []):
        if isinstance(entry, dict) and entry.get("status") == "listed":
            yield entry


def find_listed_sha(doc: dict, app_id: str, version: str | None = None) -> str | None:
    """Return the listed source commit for app_id (optionally pinned to version), else None."""
    for entry in iter_listed_entries(doc):
        if entry.get("app_id") != app_id:
            continue
        if version is not None and entry.get("app_version") != version:
            continue
        sha = entry.get("sha")
        if isinstance(sha, str) and len(sha) == 40 and all(c in "0123456789abcdef" for c in sha):
            return sha
    return None


def require_next_listing_sha(
    env_name: str,
    app_id: str,
    version: str,
    target_sha: str,
    app_api_version: int,
    shared,
) -> None:
    """Confirm the promote target is the signed next listing for this app API plane."""
    doc = fetch_signed_list(env_name, shared, channel="next", api_version=app_api_version)
    listed_sha = find_listed_sha(doc, app_id, version)
    if listed_sha is None:
        raise SystemExit(
            f"{CALLER}: '{app_id}' '{version}' is not listed on signed "
            f"'{env_name}' next/api/{app_api_version}"
        )
    if listed_sha != target_sha:
        raise SystemExit(
            f"{CALLER}: signed '{env_name}' next/api/{app_api_version} lists "
            f"'{app_id}' '{version}' at '{listed_sha}', not promote target '{target_sha}'"
        )


def require_stable_listing_sha(
    env_name: str, app_id: str, version: str, target_sha: str, app_api_version: int, shared
) -> None:
    """Confirm the active public listing after publish, never a historical release."""
    # The public index has a 30-second cache. Retry only a missing version
    # on a valid list. A failed signature or conflicting SHA fails immediately.
    candidate = os.environ.get("CANDIDATE_VERSION", "").strip()
    for attempt in range(3):
        doc = fetch_signed_list(env_name, shared, channel="stable", api_version=app_api_version)
        active = [row for row in doc["apps"] if row["app_id"] == app_id]
        if len(active) == 1 and active[0]["app_version"] == version:
            row = active[0]
            if (row["status"] == "listed" and row["sha"] == target_sha
                    and row["channel"] == "stable" and row["api_version"] == app_api_version
                    and (not candidate or row["lastdb_build"] == candidate)):
                return
            break
        if len(active) > 1 or attempt == 2:
            break
        time.sleep(32)
    raise SystemExit(
        f"{CALLER}: signed {env_name} stable/api/{app_api_version} did not confirm active "
        f"'{app_id}' '{version}' at '{target_sha}' after publication"
    )


def fetch_public_stable_versions(
    env_name: str, shared, api_version: int
) -> dict[str, list[str]]:
    doc = fetch_signed_list(env_name, shared, channel="stable", api_version=api_version)
    versions: dict[str, list[str]] = {}
    for entry in iter_listed_entries(doc):
        dep_id = entry.get("app_id")
        ver = entry.get("app_version")
        if isinstance(dep_id, str) and isinstance(ver, str):
            bucket = versions.setdefault(dep_id, [])
            if ver not in bucket:
                bucket.append(ver)
    return versions


def verify_stable_dependencies(
    env_name: str,
    app_id: str,
    version: str,
    deps: dict[str, str],
    shared,
    app_api_version: int,
) -> None:
    if not deps:
        return
    stable_versions = fetch_public_stable_versions(env_name, shared, app_api_version)
    missing: list[str] = []
    for dep_id, spec in sorted(deps.items()):
        available = stable_versions.get(dep_id, [])
        try:
            satisfied = any(semver_satisfies(ver, spec) for ver in available)
        except ValueError as exc:
            raise SystemExit(
                f"{CALLER}: invalid dependency range for '{dep_id}' ({spec!r}): {exc}"
            ) from None
        if not satisfied:
            avail_text = ", ".join(sorted(available)) if available else "none"
            missing.append(
                f"`{dep_id}` (`{spec}`; {env_name} stable/api/{app_api_version} has: {avail_text})"
            )
    if missing:
        detail = "; ".join(missing)
        shared.write_summary(
            f"### Blocked stable promotion for `{app_id}` `{version}`\n\n"
            f"Declared dependencies are not yet satisfied on `{env_name}` "
            f"`stable/api/{app_api_version}`: {detail}.\n"
            f"Promote the missing dependency app(s) to `{env_name}` `stable` first."
        )
        raise SystemExit(f"{CALLER}: dependencies not satisfied on {env_name} stable: {detail}")
