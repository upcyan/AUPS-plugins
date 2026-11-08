"""domainproxy 鉴权单元测试（cf_proxy HANDOFF §6 设计回归）。"""
import base64
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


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


def basic_header(user, password):
    raw = (user + ":" + password).encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.auth = _load("auth")

    def test_session_roundtrip(self):
        v = self.auth.encode_session("admin", "p@ss")
        self.assertNotRegex(v, r"[+/=]")
        self.assertEqual(self.auth.decode_session(v), ("admin", "p@ss"))

    def test_basic_rfc7617_utf8(self):
        # 非 ASCII 密码按 RFC 7617 UTF-8 解码比较（Latin1 直出会永假）
        h = basic_header("用户", "密码#中文")
        self.assertTrue(self.auth.check_basic(h, "用户", "密码#中文"))

    def test_basic_wrong_and_malformed(self):
        self.assertFalse(self.auth.check_basic(basic_header("admin", "nope"), "admin", "right"))
        self.assertFalse(self.auth.check_basic("Basic !!!not-base64!!!", "a", "b"))
        self.assertFalse(self.auth.check_basic("Bearer x", "a", "b"))
        self.assertFalse(self.auth.check_basic("", "a", "b"))
        self.assertFalse(self.auth.check_basic(basic_header("admin", ""), "admin", ""))  # 空凭据配置不算通过

    def test_check_pair_digest(self):
        self.assertTrue(self.auth.check_pair("a", "b", "a", "b"))
        self.assertFalse(self.auth.check_pair("a", "b", "a", "c"))
        self.assertFalse(self.auth.check_pair("a\n", "b", "a", "b"))

    def test_token_roundtrip(self):
        v = self.auth.encode_token("https://github.com")
        self.assertEqual(self.auth.decode_token(v), "https://github.com")
        self.assertIsNone(self.auth.decode_token(""))
        self.assertIsNone(self.auth.decode_token("!!!bad!!!"))

    def test_parse_cookies(self):
        self.assertEqual(self.auth.parse_cookies("a=1; proxy_auth=x; b=2"), {"a": "1", "proxy_auth": "x", "b": "2"})

    def test_authorized_via_session_and_basic(self):
        cfg = {"auth_user": "admin", "auth_pass": "secret"}
        h = {"cookie": self.auth.SESSION_COOKIE + "=" + self.auth.encode_session("admin", "secret")}
        self.assertTrue(self.auth.authorized(h, cfg))
        self.assertTrue(self.auth.authorized({"authorization": basic_header("admin", "secret")}, cfg))
        self.assertFalse(self.auth.authorized({}, cfg))
        self.assertFalse(self.auth.authorized({}, {"auth_user": "", "auth_pass": ""}))

    def test_subresource_fallback(self):
        f = self.auth.subresource_allowed
        self.assertTrue(f({"sec-fetch-site": "same-origin"}, "p.test"))
        self.assertTrue(f({"sec-fetch-site": "none", "referer": "https://p.test/a"}, "p.test"))
        self.assertTrue(f({"sec-fetch-site": "", "referer": "https://p.test/a"}, "p.test"))
        self.assertFalse(f({"sec-fetch-site": "cross-site", "referer": "https://p.test/a"}, "p.test"))
        self.assertFalse(f({"sec-fetch-site": "none", "referer": "https://evil.test/a"}, "p.test"))
        self.assertFalse(f({}, "p.test"))


if __name__ == "__main__":
    unittest.main()
