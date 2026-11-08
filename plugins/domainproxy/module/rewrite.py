"""HTML/CSS 改写与运行时注入脚本（cf_proxy HANDOFF §5 坑位经验的 Python 落地）。

- HTML 走 HTMLParser DOM 级改写（硬约束 5：禁止整页正则改 HTML）；未修改的标签原样输出
  get_starttag_text()，保留原有实体编码与格式
- 水合保护区（硬约束 2）：react-app/.markdown-body/[data-testid=readme|markdown-body]
  子树内属性零改写，深度计数排除 void 元素
- JS 正文恒不改写（硬约束 1），网络侧由注入脚本在运行时包装
- 干净路径模式：同站链接只写 pathname（SPA 兼容），站点主页链接（/）保持前缀形式
"""
import json
import re
import urllib.parse
from html import escape
from html.parser import HTMLParser

SKIP_PREFIXES = ("javascript:", "data:", "blob:", "mailto:", "tel:", "about:", "#")
HYDRATION_CLASS_TOKENS = ("markdown-body", "react-app")
HYDRATION_TESTIDS = ("readme", "markdown-body")
VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())

ATTR_TABLE = {
    "a": ("href",), "link": ("href",), "base": ("href",), "area": ("href",),
    "script": ("src",), "img": ("src", "srcset", "longdesc"), "source": ("src", "srcset"),
    "video": ("src", "poster"), "audio": ("src",), "track": ("src",), "iframe": ("src",),
    "embed": ("src",), "input": ("src", "formaction"), "form": ("action",),
    "button": ("formaction",), "object": ("data",), "use": ("href", "xlink:href"),
    "blockquote": ("cite",), "q": ("cite",), "del": ("cite",), "ins": ("cite",),
}

CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", re.IGNORECASE)
CSS_IMPORT_RE = re.compile(r"@import\s+(['\"])([^'\"]+)\1", re.IGNORECASE)
META_REFRESH_URL_RE = re.compile(r"([?&;]\s*url\s*=\s*)([^'\";\s]+)", re.IGNORECASE)


def map_url(url, ctx):
    """改写单个 URL；返回 None 表示保持原值。

    ctx: base_origin（目标站 origin）、target_host、own_origin、prefix（含首尾斜杠）、
    clean（干净路径模式）、allowed（允许域名集合）。
    """
    text = (url or "").strip()
    if not text or text.startswith(SKIP_PREFIXES):
        return None
    if text.startswith(("ws://", "wss://")):
        text = ("http://" if text.startswith("ws://") else "https://") + text[len("wss://") if text.startswith("wss://") else len("ws://"):]
    lower = text.lower()
    if not lower.startswith(("http://", "https://", "//", "/")):
        return None
    try:
        p = _split(text, ctx["base_origin"])
    except ValueError:
        return None
    host = (p.hostname or "").lower().rstrip(".")
    path_query = (p.path or "/") + (("?" + p.query) if p.query else "") + (p.fragment or "")
    if not host:
        return None
    target = ctx["target_host"]
    prefix_url = ctx["own_origin"] + ctx["prefix"]
    absolute = p.scheme + "://" + host + path_query
    if host == target:
        if ctx["clean"] and p.path not in ("", "/"):
            # 干净路径：同站链接只写 pathname+search（SPA location.pathname 路由必需）
            return path_query
        # 前缀模式，或干净模式的站点主页链接（/ 是代理输入页，保持前缀形式）
        return prefix_url + absolute
    if any(host == b or host.endswith("." + b) for b in ctx["allowed"]):
        # 跨站（其他允许域）：前缀形式（含 iframe 恒前缀语义）
        return prefix_url + absolute
    return None  # 白名单外外链：保持直连


def _split(url, base_origin):
    if url.startswith("//"):
        url = base_origin.split("://", 1)[0] + ":" + url
    elif url.startswith("/"):
        url = base_origin + url
    return urllib.parse.urlsplit(url)


def _rewrite_srcset(value, ctx):
    parts = []
    changed = False
    for cand in value.split(","):
        cand = cand.strip()
        if not cand:
            continue
        bits = cand.split()
        mapped = map_url(bits[0], ctx)
        if mapped:
            changed = True
            bits[0] = mapped
        parts.append(" ".join(bits))
    return ", ".join(parts) if changed else None


