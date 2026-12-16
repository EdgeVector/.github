#!/usr/bin/env python3
"""Build/check openapi.subset.json ($ref closure from LastDB OpenAPI snapshots)."""

from __future__ import annotations

import argparse, hashlib, json, os
from pathlib import Path

ROOT, PFX = Path(__file__).resolve().parent, "#/components/schemas/"
SUBSET = ROOT / "openapi.subset.json"
TREES = ROOT / "openapi.trees.json"
TREE_ROOTS = ("SignedInterfaceListEnvelope", "VersionedInterfaceListDoc", "AppReleaseStatement", "RegistryTarballMeta")
ROOTS = (("cloud", "PublishAppResponse"), ("cloud", "OwnerAppResponse"),
         ("cloud", "SignedInterfaceListEnvelope"), ("cloud", "VersionedInterfaceListDoc"),
         ("cloud", "VersionedInterfaceListEntry"), ("cloud", "RegistryTarballMeta"),
         ("owner", "AppPublishJson"))


def fail(m): raise SystemExit(f"lastdb_contract: {m}")
def dump(d): return json.dumps(d, sort_keys=True, separators=(",", ":")) + "\n"


def walk(s, bag, src, source):
    if not isinstance(s, dict): return
    if isinstance(s.get("$ref"), str) and s["$ref"].startswith(PFX):
        n = s["$ref"][len(PFX):]
        if (src, n) not in bag:
            if n not in source: fail(f"missing {src} schema {n}")
            bag[(src, n)] = source[n]; walk(source[n], bag, src, source)
        return
    for k, v in s.items():
        if k == "properties":
            for x in v.values(): walk(x, bag, src, source)
        elif k in ("items", "additionalProperties"): walk(v, bag, src, source)
        elif k in ("oneOf", "anyOf", "allOf"):
            for x in v: walk(x, bag, src, source)


def rebuild_trees(lastdb: Path):
    """The signed tree evolves independently of the older owner inspection API."""
    cp = lastdb / "contracts/snapshots/lastdb-cloud.openapi.json"
    cloud = json.loads(cp.read_text())
    commit = os.environ["LASTDB_COMMIT"]
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        fail("set LASTDB_COMMIT to the exact source revision")
    bag = {}
    for root in TREE_ROOTS:
        walk({"$ref": PFX + root}, bag, "cloud", cloud["components"]["schemas"])
    TREES.write_text(dump({"openapi": "3.1.0", "info": {
        "title": "Signed registry trees", "version": cloud["info"]["version"],
        "x-lastdb-commit": commit, "x-lastdb-cloud-openapi-sha256": hashlib.sha256(cp.read_bytes()).hexdigest(),
    }, "paths": {}, "components": {"schemas": {n: s for (_, n), s in bag.items()}}}))


def rebuild(lastdb: Path):
    cp = lastdb / "contracts/snapshots/lastdb-cloud.openapi.json"
    op = lastdb / "contracts/snapshots/lastdb-owner-api.openapi.json"
    cloud, owner = map(lambda p: json.loads(p.read_text()), (cp, op))
    bag = {}
    for src, root in ROOTS:
        walk({"$ref": PFX + root}, bag, src,
             cloud["components"]["schemas"] if src == "cloud" else owner["components"]["schemas"])
    schemas = {}
    for (_, n), s in bag.items():
        if n in schemas and schemas[n] != s: fail(f"collision {n}")
        schemas[n] = s
    head = (lastdb / ".git/HEAD").read_text().strip()
    commit = os.environ.get("LASTDB_COMMIT") or (
        (lastdb / ".git" / head.split()[1]).read_text().strip() if head.startswith("ref:") else head)
    SUBSET.write_text(dump({"openapi": "3.1.0", "info": {
        "title": "EdgeVector/.github lastdb contract subset",
        "version": str(cloud.get("info", {}).get("version") or ""), "x-lastdb-commit": commit,
        "x-lastdb-cloud-openapi-sha256": hashlib.sha256(cp.read_bytes()).hexdigest(),
        "x-lastdb-owner-openapi-sha256": hashlib.sha256(op.read_bytes()).hexdigest(),
    }, "paths": {}, "components": {"schemas": schemas}}))


def check():
    tree = json.loads(TREES.read_text())
    if TREES.read_text() != dump(tree) or not set(TREE_ROOTS) <= tree["components"]["schemas"].keys():
        fail("regenerate signed registry schemas with --from-trees")
    text, doc = SUBSET.read_text(), json.loads(SUBSET.read_text())
    schemas = (doc.get("components") or {}).get("schemas") or {}
    if m := [n for _, n in ROOTS if n not in schemas]: fail(f"missing {m}")
    if text != dump(doc): fail(f"{SUBSET.name} not canonical; use --from-lastdb")
    print(f"{SUBSET.name} ok ({len(schemas)} schemas)")


def smoke():
    import importlib.util, subprocess, sys
    root = ROOT.parent
    scripts = [root / d / f for d, f in (
        ("app-publish", "publish.py"), ("app-publish", "github_checks.py"),
        ("app-dependency", "fetch.py"), ("app-promote-stable", "registry_verify.py"),
        ("app-promote-stable", "qualify_env.py"), ("app-promote-stable", "promote.py"))]
    sys.path.insert(0, str(root))
    from lastdb_contract import SCHEMAS, decode
    assert "VersionedInterfaceListDoc" in SCHEMAS
    decode("PublishAppResponse", {"status": "listed"}, "smoke")
    subprocess.check_call([sys.executable, "-m", "pyflakes", str(ROOT / "__init__.py"),
                           str(Path(__file__)), *map(str, scripts),
                           str(root / "app-dependency" / "check_fixtures.py")])
    for path in (scripts[0], scripts[2], scripts[5]):
        subprocess.check_call([sys.executable, str(path), "--help"], stdout=subprocess.DEVNULL)
    for path in scripts:
        sys.path[:0] = [str(root), str(path.parent)]
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        print(f"imported {path.relative_to(root)}")
    subprocess.check_call([sys.executable, str(root / "app-dependency" / "check_fixtures.py")])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--from-lastdb", metavar="DIR")
    p.add_argument("--from-trees", metavar="DIR")
    p.add_argument("--check", action="store_true")
    p.add_argument("--smoke", action="store_true")
    a = p.parse_args()
    if a.from_trees: rebuild_trees(Path(a.from_trees).resolve())
    if a.from_lastdb: rebuild(Path(a.from_lastdb).resolve()); print(f"wrote {SUBSET.relative_to(ROOT.parent)}")
    if a.check: check()
    if a.smoke: smoke()
    if not (a.from_lastdb or a.from_trees or a.check or a.smoke): p.error("expected a generation or check option")
