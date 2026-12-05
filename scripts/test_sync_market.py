"""Unit tests for sync_market.py (no network required)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_market as sm


class TestSemverAndSelection(unittest.TestCase):
    def test_parse_semver_ordering(self):
        self.assertIsNone(sm.parse_semver("not-a-tag"))
        self.assertLess(sm.parse_semver("v1.0.0-pre.1"), sm.parse_semver("v1.0.0-pre.2"))
        self.assertLess(sm.parse_semver("v1.0.0-pre.9"), sm.parse_semver("v1.0.0"))
        self.assertLess(sm.parse_semver("v1.0.0"), sm.parse_semver("v1.1.0-pre.1"))

    def test_select_target_releases_picks_stable_and_newer_pre(self):
        rels = [
            {"tag": "v0.9.0", "draft": False},
            {"tag": "v1.0.0", "draft": False},
            {"tag": "v1.0.0-pre.2", "draft": False},  # older than v1.0.0, ignored
            {"tag": "v1.1.0-pre.1", "draft": False},
            {"tag": "v1.1.0-pre.2", "draft": False},
            {"tag": "v2.0.0", "draft": True},  # draft ignored
            {"tag": "bundles", "draft": False},  # non-semver ignored
        ]
        got = [r["tag"] for r in sm.select_target_releases(rels)]
        self.assertEqual(got, ["v1.0.0", "v1.1.0-pre.2"])

    def test_select_target_releases_only_prerelease(self):
        rels = [{"tag": "v0.1.0-pre.1"}, {"tag": "v0.1.0-pre.3"}]
        got = [r["tag"] for r in sm.select_target_releases(rels)]
        self.assertEqual(got, ["v0.1.0-pre.3"])

    def test_safe_build_env_strips_secrets(self):
        orig = os.environ.get("MARKET_SIGNING_KEY")
        os.environ["MARKET_SIGNING_KEY"] = "secret-test"
        try:
            env = sm.safe_build_env()
            self.assertNotIn("MARKET_SIGNING_KEY", env)
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertNotIn("GH_TOKEN", env)
        finally:
            if orig is None:
                os.environ.pop("MARKET_SIGNING_KEY", None)
            else:
                os.environ["MARKET_SIGNING_KEY"] = orig


class TestRewriteAndRender(unittest.TestCase):
    def test_rewrite_relative_urls_and_render_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = os.path.join(tmp, "packages", "example.hello")
            os.makedirs(pkg_dir)
            bundle_file = os.path.join(pkg_dir, "example.hello-1.0.0-linux-amd64.tar.gz")
            with open(bundle_file, "wb") as f:
                f.write(b"fake-tgz")
            index_path = os.path.join(tmp, "index.json")
            with open(index_path, "w", encoding="utf-8") as f:
                json.dump({
                    "apiVersion": "v1",
                    "releases": [{
                        "manifest": {"apiVersion": "v1", "id": "example.hello", "name": "Hello", "version": "1.0.0"},
                        "artifacts": [{"os": "linux", "arch": "amd64", "url": "packages/example.hello/example.hello-1.0.0-linux-amd64.tar.gz", "sha256": "0" * 64}],
                    }],
                    "packages": [{
                        "id": "hello",
                        "name": "Hello 示例插件",
                        "description": "demo",
                        "version": "1.0.0",
                        "plugins": [{"id": "example.hello", "version": "1.0.0"}],
                    }],
                }, f)

            n = sm.rewrite_and_upload_artifacts(index_path, tmp, "flybutter443/FlyButter-Market", "bundles", dry_run=True)
            self.assertEqual(n, 1)
            with open(index_path, encoding="utf-8") as f:
                idx = json.load(f)
            self.assertEqual(
                idx["releases"][0]["artifacts"][0]["url"],
                "https://github.com/flybutter443/FlyButter-Market/releases/download/bundles/example.hello-1.0.0-linux-amd64.tar.gz",
            )

            pub = os.path.join(tmp, "flybutter-oss.pub")
            with open(pub, "w", encoding="utf-8") as f:
                f.write("AAAA flybutter-oss\n")
            site = os.path.join(tmp, "site")
            sm.render_site(site, index_path, pub, {"syncedAt": "2026-12-05T10:00:00Z"}, {"topic": "flybutter-plugin"}, "flybutter443/FlyButter-Market")
            self.assertTrue(os.path.isfile(os.path.join(site, "index.json")))
            self.assertTrue(os.path.isfile(os.path.join(site, "flybutter-oss.pub")))
            self.assertTrue(os.path.isfile(os.path.join(site, ".nojekyll")))
            with open(os.path.join(site, "index.html"), encoding="utf-8") as f:
                html_text = f.read()
            self.assertIn("Hello 示例插件", html_text)
            self.assertIn("flybutter-plugin", html_text)
            self.assertIn("https://flybutter443.github.io/FlyButter-Market/index.json", html_text)


if __name__ == "__main__":
    unittest.main()