def _is_hydration_guard(tag, attrs):
    if tag == "react-app":
        return True
    kv = {k: (v or "") for k, v in attrs}
    classes = kv.get("class", "").split()
    if any(tok in HYDRATION_CLASS_TOKENS for tok in classes):
        return True
    if kv.get("data-testid") in HYDRATION_TESTIDS:
        return True
    return False


class ProxyHTMLRewriter(HTMLParser):
    """缓冲式 DOM 级改写器：属性表驱动 + 水合保护区 + head 注入。"""

    def __init__(self, ctx):
        super().__init__(convert_charrefs=False)
        self.ctx = ctx
        self.out = []
        self.guard_depth = 0
        self.injected = False

    # ---- 输出助手 ----
    def _emit_inject(self):
        if not self.injected:
            self.injected = True
            self.out.append("<script>" + build_inject(self.ctx) + "</script>")

    def _rebuild(self, tag, attrs, self_closing=False):
        parts = ["<" + tag]
        for k, v in attrs:
            if v is None:
                parts.append(" " + k)
            else:
                parts.append(" " + k + '="' + escape(v, quote=True) + '"')
        parts.append("/>" if self_closing else ">")
        return "".join(parts)

    # ---- 解析回调 ----
    def handle_starttag(self, tag, attrs):
        self._handle_start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._handle_start(tag, attrs, True)

    def _handle_start(self, tag, attrs, self_closing):
        if tag == "head":
            self.out.append(self.get_starttag_text() or "<head>")
            self._emit_inject()
            return
        if tag == "meta":
            kv = {k: (v or "") for k, v in attrs}
            equiv = kv.get("http-equiv", "").strip().lower()
            if equiv == "content-security-policy":
                return  # CSP meta 直接删除（HANDOFF §2 步骤 6）
            if equiv == "refresh" and self._meta_refresh(attrs):
                self.out.append(self._rebuild(tag, attrs))
                return
        if self.guard_depth:
            self.out.append(self.get_starttag_text() or "")
            if tag not in VOID_TAGS:
                self.guard_depth += 1
            return
        if _is_hydration_guard(tag, attrs):
            self.out.append(self.get_starttag_text() or "")
            if tag not in VOID_TAGS:
                self.guard_depth = 1
            return
        table = ATTR_TABLE.get(tag)
        if not table:
            self.out.append(self.get_starttag_text() or "")
            if not self_closing and tag not in VOID_TAGS:
                pass  # 非改写标签，深度由对应 endtag 维护（若处于保护区外无影响）
            return
        changed = False
        new_attrs = []
        js = self.ctx.get("js_rewrite")
        for k, v in attrs:
            lk = k.lower()
            if js and lk == "integrity" and tag in ("script", "link"):
                changed = True  # JS 正文改写开启时同步剥离 SRI（硬约束 1）
                continue
            if lk in table and v:
                mapped = _rewrite_srcset(v, self.ctx) if lk == "srcset" else map_url(v, self.ctx)
                if mapped is not None:
                    new_attrs.append((k, mapped))
                    changed = True
                    continue
            new_attrs.append((k, v))
        if changed:
            self.out.append(self._rebuild(tag, new_attrs, self_closing))
        else:
            self.out.append(self.get_starttag_text() or "")

    def _meta_refresh(self, attrs):
        kv = {k: (v or "") for k, v in attrs}
        content = kv.get("content", "")
        m = META_REFRESH_URL_RE.search(content)
        if not m:
            return False
        mapped = map_url(m.group(2), self.ctx)
        if mapped is None:
            return False
        new_content = content[: m.start()] + m.group(1) + mapped + content[m.end():]
        attrs[:] = [(k, new_content if k.lower() == "content" else v) for k, v in attrs]
        return True

    def handle_endtag(self, tag):
        if self.guard_depth and tag not in VOID_TAGS:
            self.guard_depth -= 1
        self.out.append("</" + tag + ">")

    def handle_data(self, data):
        self.out.append(data)

    def handle_entityref(self, name):
        self.out.append("&" + name + ";")

    def handle_charref(self, name):
        self.out.append("&#" + name + ";")

    def handle_comment(self, data):
        self.out.append("<!--" + data + "-->")

    def handle_decl(self, decl):
        self.out.append("<!" + decl + ">")

    def handle_pi(self, data):
        self.out.append("<?" + data + ">")

    def unknown_decl(self, data):
        self.out.append("<![" + data + "]>")

    def result(self):
        html = "".join(self.out)
        if not self.injected:
            html = "<script>" + build_inject(self.ctx) + "</script>" + html
        return html


