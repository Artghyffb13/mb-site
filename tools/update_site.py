#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Atualiza o clone estatico do site malwarebytes.com:
#   1. baixa a home, a pagina /pricing e todas as paginas internas linkadas por elas
#   2. reescreve assets e links internos para arquivos locais (nada de botao saindo pro site oficial)
#   3. zera todos os precos (dolar, real, euro, libra) e aponta botoes de plano para EXEs por plano
#   4. re-baixa o instalador oficial (MBSetup.exe) e reconstroi os EXEs self-extracting Standard/Plus/Total
# Roda local (Windows) ou no GitHub Actions (Ubuntu).

import argparse
import concurrent.futures
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
import zipfile

ROOT_HOST = "www.malwarebytes.com"
START = "https://www.malwarebytes.com/"
PRICING = "https://www.malwarebytes.com/pricing"
INSTALLER_URL = "https://downloads.malwarebytes.com/file/mbam"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
ASSET_EXT = (
    ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".woff", ".woff2",
    ".ttf", ".eot", ".ico", ".avif", ".json", ".pdf",
)
ALLOW_EXTRA_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}
MAX_ASSET_BYTES = 12 * 1024 * 1024
SKIP_LOCALE_PREFIXES = ("de", "es", "fr", "it", "ja", "nl", "pl", "pt", "ru")
PAGE_EXT = ("", ".html", ".htm")
IGNORE_PAGE_PREFIXES = (
    "/wp-content", "/wp-json", "/wp-includes", "/wp-admin", "/feed", "/xmlrpc", "/cdn-cgi",
    "/assets/", "/mwb-download", "/wp-login", "/comments/", "/_static",
)

URL_ATTR = re.compile(r'(?P<attr>\b(?:src|href|data-src|data-bg|poster|action)\s*=\s*(?P<q>["\'])(?P<url>[^"\']+?)(?P=q))', re.I)
SRCSET = re.compile(r'(?P<attr>\bsrcset|\bdata-srcset)\s*=\s*(?P<q>["\'])(?P<val>[^"\']+?)(?P=q)', re.I)
CSS_URL = re.compile(r'url\(\s*(?P<q>["\']?)(?P<url>[^"\')]+?)(?P=q)\s*\)', re.I)
HREF_ATTR = re.compile(r'(?P<attr>\bhref\s*=\s*(?P<q>["\'])(?P<url>[^"\']+?)(?P=q))', re.I)
ANCHOR_RE = re.compile(r'<a\b[^>]*>[\s\S]*?</a>', re.I)
WP_BUTTON_RE = re.compile(r'<a\b[^>]*wp-block-button__link[^>]*>[\s\S]*?</a>', re.I)
ANY_CHECKOUT_RE = re.compile(r'<a\b[^>]*>[\s\S]*?</a>', re.I)

PLANS = {
    "Standard": {
        "id": "standard",
        "file": "Malwarebytes-Standard-Setup.exe",
        "label": "Malwarebytes Standard",
        "desc": "Device security (antivirus + web protection)",
    },
    "Plus": {
        "id": "plus",
        "file": "Malwarebytes-Plus-Setup.exe",
        "label": "Malwarebytes Plus",
        "desc": "Device security + VPN",
    },
    "Total": {
        "id": "total",
        "file": "Malwarebytes-Total-Setup.exe",
        "label": "Malwarebytes Total",
        "desc": "Device security + VPN + Identity",
    },
}
OLD_ZIP_FILES = ("Malwarebytes-Standard.zip", "Malwarebytes-Plus.zip", "Malwarebytes-Total.zip")


def curl_bin():
    return shutil.which("curl") or ("curl.exe" if shutil.which("curl.exe") else "curl")


def write_text(path, text):
    # sempre LF no disco (evita diff gigante entre Windows e o runner Linux)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def run_curl(url, dest=None, timeout=60):
    cmd = [curl_bin(), "-sL", "--max-time", str(timeout), "--compressed", "-A", UA, url]
    if dest:
        cmd += ["-o", dest]
        r = subprocess.run(cmd, capture_output=True)
        return r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 0
    r = subprocess.run(cmd, capture_output=True)
    return r.stdout if r.returncode == 0 else b""


