#!/usr/bin/env python3
"""FlyButter Open-Source Plugin Market Sync Tool.

Discovers public GitHub repositories tagged with the configured topic
(default: "flybutter-plugin") under trustedOwners plus reviewed extraRepos,
builds their releases, signs bundles with the market's Ed25519 key via
`flybutter-center plugin-publish`, uploads immutable signed .tar.gz bundles
to the market repository's GitHub Release (`bundles`), updates
`catalog/index.json`, and renders the static GitHub Pages site (`site/`).

Standard library only (Python 3.9+).
"""
import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SEMVER_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
DEFAULT_ASSET_RELEASE = "bundles"


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_semver(tag):
    """Return a sortable key for vX.Y.Z(-pre), or None if not semver."""
    m = SEMVER_TAG_RE.match((tag or "").strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre = m.group(4)
    if not pre:
        return (major, minor, patch, 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (major, minor, patch, 0, parts)


def is_prerelease_tag(tag):
    m = SEMVER_TAG_RE.match((tag or "").strip())
    return bool(m and m.group(4))


def select_target_releases(releases):
    """Pick latest stable release and (if newer) latest prerelease.

    Each input item is a dict with keys: tag, notes, publishedAt, draft.
    Returns a list of 0..2 items ordered oldest-first so index stays clean.
    """
    best_stable = None
    best_pre = None
    for r in releases:
        if r.get("draft"):
            continue
        tag = (r.get("tag") or "").strip()
        key = parse_semver(tag)
        if key is None:
            continue
        if is_prerelease_tag(tag):
            if best_pre is None or key > best_pre[0]:
                best_pre = (key, r)
        else:
            if best_stable is None or key > best_stable[0]:
                best_stable = (key, r)
    out = []
    if best_stable is not None:
        out.append(best_stable[1])
    if best_pre is not None and (best_stable is None or best_pre[0] > best_stable[0]):
        out.append(best_pre[1])
    return out


def gh_request(url, token="", accept="application/vnd.github+json"):
    headers = {
        "Accept": accept,
        "User-Agent": "flybutter-market-sync/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = "Bearer " + token
    return urllib.request.Request(url, headers=headers)


def gh_json(path, token=""):
    url = path if path.startswith("https://") else ("https://api.github.com" + path)
    try:
        with urllib.request.urlopen(gh_request(url, token), timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError("GitHub API %s returned HTTP %d: %s" % (path, e.code, body))


def download_tarball(repo, ref, dest_dir, token=""):
    url = "https://api.github.com/repos/%s/tarball/%s" % (repo, urllib.parse.quote(ref, safe=""))
    os.makedirs(dest_dir, exist_ok=True)
    tgz = os.path.join(dest_dir, "src.tar.gz")
    req = gh_request(url, token)
    with urllib.request.urlopen(req, timeout=180) as resp, open(tgz, "wb") as f:
        shutil.copyfileobj(resp, f)
    out = os.path.join(dest_dir, "src")
    os.makedirs(out, exist_ok=True)
    with tarfile.open(tgz, "r:gz") as tf:
        for member in tf.getmembers():
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1]:
                continue
            rel = os.path.normpath(parts[1])
            if rel.startswith("..") or os.path.isabs(rel):
                continue
            target = os.path.join(out, rel)
            if member.isdir():
                os.makedirs(target, exist_ok=True)
            elif member.isfile():
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tf.extractfile(member) as src_f, open(target, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                os.chmod(target, member.mode & 0o777)
    os.remove(tgz)
    return out


def discover_repos(registry, token=""):
    topic = (registry.get("topic") or "flybutter-plugin").strip()
    seen = {}
    for owner in registry.get("trustedOwners") or []:
        q = urllib.parse.quote("user:%s topic:%s archived:false" % (owner, topic))
        data = gh_json("/search/repositories?q=%s&per_page=100" % q, token)
        for item in data.get("items") or []:
            if item.get("private") or item.get("archived"):
                continue
            full = item["full_name"]
            seen[full] = {
                "repo": full,
                "url": item.get("html_url") or ("https://github.com/" + full),
                "description": item.get("description") or "",
                "topics": item.get("topics") or [],
                "stars": item.get("stargazers_count") or 0,
                "source": "topic",
            }
    for full in registry.get("extraRepos") or []:
        if full in seen:
            continue
        item = gh_json("/repos/" + full, token)
        if item.get("private") or item.get("archived"):
            continue
        seen[full] = {
            "repo": item["full_name"],
            "url": item.get("html_url") or ("https://github.com/" + item["full_name"]),
            "description": item.get("description") or "",
            "topics": item.get("topics") or [],
            "stars": item.get("stargazers_count") or 0,
            "source": "registry",
        }
    return [seen[k] for k in sorted(seen.keys())]


def fetch_repo_releases(repo, token=""):
    rels = []
    try:
        items = gh_json("/repos/%s/releases?per_page=30" % repo, token)
        for it in items:
            rels.append({
                "tag": it.get("tag_name") or "",
                "notes": (it.get("body") or "")[:4000],
                "publishedAt": it.get("published_at") or it.get("created_at") or "",
                "draft": bool(it.get("draft")),
            })
    except RuntimeError:
        items = []
    if not select_target_releases(rels):
        tags = gh_json("/repos/%s/tags?per_page=30" % repo, token)
        for t in tags:
            rels.append({
                "tag": t.get("name") or "",
                "notes": "",
                "publishedAt": "",
                "draft": False,
            })
    return select_target_releases(rels)


def safe_build_env():
    """Subprocess environment for untrusted/plugin builds without signing secrets."""
    env = dict(os.environ)
    for k in list(env.keys()):
        if "SIGNING" in k.upper() or k in ("GH_TOKEN", "GITHUB_TOKEN"):
            env.pop(k, None)
    env.setdefault("CGO_ENABLED", "0")
    return env


def run_cmd(cmd, cwd=None, env=None):
    print("$ " + " ".join(cmd), flush=True)
    res = subprocess.run(cmd, cwd=cwd, env=env)
    if res.returncode != 0:
        raise RuntimeError("command failed (%d): %s" % (res.returncode, " ".join(cmd)))


def find_built_bundles(src_dir):
    """Return list of bundle directories under packages/*/manifest.json."""
    pkg_root = os.path.join(src_dir, "packages")
    if not os.path.isdir(pkg_root):
        return []
    out = []
    for name in sorted(os.listdir(pkg_root)):
        d = os.path.join(pkg_root, name)
        if os.path.isfile(os.path.join(d, "manifest.json")):
            out.append(d)
    return out


def publish_into_market(center_bin, market_dir, signing_key, signer, bundles, pkg_repo=None, pkg_version=None):
    cmd = [
        center_bin,
        "plugin-publish",
        "-market", market_dir,
        "-key", signing_key,
        "-signer", signer,
        "-os", "linux",
        "-arch", "amd64",
    ]
    if pkg_repo and pkg_version:
        cmd += ["-package-from", pkg_repo, "-package-version", pkg_version]
    cmd += bundles
    run_cmd(cmd)


def build_and_publish_repo(repo_info, rel, center_bin, market_dir, signing_key, signer, token=""):
    repo = repo_info["repo"]
    tag = rel["tag"]
    version = tag.lstrip("v")
    with tempfile.TemporaryDirectory(prefix="fb-market-build-") as work:
        src = download_tarball(repo, tag, work, token)
        env = safe_build_env()
        build_pkgs = os.path.join(src, "scripts", "build-packages.sh")
        build_single = os.path.join(src, "build.sh")
        bundles = []
        pkg_repo = None

        if os.path.isfile(build_pkgs):
            run_cmd(["sh", build_pkgs], cwd=src, env=env)
            bundles = find_built_bundles(src)
            if os.path.isfile(os.path.join(src, "flybutter-package.json")):
                pkg_repo = src
        elif os.path.isfile(build_single) and os.path.isfile(os.path.join(src, "manifest.json")):
            out_bundle = os.path.join(work, "bundle")
            run_cmd(["sh", build_single, out_bundle], cwd=src, env=env)
            bundles = [out_bundle]
        elif os.path.isfile(os.path.join(src, "manifest.json")) and os.path.isfile(os.path.join(src, "go.mod")):
            out_bundle = os.path.join(work, "bundle")
            os.makedirs(os.path.join(out_bundle, "bin"), exist_ok=True)
            build_env = dict(env, GOOS="linux", GOARCH="amd64", CGO_ENABLED="0")
            run_cmd(["go", "build", "-trimpath", "-ldflags=-s -w", "-o", os.path.join(out_bundle, "bin", "worker"), "."], cwd=src, env=build_env)
            shutil.copy2(os.path.join(src, "manifest.json"), os.path.join(out_bundle, "manifest.json"))
            if os.path.isdir(os.path.join(src, "ui")):
                shutil.copytree(os.path.join(src, "ui"), os.path.join(out_bundle, "ui"))
            bundles = [out_bundle]
        else:
            raise RuntimeError("%s@%s has neither scripts/build-packages.sh nor root manifest.json" % (repo, tag))

        if not bundles:
            raise RuntimeError("%s@%s produced no plugin bundles" % (repo, tag))

        publish_into_market(center_bin, market_dir, signing_key, signer, bundles, pkg_repo=pkg_repo, pkg_version=(version if pkg_repo else None))
        return collect_bundle_ids(bundles), pkg_repo is not None


def build_and_publish_builtin(spec, center_bin, market_dir, signing_key, signer, token="", local_repo=None):
    with tempfile.TemporaryDirectory(prefix="fb-market-builtin-") as work:
        if local_repo:
            src = os.path.join(work, "src")
            shutil.copytree(local_repo, src, ignore=shutil.ignore_patterns(".git", "web", "data", "updates"))
        else:
            src = download_tarball(spec["repo"], spec.get("ref") or "main", work, token)

        sub = os.path.join(src, spec["subdir"])
        build_sh = os.path.join(sub, "build.sh")
        if not os.path.isfile(build_sh):
            raise RuntimeError("builtin %s missing %s" % (spec["id"], build_sh))

        # Build into a synthetic package directory so it appears as a clean Package Card.
        pkg_dir = os.path.join(work, "pkg-wrapper")
        with open(os.path.join(sub, "manifest.json"), "r", encoding="utf-8") as f:
            mf = json.load(f)
        bundle_dir = os.path.join(pkg_dir, "packages", mf["id"])
        run_cmd(["sh", build_sh, bundle_dir], cwd=src, env=safe_build_env())

        pkg_meta = {
            "id": spec["id"],
            "name": spec["name"],
            "description": spec.get("description") or mf.get("description") or "",
            "icon": spec.get("icon") or "puzzle",
        }
        with open(os.path.join(pkg_dir, "flybutter-package.json"), "w", encoding="utf-8") as f:
            json.dump(pkg_meta, f, indent=2, ensure_ascii=False)

        version = spec.get("version") or mf["version"]
        publish_into_market(center_bin, market_dir, signing_key, signer, [bundle_dir], pkg_repo=pkg_dir, pkg_version=version)
        return [mf["id"] + "@" + mf["version"]]


def collect_bundle_ids(bundles):
    out = []
    for b in bundles:
        with open(os.path.join(b, "manifest.json"), "r", encoding="utf-8") as f:
            mf = json.load(f)
        out.append("%s@%s" % (mf["id"], mf["version"]))
    return out


def ensure_release_exists(market_repo, release_tag):
    res = subprocess.run(["gh", "release", "view", release_tag, "--repo", market_repo], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode == 0:
        return
    run_cmd([
        "gh", "release", "create", release_tag,
        "--repo", market_repo,
        "--title", "FlyButter Open-Source Plugin Bundles",
        "--notes", "Immutable Ed25519-signed plugin bundles indexed by FlyButter-Market.",
    ])


def rewrite_and_upload_artifacts(index_path, market_dir, market_repo, release_tag, dry_run=False):
    with open(index_path, "r", encoding="utf-8") as f:
        index = json.load(f)

    to_upload = []
    for rel in index.get("releases") or []:
        for art in rel.get("artifacts") or []:
            u = art.get("url") or ""
            if u.startswith("https://") or u.startswith("http://"):
                continue
            local_file = os.path.join(market_dir, *u.split("/"))
            if not os.path.isfile(local_file):
                raise RuntimeError("expected newly built artifact at %s" % local_file)
            asset_name = os.path.basename(local_file)
            to_upload.append((local_file, asset_name))
            art["url"] = "https://github.com/%s/releases/download/%s/%s" % (market_repo, release_tag, asset_name)

    if to_upload and not dry_run:
        ensure_release_exists(market_repo, release_tag)
        for local_file, asset_name in to_upload:
            print("Uploading %s to %s release %s..." % (asset_name, market_repo, release_tag), flush=True)
            run_cmd(["gh", "release", "upload", release_tag, local_file, "--repo", market_repo, "--clobber"])

    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return len(to_upload)


def enrich_package_notes(index_path, pkg_id, version, notes, published_at):
    with open(index_path, "r", encoding="utf-8") as f:
        index = json.load(f)
    changed = False
    for p in index.get("packages") or []:
        if p.get("id") == pkg_id and p.get("version") == version:
            if notes and not p.get("notes"):
                p["notes"] = notes
                changed = True
            if published_at and not p.get("publishedAt"):
                p["publishedAt"] = published_at
                changed = True
    if changed:
        with open(index_path, "w", encoding="utf-8") as f:
            json.dump(index, f, indent=2, ensure_ascii=False)
            f.write("\n")


def render_site(site_dir, index_path, pub_path, state, registry, market_repo):
    os.makedirs(site_dir, exist_ok=True)
    shutil.copy2(index_path, os.path.join(site_dir, "index.json"))
    shutil.copy2(pub_path, os.path.join(site_dir, os.path.basename(pub_path)))
    open(os.path.join(site_dir, ".nojekyll"), "w").close()

    with open(index_path, "r", encoding="utf-8") as f:
        index = json.load(f)
    with open(pub_path, "r", encoding="utf-8") as f:
        pub_line = f.read().strip()

    owner = market_repo.split("/")[0]
    repo_name = market_repo.split("/")[1]
    pages_url = "https://%s.github.io/%s/index.json" % (owner, repo_name)
    topic = registry.get("topic") or "flybutter-plugin"

    # Group packages by ID, pick highest semver for display.
    latest_pkgs = {}
    for p in index.get("packages") or []:
        pid = p["id"]
        k = parse_semver("v" + p["version"]) or (0, 0, 0, 0, ())
        if pid not in latest_pkgs or k > latest_pkgs[pid][0]:
            latest_pkgs[pid] = (k, p)

    cards_html = []
    for _, p in sorted(latest_pkgs.values(), key=lambda x: x[1]["id"]):
        plugs = ", ".join("%s@%s" % (pl["id"], pl["version"]) for pl in p.get("plugins") or [])
        cards_html.append(
            '<article class="card">'
            '<div class="head"><h3>%s</h3><span class="badge">v%s</span></div>'
            '<p class="desc">%s</p>'
            '<div class="meta">ID: <code>%s</code> · 插件: <code>%s</code></div>'
            "</article>"
            % (
                html.escape(p.get("name") or p["id"]),
                html.escape(p["version"]),
                html.escape(p.get("description") or ""),
                html.escape(p["id"]),
                html.escape(plugs),
            )
        )

    if not cards_html:
        cards_html.append('<p class="empty">暂无已收录插件包。</p>')

    doc = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>FlyButter Open-Source Plugin Market</title>
  <style>
    :root { color-scheme: light dark; --bg:#f8fafc; --card:#fff; --border:#e2e8f0; --fg:#0f172a; --muted:#64748b; --accent:#2563eb; }
    @media (prefers-color-scheme: dark) {
      :root { --bg:#0b1120; --card:#111827; --border:#1f2937; --fg:#f1f5f9; --muted:#94a3b8; --accent:#60a5fa; }
    }
    * { box-sizing: border-box; }
    body { margin:0; font-family: system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--fg); line-height:1.6; }
    main { max-width:920px; margin:0 auto; padding:40px 20px 64px; }
    h1 { margin:0 0 8px; font-size:28px; }
    .sub { color:var(--muted); margin:0 0 24px; }
    .box { background:var(--card); border:1px solid var(--border); border-radius:14px; padding:16px 20px; margin-bottom:24px; }
    pre { overflow:auto; background:rgba(148,163,184,.12); padding:12px; border-radius:10px; font-size:13px; margin:8px 0 0; }
    .grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(280px, 1fr)); gap:16px; }
    .card { background:var(--card); border:1px solid var(--border); border-radius:14px; padding:18px; }
    .head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
    .head h3 { margin:0; font-size:17px; }
    .badge { font-size:12px; padding:2px 8px; border-radius:999px; background:rgba(37,99,235,.14); color:var(--accent); font-weight:600; }
    .desc { font-size:14px; color:var(--muted); margin:10px 0 12px; }
    .meta { font-size:12px; color:var(--muted); word-break:break-all; }
    code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    a { color:var(--accent); text-decoration:none; }
    footer { margin-top:40px; font-size:13px; color:var(--muted); }
  </style>
</head>
<body>
  <main>
    <h1>FlyButter 开源插件市场</h1>
    <p class="sub">自动收录带有 GitHub Topic <code>%s</code> 的官方与已审核社区开源插件包，全部经过 Ed25519 签名校验。</p>
    <section class="box">
      <strong>在 FlyButter 中接入此市场</strong>
      <pre>PLUGIN_MARKET_URL=%s</pre>
      <div style="margin-top:10px;font-size:13px;color:var(--muted);">
        信任公钥（<a href="./flybutter-oss.pub">下载 flybutter-oss.pub</a>，FlyButter 开源版默认已内置）：
      </div>
      <pre>%s</pre>
    </section>
    <h2>已收录插件包（%d）</h2>
    <div class="grid">%s</div>
    <footer>
      最后同步：%s · <a href="./index.json">index.json</a> · <a href="https://github.com/%s">GitHub</a>
    </footer>
  </main>
</body>
</html>
""" % (
        html.escape(topic),
        html.escape(pages_url),
        html.escape(pub_line),
        len(latest_pkgs),
        "".join(cards_html),
        html.escape(state.get("syncedAt") or utc_now()),
        html.escape(market_repo),
    )
    with open(os.path.join(site_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(doc)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sync FlyButter open-source plugin market")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--center-bin", required=True, help="Path to flybutter-center binary")
    ap.add_argument("--signing-key", required=True, help="Path to Ed25519 PKCS#8 PEM private key")
    ap.add_argument("--signer", default="flybutter-oss", help="Signer name written into SIGNATURE")
    ap.add_argument("--market-repo", default="flybutter443/FlyButter-Market", help="owner/repo hosting Releases & Pages")
    ap.add_argument("--release-tag", default=DEFAULT_ASSET_RELEASE, help="GitHub Release tag for signed .tar.gz assets")
    ap.add_argument("--site-dir", default="site", help="Output directory for GitHub Pages static site")
    ap.add_argument("--local-flybutter", default="", help="Optional local FlyButter checkout (for offline/dry-run testing)")
    ap.add_argument("--skip-github", action="store_true", help="Skip GitHub repo discovery (test builtins only)")
    ap.add_argument("--dry-run", action="store_true", help="Do not upload assets to GitHub Releases")
    args = ap.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    with open(os.path.join(args.root, "registry.json"), "r", encoding="utf-8") as f:
        registry = json.load(f)
    catalog_dir = os.path.join(args.root, "catalog")
    index_path = os.path.join(catalog_dir, "index.json")
    state_path = os.path.join(catalog_dir, "state.json")
    pub_path = os.path.join(args.root, "trust", "flybutter-oss.pub")

    if os.path.isfile(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    else:
        state = {"repos": {}, "builtins": {}}
    state.setdefault("repos", {})
    state.setdefault("builtins", {})

    with tempfile.TemporaryDirectory(prefix="fb-market-work-") as work_market:
        if os.path.isfile(index_path):
            shutil.copy2(index_path, os.path.join(work_market, "index.json"))
        work_index = os.path.join(work_market, "index.json")

        # 1. Built-in example plugins (e.g. FlyButter/examples/hello-plugin)
        for spec in registry.get("builtins") or []:
            key = "%s@%s" % (spec["id"], spec["version"])
            with open(work_index, "r", encoding="utf-8") as f:
                cur_index = json.load(f)
            have_pkg = any(p.get("id") == spec["id"] and p.get("version") == spec["version"] for p in cur_index.get("packages") or [])
            if have_pkg and state["builtins"].get(key, {}).get("ok"):
                print("Builtin %s already published; skipping." % key, flush=True)
                continue
            print("Building builtin %s..." % key, flush=True)
            ids = build_and_publish_builtin(spec, args.center_bin, work_market, args.signing_key, args.signer, token=token, local_repo=args.local_flybutter or None)
            enrich_package_notes(work_index, spec["id"], spec["version"], spec.get("description") or "", utc_now())
            state["builtins"][key] = {"ok": True, "plugins": ids, "at": utc_now()}

        # 2. Topic-discovered & extraRepos plugin repositories
        if not args.skip_github:
            repos = discover_repos(registry, token=token)
            print("Discovered %d plugin repositories." % len(repos), flush=True)
            for repo_info in repos:
                repo = repo_info["repo"]
                try:
                    targets = fetch_repo_releases(repo, token=token)
                except Exception as e:
                    print("WARN: failed to fetch releases for %s: %s" % (repo, e), file=sys.stderr)
                    continue
                if not targets:
                    print("Repo %s has no vX.Y.Z release yet; skipping." % repo, flush=True)
                    continue
                repo_state = state["repos"].setdefault(repo, {"url": repo_info["url"], "releases": {}})
                repo_state["url"] = repo_info["url"]
                for rel in targets:
                    tag = rel["tag"]
                    if repo_state["releases"].get(tag, {}).get("ok"):
                        print("Repo %s@%s already published; skipping." % (repo, tag), flush=True)
                        continue
                    print("Building %s@%s..." % (repo, tag), flush=True)
                    try:
                        ids, has_pkg = build_and_publish_repo(repo_info, rel, args.center_bin, work_market, args.signing_key, args.signer, token=token)
                        if has_pkg:
                            # Enrich matching package version with GitHub release notes & timestamp.
                            ver = tag.lstrip("v")
                            with open(work_index, "r", encoding="utf-8") as f:
                                cur = json.load(f)
                            for p in cur.get("packages") or []:
                                if p.get("version") == ver and any(("%s@%s" % (pl["id"], pl["version"])) in ids for pl in p.get("plugins") or []):
                                    enrich_package_notes(work_index, p["id"], ver, rel.get("notes") or "", rel.get("publishedAt") or utc_now())
                        repo_state["releases"][tag] = {"ok": True, "plugins": ids, "at": utc_now()}
                    except Exception as e:
                        print("ERROR building %s@%s: %s" % (repo, tag, e), file=sys.stderr)
                        repo_state["releases"][tag] = {"ok": False, "error": str(e), "at": utc_now()}

        uploaded = rewrite_and_upload_artifacts(work_index, work_market, args.market_repo, args.release_tag, dry_run=args.dry_run)
        print("Processed %d new bundle artifact(s)." % uploaded, flush=True)

        shutil.copy2(work_index, index_path)
        state["syncedAt"] = utc_now()
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.write("\n")

    site_out = args.site_dir if os.path.isabs(args.site_dir) else os.path.join(args.root, args.site_dir)
    render_site(site_out, index_path, pub_path, state, registry, args.market_repo)
    print("Rendered static site to %s" % site_out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