def rewrite_html(text, ctx):
    """改写 HTML 文本。ctx 见 map_url，另需 js_rewrite/guard。"""
    parser = ProxyHTMLRewriter(ctx)
    try:
        parser.feed(text)
        parser.close()
        return parser.result()
    except Exception:
        # 解析失败宁可透传原文，也不返回半个页面
        return text


def rewrite_css(text, ctx):
    def sub_url(m):
        mapped = map_url(m.group(2).strip(), ctx)
        return "url(" + (mapped if mapped is not None else m.group(2)) + ")" if mapped is not None else m.group(0)

    def sub_import(m):
        mapped = map_url(m.group(2).strip(), ctx)
        return '@import "' + (mapped if mapped is not None else m.group(2)) + '"'

    text = CSS_URL_RE.sub(sub_url, text)
    text = CSS_IMPORT_RE.sub(sub_import, text)
    return text


_INJECT_TEMPLATE = """(function(){
var CFG=%s;
try{delete Navigator.prototype.serviceWorker}catch(e){}
try{if(Object.getOwnPropertyDescriptor(Navigator.prototype,'serviceWorker')){Object.defineProperty(Navigator.prototype,'serviceWorker',{get:function(){throw new Error('serviceWorker disabled')},configurable:false})}}catch(e){}
function raw(u){u=String(u);if(u.indexOf('ws://')===0)return 'http://'+u.slice(5);if(u.indexOf('wss://')===0)return 'https://'+u.slice(6);return u}
function inAllowed(h){h=h.toLowerCase();for(var i=0;i<CFG.allowed.length;i++){var b=CFG.allowed[i];if(h===b||h.slice(-(b.length+1))==='.'+b)return true}return false}
function fix(u){try{if(u==null)return u;u=raw(u);var s=String(u);if(!s||/^(javascript:|data:|blob:|mailto:|tel:|about:|#)/i.test(s))return s;var a=new URL(s,location.href);if(a.protocol!=='http:'&&a.protocol!=='https:')return s;if(a.host===location.host){if(CFG.mode==='clean'&&a.pathname&&a.pathname!=='/')return a.pathname+a.search+a.hash;return CFG.base+CFG.origin+a.pathname+a.search+a.hash}if(inAllowed(a.host))return CFG.base+a.href;return s}catch(e){return u}}
var ow=window.fetch;if(ow)window.fetch=function(u){var r=fix(u);arguments[0]=r;return ow.apply(window,arguments)};
var oo=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(m,u){arguments[1]=fix(u);return oo.apply(this,arguments)};
var osb=navigator.sendBeacon;if(osb)navigator.sendBeacon=function(u,d){return osb.call(navigator,fix(u),d)};
var oopen=window.open;if(oopen)window.open=function(u){arguments[0]=fix(u);return oopen.apply(window,arguments)};
var oes=window.EventSource;if(oes){window.EventSource=function(u,c){return new oes(fix(u),c)};window.EventSource.prototype=oes.prototype}
var owk=window.Worker;if(owk){window.Worker=function(u,c){return new owk(fix(u),c)};window.Worker.prototype=owk.prototype}
var ows=window.WebSocket;if(ows){window.WebSocket=function(u,p){return new ows(raw2ws(fix(u)),p)};window.WebSocket.prototype=ows.prototype;['CONNECTING','OPEN','CLOSING','CLOSED'].forEach(function(k){try{window.WebSocket[k]=ows[k]}catch(e){}})}
function raw2ws(u){if(typeof u==='string'){if(u.indexOf('http://')===0)return 'ws://'+u.slice(7);if(u.indexOf('https://')===0)return 'wss://'+u.slice(8)}return u}
if(CFG.mode==='clean'&&window.top===window){try{if(location.pathname.indexOf(CFG.base)===0){history.replaceState(null,'',location.pathname.slice(CFG.base.length)+location.search+location.hash)}}catch(e){}}
})();"""


def build_inject(ctx):
    cfg = {
        "base": ctx["prefix"],
        "mode": "clean" if ctx["clean"] else "prefix",
        "origin": ctx["base_origin"],
        "allowed": sorted(ctx["allowed"]),
    }
    return _INJECT_TEMPLATE % json.dumps(cfg, ensure_ascii=False)