def fetch_text(url, timeout=45):
    return run_curl(url, timeout=timeout).decode("utf-8", "replace")


def combo_kind(html, base, url):
    try:
        p = urllib.parse.urlsplit(url)
        if ".js" in p.query.lower():
            return "js"
    except Exception:
        pass
    if html:
        for m in re.finditer(r'<script\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', html, re.I):
            if norm(base, m.group(1)) == url:
                return "js"
    return "css"


def combo_rel(url, kind):
    p = urllib.parse.urlsplit(url)
    host = p.netloc.replace(":", "_")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return "assets/" + host + "/_static/combo-" + digest + "." + kind


def asset_rel(url):
    p = urllib.parse.urlsplit(url)
    host = p.netloc.replace(":", "_")
    path = p.path or "/index.html"
    if path.endswith("/"):
        path += "index.html"
    path = urllib.parse.unquote(path).lstrip("/")
    path = re.sub(r'[<>:"|?*]', "_", path)
    q = ("__" + re.sub(r'\W+', "_", p.query)) if p.query else ""
    if q:
        root, ext = os.path.splitext(path)
        path = root + q + ext
    return "assets/" + host + "/" + path


def is_combo_url(url):
    try:
        p = urllib.parse.urlsplit(url)
    except Exception:
        return False
    host = p.netloc.lower()
    return (host == ROOT_HOST or host == "malwarebytes.com" or host.endswith(".malwarebytes.com")) \
        and p.path.rstrip("/") == "/_static" and bool(p.query)


