"""domainproxy HTML/CSS 改写单元测试（cf_proxy HANDOFF §5 坑位回归）。"""
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

CTX_PREFIX = {
    "base_origin": "https://github.com", "target_host": "github.com",
    "own_origin": "https://p.test", "prefix": "/p/", "clean": False,
    "js_rewrite": False, "allowed": {"github.com", "raw.githubusercontent.com"},
}
CTX_CLEAN = {**CTX_PREFIX, "clean": True}


def _load(name):
    mod_name = "review.modules.domainproxy." + name
    pkg = types.ModuleType("review.modules.domainproxy")
    pkg.__path__ = []
    sys.modules.setdefault("review", types.ModuleType("review"))
    sys.modules["review"].__path__ = []
    sys.modules.setdefault("review.modules", types.ModuleType("review.modules"))
    sys.modules["review.modules"].__path__ = []
    sys.modules["review.modules.domainproxy"] = pkg
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "plugins/domainproxy/module" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    setattr(pkg, name, module)
    spec.loader.exec_module(module)
    return module


class MapUrlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rw = _load("rewrite")

    def test_prefix_mode_same_site(self):
        self.assertEqual(
            self.rw.map_url("https://github.com/a/b", CTX_PREFIX),
            "https://p.test/p/https://github.com/a/b",
        )
        self.assertEqual(self.rw.map_url("/x/y", CTX_PREFIX), "https://p.test/p/https://github.com/x/y")

    def test_clean_mode_relative_and_home(self):
        self.assertEqual(self.rw.map_url("/a/b", CTX_CLEAN), "/a/b")
        # 站点主页链接（/）保持前缀形式（根路径是 usage 页）
        self.assertEqual(self.rw.map_url("/", CTX_CLEAN), "https://p.test/p/https://github.com/")

    def test_cross_site_allowed_and_external(self):
        self.assertEqual(
            self.rw.map_url("https://raw.githubusercontent.com/o/r/main/f", CTX_PREFIX),
            "https://p.test/p/https://raw.githubusercontent.com/o/r/main/f",
        )
        # 白名单外外链保持直连
        self.assertIsNone(self.rw.map_url("https://twitter.com/x", CTX_PREFIX))

    def test_skip_schemes_and_ws(self):
        for u in ("javascript:void(0)", "data:image/png;base64,xx", "mailto:a@b.c", "#frag", ""):
            self.assertIsNone(self.rw.map_url(u, CTX_PREFIX))
        self.assertEqual(self.rw.map_url("wss://github.com/ws", CTX_PREFIX), "https://p.test/p/https://github.com/ws")

    def test_protocol_relative(self):
        self.assertEqual(self.rw.map_url("//github.com/a", CTX_PREFIX), "https://p.test/p/https://github.com/a")


class HtmlRewriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rw = _load("rewrite")

    def rew(self, html, ctx=CTX_PREFIX):
        return self.rw.rewrite_html(html, ctx)

    def test_link_rewritten_and_injection_injected(self):
        out = self.rew("<html><head><title>t</title></head><body><a href='https://github.com/a'>x</a></body></html>")
        self.assertIn("https://p.test/p/https://github.com/a", out)
        self.assertLess(out.index("<script>"), out.index("<title>"))  # head 最前注入
        self.assertEqual(out.count("<script>"), 1)

    def test_hydration_guard_untouched(self):
        html = ('<body><div class="markdown-body"><a href="https://github.com/readme">r</a>'
                '<span data-testid="readme"><img src="/img/a.png"></span></div>'
                '<a href="/after">a</a></body>')
        out = self.rew(html, CTX_PREFIX)
        self.assertIn('<a href="https://github.com/readme">r</a>', out)   # 保护区属性零改写
        self.assertIn('src="/img/a.png"', out)
        self.assertIn('href="https://p.test/p/https://github.com/after"', out)  # 区外正常改写

    def test_guard_nested_depth(self):
        html = '<div class="markdown-body"><div><div><a href="https://github.com/deep">d</a></div></div></div><a href="/z">z</a>'
        out = self.rew(html, CTX_PREFIX)
        self.assertIn('href="https://github.com/deep"', out)
        self.assertIn('href="https://p.test/p/https://github.com/z"', out)

    def test_csp_meta_dropped_and_refresh_rewritten(self):
        html = ('<head><meta http-equiv="Content-Security-Policy" content="default-src \'self\'">'
                '<meta http-equiv="refresh" content="0; url=https://github.com/next"></head>')
        out = self.rew(html)
        self.assertNotIn("Content-Security-Policy", out)
        self.assertIn("https://p.test/p/https://github.com/next", out)

    def test_srcset_rewritten(self):
        out = self.rew('<img srcset="https://github.com/a.png 1x, https://raw.githubusercontent.com/b.png 2x">')
        self.assertIn("https://p.test/p/https://github.com/a.png 1x", out)
        self.assertIn("https://p.test/p/https://raw.githubusercontent.com/b.png 2x", out)

    def test_integrity_stripped_only_when_js_rewrite(self):
        html = '<script src="https://github.com/app.js" integrity="sha384-abc" crossorigin="anonymous"></script>'
        self.assertNotIn("integrity", self.rew(html, {**CTX_PREFIX, "js_rewrite": True}))
        self.assertIn("integrity", self.rew(html))  # JS 透传时 SRI 有效，保留

    def test_untouched_tag_preserves_entities(self):
        html = "<p title='a&amp;b'>文本 &lt;ok&gt; &copy;</p>"
        out = self.rew(html)
        self.assertIn("a&amp;b", out)
        self.assertIn("&lt;ok&gt;", out)
        self.assertIn("&copy;", out)

    def test_base_and_form(self):
        out = self.rew('<base href="https://github.com/x/"><form action="https://github.com/submit"></form>')
        self.assertIn('href="https://p.test/p/https://github.com/x/"', out)
        self.assertIn('action="https://p.test/p/https://github.com/submit"', out)

    def test_no_head_still_injects(self):
        out = self.rew("<b>hi</b>")
        self.assertTrue(out.startswith("<script>"))


class CssRewriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rw = _load("rewrite")

    def test_url_and_import(self):
        css = 'a{background:url(https://github.com/bg.png)} @import "https://raw.githubusercontent.com/x.css";'
        out = self.rw.rewrite_css(css, CTX_PREFIX)
        self.assertIn("url(https://p.test/p/https://github.com/bg.png)", out)
        self.assertIn('@import "https://p.test/p/https://raw.githubusercontent.com/x.css"', out)

    def test_quoted_and_relative(self):
        out = self.rw.rewrite_css("b{background:url('/rel.png')}", CTX_PREFIX)
        self.assertIn("url(https://p.test/p/https://github.com/rel.png)", out)


if __name__ == "__main__":
    unittest.main()