def is_asset_url(url):
    try:
        p = urllib.parse.urlsplit(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = p.netloc.lower()
    path = p.path.lower()
    if host in ALLOW_EXTRA_HOSTS:
        return path.endswith((".css", ".woff", ".woff2", ".ttf", ".eot", ".css"))
    if host == ROOT_HOST or host == "malwarebytes.com" or host.endswith(".malwarebytes.com"):
        if path.startswith("/_static/"):
            return True
        return path.endswith(ASSET_EXT)
    return False


def page_key(url):
    p = urllib.parse.urlsplit(url)
    host = (p.netloc or ROOT_HOST).lower()
    if host in ("malwarebytes.com",):
        host = ROOT_HOST
    path = p.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    if path != "/":
        path = "/" + path.strip("/")
    return "https://" + host + path


def is_page_url(url):
    try:
        p = urllib.parse.urlsplit(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = p.netloc.lower()
    if host not in (ROOT_HOST, "malwarebytes.com"):
        return False
    path = p.path or "/"
    low = path.lower()
    for pref in IGNORE_PAGE_PREFIXES:
        if low.startswith(pref):
            return False
    last = low.rstrip("/").split("/")[-1]
    ext = os.path.splitext(last)[1] if "." in last else ""
    if ext and ext not in PAGE_EXT:
        return False
    if re.search(r'\.(?:php|xml|txt|json|js|css|png|jpe?g|svg|webp|gif|ico|pdf|zip|exe|mp4)$', low):
        return False
    first = path.strip("/").split("/")[0].lower() if path.strip("/") else ""
    if first in SKIP_LOCALE_PREFIXES:
        return False
    return True


def page_filename(url, used):
    p = urllib.parse.urlsplit(url)
    path = p.path or "/"
    if path in ("", "/"):
        base = "index"
    else:
        segs = [s for s in path.split("/") if s]
        slug = "-".join(segs)
        slug = re.sub(r'[^A-Za-z0-9._-]+', '-', slug).strip('-')
        if not slug:
            base = "index"
        else:
            if len(slug) > 90:
                slug = slug[:70] + "-" + hashlib.sha1(path.encode()).hexdigest()[:10]
            base = slug[:-5] if slug.lower().endswith(".html") else slug
    name = base + ".html"
    if name in used:
        n = 2
        while True:
            cand = "%s-%d.html" % (base, n)
            if cand not in used:
                name = cand
                break
            n += 1
    used.add(name)
    return name


def norm(base, u):
    u = u.strip().replace("&amp;", "&")
    if not u or u.startswith("data:") or u.startswith("#") or u.startswith("mailto:") or u.startswith("javascript:") or u.startswith("tel:"):
        return None
    try:
        return urllib.parse.urljoin(base, u)
    except Exception:
        return None


def collect_from_html(html, base):
    out = set()
    for m in URL_ATTR.finditer(html):
        u = norm(base, m.group("url"))
        if u:
            out.add(u)
    for m in SRCSET.finditer(html):
        for part in m.group("val").split(","):
            u = norm(base, part.strip().split(" ")[0])
            if u:
                out.add(u)
    for m in CSS_URL.finditer(html):
        u = norm(base, m.group("url"))
        if u:
            out.add(u)
    return out


def collect_from_css(css, base):
    out = set()
    for m in CSS_URL.finditer(css):
        u = norm(base, m.group("url"))
        if u:
            out.add(u)
    return out


def rewrite_assets(text, base, url_map):
    def repl_url(u):
        n = norm(base, u)
        if n and n in url_map:
            return url_map[n]
        return u

    def repl_attr(m):
        n = norm(base, m.group("url"))
        if n and n in url_map:
            return m.group("attr").split("=")[0] + "=" + m.group("q") + url_map[n] + m.group("q")
        return m.group(0)

    def repl_srcset(m):
        parts = []
        for part in m.group("val").split(","):
            toks = part.strip().split(" ")
            if toks:
                n = norm(base, toks[0])
                if n and n in url_map:
                    toks[0] = url_map[n]
            parts.append(" ".join(toks))
        return m.group("attr") + "=" + m.group("q") + ", ".join(parts) + m.group("q")

    text = URL_ATTR.sub(repl_attr, text)
    text = SRCSET.sub(repl_srcset, text)
    text = CSS_URL.sub(lambda m: "url(" + m.group("q") + repl_url(m.group("url")) + m.group("q") + ")", text)
    return text


def rewrite_links(text, base, page_map, fallback="pricing.html"):
    def repl(m):
        raw = m.group("url").strip()
        if not raw or raw.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            return m.group(0)
        if raw.startswith("assets/") or raw.startswith("downloads/"):
            return m.group(0)
        n = norm(base, raw)
        if not n:
            return m.group(0)
        try:
            p = urllib.parse.urlsplit(n)
        except Exception:
            return m.group(0)
        if p.scheme not in ("http", "https"):
            return m.group(0)
        host = p.netloc.lower()
        if host in (ROOT_HOST, "malwarebytes.com"):
            target = page_map.get(page_key(n), fallback)
            frag = ("#" + p.fragment) if p.fragment else ""
            return m.group("attr").split("=")[0] + "=" + m.group("q") + target + frag + m.group("q")
        if host.endswith(".malwarebytes.com") or host.startswith("malwarebytes."):
            return m.group("attr").split("=")[0] + "=" + m.group("q") + fallback + m.group("q")
        if host in ("www.threatdown.com", "threatdown.com"):
            teams = page_map.get("https://www.malwarebytes.com/teams") or page_map.get("https://www.malwarebytes.com/small-business") or fallback
            return m.group("attr").split("=")[0] + "=" + m.group("q") + teams + m.group("q")
        return m.group(0)

    text = HREF_ATTR.sub(repl, text)
    return text


def choose_plan(text):
    t = (text or "").lower()
    m = re.search(r'data-product_name="([^"]+)"', text or "", re.I)
    if m:
        p = m.group(1).lower()
        if p.startswith("standard"):
            return "Standard"
        if p.startswith("plus"):
            return "Plus"
        if p.startswith(("total", "ultimate", "team")):
            return "Total"
    if "ultimate" in t or "total" in t or "team" in t:
        return "Total"
    if "plus" in t or "bundle" in t:
        return "Plus"
    if "standard" in t or "premium" in t:
        return "Standard"
    return "Total"


def zero_prices(html):
    # placeholders dinamicos
    html = re.sub(r'\[\s*(?:List|Purchase|Regular|Sale)\s*Price\s*\]', '$0.00', html, flags=re.I)
    html = re.sub(r'\[\s*(?:Preço|Preco)\s+(?:de\s+lista|normal|de\s+venda)\s*\]', 'R$ 0,00', html, flags=re.I)
    # valores de seguro/estatisticas (1 million, 2 bilhoes, 8.8B...) nao sao preco: preserva
    mag = re.compile(r'\s*(?:million|billion|trillion|milh|bilh|mi\b|bi\b|[MBK]\b)', re.I)
    currency = re.compile(r'(?:US\$|R\$|€|£|\$)\s*\d[\d.,]*')

    def repl(m):
        after = m.string[m.end():m.end() + 18]
        if mag.match(after):
            return m.group(0)
        s = m.group(0)
        if s.startswith('R$'):
            return 'R$ 0,00'
        if s.startswith('US$'):
            return 'US$ 0.00'
        if s.startswith('€'):
            return '€ 0,00'
        if s.startswith('£'):
            return '£ 0.00'
        return '$0.00'

    html = currency.sub(repl, html)
    # selos de desconto
    html = re.sub(r'\b50%\s*OFF\b', 'FREE', html, flags=re.I)
    html = re.sub(r'\b50%\s*(?:DE\s+)?DESCONTO\b', 'GRÁTIS', html, flags=re.I)
    html = re.sub(r'\bSAVE\s+50%', 'FREE', html, flags=re.I)
    return html


def plan_download_anchor(plan, cls_s, style_s, original_text=""):
    meta = PLANS[plan]
    return (
        '<a class="%s"%s href="downloads/%s" download data-plan="%s"><strong>Download %s</strong></a>'
        % (cls_s, style_s, meta["file"], meta["id"], plan)
    )


PRICE_SPAN_RE = re.compile(
    r'(<span\b[^>]*class="[^"]*mwb-product-info-product-price[^"]*"[^>]*>)(.*?)(</span>)',
    re.S | re.I,
)
PRICE_BLOCK_RE = re.compile(r'<(p|h[1-6]|li|td)\b([^>]*)>(.*?)</\1>', re.S | re.I)
ZERO_STRIKE_BLOCK_RE = re.compile(
    r'<(p|h[1-6])\b[^>]*>(?:(?!</\1>).)*?<s>\s*R\$ 0,00[^<]*</s>(?:(?!</\1>).)*?</\1>',
    re.S | re.I,
)
OFF_BADGE = '<span class="mb-off-badge">100% OFF!</span>'
FREE_OFFER_CSS = (
    '<style id="mb-free-offer-style">'
    '.mwb-product-info-product-price{display:inline!important}'
    '.mb-off-badge{display:inline-block;margin-left:8px;padding:2px 8px;border-radius:999px;'
    'background:#00b67a;color:#fff;font-size:12px;font-weight:700;line-height:1.5;'
    'vertical-align:middle;white-space:nowrap;letter-spacing:.02em}'
    '</style>'
)


def apply_free_offer(html):
    # o bundle de pricing busca /wp-json/... (nao existe no mirror), esvazia os precos e o CSS
    # deixa os spans com display:none; sem o bundle o HTML estatico em reais fica visivel
    html = re.sub(r'<script\b[^>]*mwb-product-info-display[^>]*>\s*</script>', '', html, flags=re.I)

    def repl_span(m):
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        vis = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', inner)).strip()
        if vis in ('', '.', '-', '\u2014'):
            inner = 'R$ 0,00'
        else:
            inner = inner.replace('US$ 0.00', 'R$ 0,00').replace('$0.00', 'R$ 0,00')
            inner = re.sub(r'>\s*\.\s*<', '>R$ 0,00<', inner)
        return open_tag + inner + close_tag

    html = PRICE_SPAN_RE.sub(repl_span, html)
    # todo preco zerado passa a ser exibido em reais
    html = html.replace('US$ 0.00', 'R$ 0,00').replace('$0.00', 'R$ 0,00')
    # preco "de lista" riscado (R$ 0,00) e redundante: sai o bloco inteiro
    html = ZERO_STRIKE_BLOCK_RE.sub('', html)
    # Kadence usa line-height:0.1 nesses blocos de preco/descricao; em bloco multi-linha o
    # texto colapsa um em cima do outro
    html = re.sub(r'line-height:\s*0\.1(?![0-9])', 'line-height:1.2', html)

    def repl_block(m):
        tag, attrs, inner = m.group(1), m.group(2), m.group(3)
        if 'R$ 0,00' not in inner or 'mb-off-badge' in inner:
            return m.group(0)
        if re.search(r'<(?:s|del)\b', inner, re.I):
            return m.group(0)
        return '<%s%s>%s%s</%s>' % (tag, attrs, inner, OFF_BADGE, tag)

    html = PRICE_BLOCK_RE.sub(repl_block, html)

    if 'mb-free-offer-style' not in html:
        if '</head>' in html:
            html = html.replace('</head>', FREE_OFFER_CSS + '\n</head>', 1)
        else:
            html = FREE_OFFER_CSS + html
    return html


def transform_html(html):
    html = zero_prices(html)
    html = apply_free_offer(html)

    # 1. botoes de compra (wp-block-button__link) que contenham checkout -> EXE do plano
    def repl_wp_btn(m):
        full = m.group(0)
        if ("mwb-product-info-checkout-link" not in full
                and "data-checkout_url" not in full
                and "store.malwarebytes.com" not in full):
            return full
        plan = choose_plan(full)
        open_tag = re.match(r'<a\b[^>]*>', full).group(0)
        cm = re.search(r'class="([^"]*)"', open_tag)
        sm = re.search(r'style="([^"]*)"', open_tag)
        cls_s = cm.group(1) if cm else "wp-block-button__link"
        style_s = (' style="%s"' % sm.group(1)) if sm else ""
        return plan_download_anchor(plan, cls_s, style_s)

    html = WP_BUTTON_RE.sub(repl_wp_btn, html)

    # 2. qualquer outro <a> de checkout (store.malwarebytes.com / data-checkout_url)
    def repl_any_checkout(m):
        full = m.group(0)
        if "data-checkout_url" not in full and "store.malwarebytes.com" not in full:
            return full
        plan = choose_plan(full)
        open_tag = re.match(r'<a\b[^>]*>', full).group(0)
        cm = re.search(r'class="([^"]*)"', open_tag)
        sm = re.search(r'style="([^"]*)"', open_tag)
        cls_s = cm.group(1) if cm else "wp-block-button__link"
        style_s = (' style="%s"' % sm.group(1)) if sm else ""
        return plan_download_anchor(plan, cls_s, style_s)

    html = ANY_CHECKOUT_RE.sub(repl_any_checkout, html)

    # 3. CTAs de download/free -> EXE do Total
    total_file = PLANS["Total"]["file"]

    def fix_cta(m):
        tag = m.group(0)
        hm = re.search(r'\bhref="([^"]*)"', tag)
        if not hm:
            return tag
        href = hm.group(1).lower()
        if any(k in href for k in ("getprotection", "mwb-download", "thankyou")):
            tag2 = re.sub(r'\bhref="[^"]*"', 'href="downloads/%s" download' % total_file, tag, count=1)
            return tag2
        return tag

    html = re.sub(r'<a\b[^>]*>', fix_cta, html)

    # 4. neutraliza spans de checkout orfaos (sem <a> em volta)
    html = re.sub(r'class="[^"]*mwb-product-info-checkout-link[^"]*"', 'class="mwb-plan-offer"', html)
    html = re.sub(r'\sdata-checkout_url="[^"]*"', '', html)

    # 5. noindex
    inject = '<meta name="robots" content="noindex,nofollow,noarchive,nosnippet">'
    if 'name="robots"' not in html:
        if "</head>" in html:
            html = html.replace("</head>", inject + "\n</head>", 1)
        else:
            html = inject + html
    return html


def mirror_site(base: str) -> dict:
    t0 = time.time()
    home = fetch_text(START)
    if len(home) < 200000:
        raise RuntimeError("homepage veio vazia/curta (%d bytes) - abortando" % len(home))
    pricing = fetch_text(PRICING)
    if len(pricing) < 100000:
        raise RuntimeError("pricing veio vazia/curta (%d bytes) - abortando" % len(pricing))
    print("home len", len(home), "pricing len", len(pricing))

    # candidatos a pagina: home + pricing + todos os links internos de navegacao deles
    seed_pages = {
        page_key(START): {"url": START, "html": home},
        page_key(PRICING): {"url": PRICING, "html": pricing},
    }
    candidates = {}
    candidates[page_key(START)] = START
    candidates[page_key(PRICING)] = PRICING
    for base_url, html in ((START, home), (PRICING, pricing)):
        for m in HREF_ATTR.finditer(html):
            u = norm(base_url, m.group("url"))
            if u and is_page_url(u):
                k = page_key(u)
                if k not in candidates:
                    # preserva barra final para resolucao relativa correta
                    candidates[k] = u

    to_fetch = [u for k, u in candidates.items() if k not in seed_pages]
    # limite de seguranca
    if len(to_fetch) > 120:
        to_fetch = to_fetch[:120]
        keep_keys = set(seed_pages.keys()) | {page_key(u) for u in to_fetch}
        candidates = {k: v for k, v in candidates.items() if k in keep_keys}

    fetched = dict(seed_pages)
    errors = []
    if to_fetch:
        def get_page(u):
            txt = fetch_text(u)
            return u, txt

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for u, txt in ex.map(get_page, to_fetch):
                if len(txt) < 2000:
                    errors.append("page " + u)
                    continue
                fetched[page_key(u)] = {"url": u, "html": txt}
    print("pages fetched", len(fetched), "errors", len(errors))

    # nomes locais das paginas (todas na raiz do site)
    used_names = {"robots.txt", "version.json"}
    page_map = {}
    for k in sorted(fetched.keys()):
        if k == page_key(START):
            page_map[k] = "index.html"
            used_names.add("index.html")
        elif k == page_key(PRICING):
            page_map[k] = "pricing.html"
            used_names.add("pricing.html")
        else:
            page_map[k] = page_filename(fetched[k]["url"], used_names)

    # coleta assets de todas as paginas
    asset_map = {}
    for k, info in fetched.items():
        for u in collect_from_html(info["html"], info["url"]):
            if is_asset_url(u):
                if is_combo_url(u):
                    asset_map[u] = combo_rel(u, combo_kind(info["html"], info["url"], u))
                else:
                    asset_map[u] = asset_rel(u)
    print("assets iniciais", len(asset_map))

    seen = set()
    todo = list(asset_map.keys())
    hash_first = {}

    def dl_asset(u):
        rel = asset_map[u]
        dest = os.path.join(base, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        cmd = [curl_bin(), "-sL", "--max-time", "60", "--compressed", "-A", UA,
               "--max-filesize", str(MAX_ASSET_BYTES), u, "-o", dest]
        r = subprocess.run(cmd, capture_output=True)
        ok = (r.returncode == 0 and os.path.exists(dest) and 0 < os.path.getsize(dest) <= MAX_ASSET_BYTES)
        if not ok and os.path.exists(dest):
            try:
                os.remove(dest)
            except Exception:
                pass
        return u, ok, dest, rel

    while todo:
        batch = [u for u in todo if u not in seen]
        todo = []
        seen.update(batch)
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            for u, ok, dest, rel in ex.map(dl_asset, batch):
                if not ok:
                    asset_map.pop(u, None)
                    errors.append("asset " + u)
                    continue
                low = rel.lower()
                is_css = low.split("?")[0].endswith(".css")
                is_code = is_css or low.split("?")[0].endswith((".js", ".mjs"))
                if not is_code:
                    try:
                        h = sha256(dest)
                    except Exception:
                        h = None
                    if h and h in hash_first and os.path.exists(os.path.join(base, hash_first[h].replace("/", os.sep))):
                        try:
                            os.remove(dest)
                        except Exception:
                            pass
                        asset_map[u] = hash_first[h]
                        continue
                    if h:
                        hash_first[h] = rel
                if is_css:
                    try:
                        css = open(dest, "r", encoding="utf-8", errors="replace").read()
                    except Exception:
                        css = ""
                    for nu in collect_from_css(css, u):
                        if is_asset_url(nu) and nu not in asset_map:
                            asset_map[nu] = asset_rel(nu)
                            todo.append(nu)
        print("batch", len(batch), "queue", len(todo), "assets", len(asset_map), "err", len(errors))

    # reescreve CSS baixado
    for u, rel in asset_map.items():
        if not u.lower().split("?")[0].endswith(".css"):
            continue
        dest = os.path.join(base, rel.replace("/", os.sep))
        try:
            css = open(dest, "r", encoding="utf-8", errors="replace").read()
            css2 = rewrite_assets(css, u, asset_map)
            write_text(dest, css2)
        except Exception:
            pass

    # reescreve e grava cada pagina
    for k, info in fetched.items():
        html = rewrite_assets(info["html"], info["url"], asset_map)
        html = transform_html(html)
        html = rewrite_links(html, info["url"], page_map)
        fname = page_map[k]
        write_text(os.path.join(base, fname), html)

    # remove paginas antigas que nao existem mais
    keep_pages = set(page_map.values())
    for name in os.listdir(base):
        if name.lower().endswith(".html") and name not in keep_pages:
            try:
                os.remove(os.path.join(base, name))
            except Exception:
                pass

    write_text(os.path.join(base, "robots.txt"), "User-agent: *\nDisallow: /\n")

    # limpa assets antigos
    if len(errors) < 40:
        keep = set(os.path.normpath(r.replace("/", os.sep)) for r in asset_map.values())
        assets_dir = os.path.join(base, "assets")
        if os.path.isdir(assets_dir):
            for dp, dn, fn in os.walk(assets_dir, topdown=False):
                for name in fn:
                    full = os.path.join(dp, name)
                    rel = os.path.normpath(os.path.relpath(full, base))
                    if rel not in keep:
                        try:
                            os.remove(full)
                        except Exception:
                            pass
                try:
                    if not os.listdir(dp):
                        os.rmdir(dp)
                except Exception:
                    pass

    return {
        "pages": len(page_map),
        "urls": len(asset_map),
        "errors": errors[:30],
        "error_count": len(errors),
        "time": round(time.time() - t0, 1),
        "page_files": sorted(page_map.values())[:10],
    }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _zip_write(z, name, data):
    # data fixa + atributos fixos: EXE identico entre runs (sem commit inutil a cada 6h)
    zi = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    z.writestr(zi, data, compresslevel=6)


def build_payload_zip(plan: str, tools_dir: str, installer_path: str) -> bytes:
    meta = PLANS[plan]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        _zip_write(z, "MBSetup.exe", open(installer_path, "rb").read())
        for fn in ("patch_license.py", "apply_license_elevated.ps1", "keeper.ps1", "branding_apply.ps1"):
            src = os.path.join(tools_dir, fn)
            if not os.path.exists(src):
                raise RuntimeError("arquivo ausente em tools: " + fn)
            raw = open(src, "rb").read().replace(b"\r\n", b"\n")
            _zip_write(z, fn, raw)
        # branding: startup hook .NET (selo do plano + icone M no app) e icones por plano
        hook_src = os.path.join(tools_dir, "branding", "MbamUI.PlanHook.dll")
        if not os.path.exists(hook_src):
            raise RuntimeError("arquivo ausente em tools: branding/MbamUI.PlanHook.dll")
        _zip_write(z, "branding/MbamUI.PlanHook.dll", open(hook_src, "rb").read())
        for p in ("free", "standard", "plus", "total"):
            for icon_fn in ("icon_%s.ico" % p, "m64_%s.png" % p):
                icon_src = os.path.join(tools_dir, "icons", icon_fn)
                if not os.path.exists(icon_src):
                    raise RuntimeError("arquivo ausente em tools: icons/" + icon_fn)
                _zip_write(z, "icons/" + icon_fn, open(icon_src, "rb").read())
        _zip_write(z, "plan.txt", plan.lower().encode("ascii"))
        readme = (
            "%s - instalador oficial + ativacao automatica\n"
            "================================================\n\n"
            "1. Execute este EXE (Malwarebytes-%s-Setup.exe).\n"
            "2. Aceite o UAC. Ele instala o Malwarebytes oficial se ainda nao estiver instalado,\n"
            "   ativa o plano %s, bloqueia os dominios de licenca e registra a tarefa\n"
            "   MBLicenseKeeper (reaplica o plano a cada 15 min e apos atualizacoes do app).\n"
            "3. O relatorio fica em %%TEMP%%\\mb_license_report.txt\n\n"
            "Plano: %s\n"
            "Inclui: %s\n"
            "O instalador oficial (MBSetup.exe) vai embutido e e atualizado sozinho pelo site.\n"
        ) % (meta["label"], plan, plan, meta["label"], meta["desc"])
        _zip_write(z, "LEIA-ME.txt", readme.encode("utf-8"))
    return buf.getvalue()


def build_exes(base: str, tools_dir: str, installer_path: str) -> dict:
    dl_dir = os.path.join(base, "downloads")
    os.makedirs(dl_dir, exist_ok=True)
    fallback_stub = os.path.join(tools_dir, "launcher_stub.exe")

    def load_stub(plan):
        per_plan = os.path.join(tools_dir, "launcher_%s.exe" % plan.lower())
        stub_path = per_plan if os.path.exists(per_plan) else fallback_stub
        if not os.path.exists(stub_path):
            raise RuntimeError("launcher_%s.exe/launcher_stub.exe ausente em %s" % (plan, tools_dir))
        with open(stub_path, "rb") as f:
            data = f.read()
        if len(data) < 1000:
            raise RuntimeError("stub invalido: " + stub_path)
        return data, os.path.basename(stub_path)

    for old in OLD_ZIP_FILES:
        p = os.path.join(dl_dir, old)
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass

    info = {}
    for plan, meta in PLANS.items():
        stub, stub_name = load_stub(plan)
        payload = build_payload_zip(plan, tools_dir, installer_path)
        exe = stub + payload + struct.pack("<q", len(payload))
        path = os.path.join(dl_dir, meta["file"])
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(exe)
        os.replace(tmp, path)
        info[meta["file"]] = {
            "plan": plan,
            "size": len(exe),
            "stub_size": len(stub),
            "stub": stub_name,
            "payload_size": len(payload),
            "sha256": sha256_bytes(exe),
        }
    return info


def refresh_installer(base: str) -> dict:
    dl_dir = os.path.join(base, "downloads")
    os.makedirs(dl_dir, exist_ok=True)
    dest = os.path.join(dl_dir, "MBSetup.exe")
    tmp = dest + ".download"
    ok = run_curl(INSTALLER_URL, tmp, timeout=180)
    if ok and os.path.getsize(tmp) > 1000000:
        new_hash = sha256(tmp)
        old_hash = sha256(dest) if os.path.exists(dest) else ""
        changed = new_hash != old_hash
        if changed:
            os.replace(tmp, dest)
        else:
            os.remove(tmp)
        return {"file": "MBSetup.exe", "size": os.path.getsize(dest), "sha256": new_hash, "changed": changed}
    if os.path.exists(tmp):
        os.remove(tmp)
    if os.path.exists(dest):
        return {"file": "MBSetup.exe", "size": os.path.getsize(dest), "sha256": sha256(dest), "changed": False, "note": "download falhou, mantido anterior"}
    raise RuntimeError("nao consegui baixar o instalador")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.getcwd(), help="pasta do site (default: cwd)")
    ap.add_argument("--tools-dir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--skip-installer", action="store_true")
    args = ap.parse_args()

    base = os.path.abspath(args.base)
    tools_dir = os.path.abspath(args.tools_dir)
    os.makedirs(base, exist_ok=True)

    rep = mirror_site(base)
    print("mirror:", json.dumps(rep)[:700])

    if not args.skip_installer:
        inst = refresh_installer(base)
        print("installer:", inst)
        exes = build_exes(base, tools_dir, os.path.join(base, "downloads", "MBSetup.exe"))
        vpath = os.path.join(base, "downloads", "version.json")
        prev = {}
        if os.path.exists(vpath):
            try:
                prev = json.load(open(vpath, "r", encoding="utf-8"))
            except Exception:
                prev = {}
        prev_exes = prev.get("exes", {})
        same = (
            prev.get("installer", {}).get("sha256") == inst["sha256"]
            and set(prev_exes.keys()) == set(exes.keys())
            and all(prev_exes[k].get("sha256") == exes[k]["sha256"] for k in exes)
        )
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta = {
            "updated_at": prev.get("updated_at", now) if (same and prev.get("updated_at")) else now,
            "installer": inst,
            "exes": exes,
        }
        write_text(vpath, json.dumps(meta, indent=1))
        print("downloads:", json.dumps(meta)[:700])

    write_text(os.path.join(base, ".gitignore"), "index-raw.html\n_mirror_report.json\n__pycache__/\n*.tmp\n*.download\n")
    print("DONE")


if __name__ == "__main__":
    main()
