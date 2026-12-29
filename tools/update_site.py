#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Atualiza o clone estatico do site malwarebytes.com:
#   1. baixa a home + assets do dominio real
#   2. reescreve URLs para caminhos locais, injeta noindex
#   3. zera todos os precos e aponta os botoes dos planos para downloads/Malwarebytes-<Plano>.zip
#   4. re-baixa o instalador oficial (MBSetup.exe) e reconstroi os zips (Standard/Plus/Total)
# Roda local (Windows) ou no GitHub Actions (Ubuntu).

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile

ROOT_HOST = "www.malwarebytes.com"
START = "https://www.malwarebytes.com/"
INSTALLER_URL = "https://downloads.malwarebytes.com/file/mbam"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
ASSET_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".woff", ".woff2", ".ttf", ".eot", ".ico", ".mp4", ".avif", ".json")
ALLOW_EXTRA_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}

URL_ATTR = re.compile(r'(?P<attr>\b(?:src|href|data-src|data-bg|poster)\s*=\s*(?P<q>["\'])(?P<url>[^"\']+?)(?P=q))', re.I)
SRCSET = re.compile(r'(?P<attr>\bsrcset|\bdata-srcset)\s*=\s*(?P<q>["\'])(?P<val>[^"\']+?)(?P=q)', re.I)
CSS_URL = re.compile(r'url\(\s*(?P<q>["\']?)(?P<url>[^"\')]+?)(?P=q)\s*\)', re.I)

PLANS = {
    "Standard": {"file": "Malwarebytes-Standard.zip", "label": "Malwarebytes Standard", "desc": "Device security (antivirus + web protection)"},
    "Plus": {"file": "Malwarebytes-Plus.zip", "label": "Malwarebytes Plus", "desc": "Device security + VPN"},
    "Total": {"file": "Malwarebytes-Total.zip", "label": "Malwarebytes Total", "desc": "Device security + VPN + Identity"},
}


def curl_bin():
    return shutil.which("curl") or ("curl.exe" if shutil.which("curl.exe") else "curl")


def run_curl(url, dest=None, timeout=60):
    cmd = [curl_bin(), "-sL", "--max-time", str(timeout), "--compressed", "-A", UA, url]
    if dest:
        cmd += ["-o", dest]
        r = subprocess.run(cmd, capture_output=True)
        return r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 0
    r = subprocess.run(cmd, capture_output=True)
    return r.stdout if r.returncode == 0 else b""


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
    return os.path.join("assets", host, path).replace("\\", "/")


def is_asset_url(url, root):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        return False
    host = p.netloc
    path = p.path.lower()
    if host == root and path.endswith(ASSET_EXT):
        return True
    if host in ALLOW_EXTRA_HOSTS and (path.endswith(".css") or path.endswith(".woff2") or path.endswith(".woff") or path.endswith(".ttf")):
        return True
    return False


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


def rewrite(text, base, url_map):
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


def plan_for_product(product_name: str) -> str:
    p = (product_name or "").lower()
    if p.startswith("standard"):
        return "Standard"
    if p.startswith("plus"):
        return "Plus"
    return "Total"


def transform_html(html: str) -> str:
    # 1. zera todos os precos em dolar com centavos (ex: $59.99 -> $0.00). Nao toca em "$2M".
    html = re.sub(r'\$\d[\d,]*\.\d{2}', '$0.00', html)
    # 2. placeholders de preco dinamico
    html = re.sub(r'\[\s*(?:List|Purchase)\s*Price\s*\]', '$0.00', html, flags=re.I)
    # 3. selo de desconto vira FREE
    html = re.sub(r'\b50%\s*OFF\b', 'FREE', html, flags=re.I)

    # 4. botoes "Get started" dos planos -> Download do zip do plano
    def repl_checkout_btn(m):
        full = m.group(0)
        if 'mwb-product-info-checkout-link' not in full:
            return full
        pm = re.search(r'data-product_name="([^"]+)"', full)
        plan = plan_for_product(pm.group(1) if pm else "")
        open_tag = re.match(r'<a\b[^>]*>', full).group(0)
        cls = re.search(r'class="([^"]*)"', open_tag)
        style = re.search(r'style="([^"]*)"', open_tag)
        cls_s = cls.group(1) if cls else "wp-block-button__link"
        style_s = (' style="%s"' % style.group(1)) if style else ""
        return '<a class="%s"%s href="downloads/%s" download><strong>Download %s</strong></a>' % (cls_s, style_s, PLANS[plan]["file"], plan)

    html = re.sub(r'<a\b[^>]*wp-block-button__link[^>]*>[\s\S]*?</a>', repl_checkout_btn, html)

    # 5. CTAs de download do topo/hero -> zip do Total
    def fix_cta(m):
        tag = m.group(0)
        keys = ("getprotection", "mwb-download/thankyou", "cta-navbar-freedownload", "brand-homepage-hero-free-download", "brand-homepage-download-cta")
        if any(k in tag for k in keys):
            if re.search(r'\bhref="[^"]*"', tag):
                tag = re.sub(r'\bhref="[^"]*"', 'href="downloads/%s" download' % PLANS["Total"]["file"], tag, count=1)
            else:
                tag = tag[:-1] + ' href="downloads/%s" download>' % PLANS["Total"]["file"]
        return tag

    html = re.sub(r'<a\b[^>]*>', fix_cta, html)

    # 6. noindex
    inject = '<meta name="robots" content="noindex,nofollow,noarchive,nosnippet">'
    if 'name="robots"' not in html:
        if "</head>" in html:
            html = html.replace("</head>", inject + "\n</head>", 1)
        else:
            html = inject + html
    return html


def mirror_site(base: str) -> dict:
    t0 = time.time()
    home = run_curl(START).decode("utf-8", "replace")
    if len(home) < 200000:
        raise RuntimeError("homepage veio vazia/curta (%d bytes) - abortando" % len(home))
    print("home len", len(home))

    url_map = {}
    errors = []
    for u in collect_from_html(home, START):
        if is_asset_url(u, ROOT_HOST) or (urllib.parse.urlsplit(u).netloc in ALLOW_EXTRA_HOSTS):
            url_map[u] = asset_rel(u)

    seen = set()
    todo = list(url_map)

    def dl(u):
        dest = os.path.join(base, url_map[u].replace("/", os.sep))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        ok = run_curl(u, dest)
        return u, ok, dest

    while todo:
        batch = [u for u in todo if u not in seen]
        todo = []
        seen.update(batch)
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for u, ok, dest in ex.map(dl, batch):
                if not ok:
                    errors.append(u)
                    continue
                if dest.lower().endswith(".css"):
                    try:
                        css = open(dest, "r", encoding="utf-8", errors="replace").read()
                    except Exception:
                        css = ""
                    for nu in collect_from_css(css, u):
                        if (is_asset_url(nu, ROOT_HOST) or urllib.parse.urlsplit(nu).netloc in ALLOW_EXTRA_HOSTS) and nu not in url_map:
                            url_map[nu] = asset_rel(nu)
                            todo.append(nu)
        print("batch", len(batch), "queue", len(todo), "total", len(url_map), "err", len(errors))

    out = rewrite(home, START, url_map)
    out = transform_html(out)
    with open(os.path.join(base, "index.html"), "w", encoding="utf-8") as f:
        f.write(out)

    for u, rel in url_map.items():
        if not u.lower().split("?")[0].endswith(".css"):
            continue
        dest = os.path.join(base, rel.replace("/", os.sep))
        try:
            css = open(dest, "r", encoding="utf-8", errors="replace").read()
            css2 = rewrite(css, u, url_map)
            open(dest, "w", encoding="utf-8").write(css2)
        except Exception:
            pass

    with open(os.path.join(base, "robots.txt"), "w", encoding="utf-8") as f:
        f.write("User-agent: *\nDisallow: /\n")

    # limpa assets antigos que nao sao mais referenciados (evita repo crescer)
    if len(errors) < 20:
        keep = set(os.path.normpath(r.replace("/", os.sep)) for r in url_map.values())
        assets_dir = os.path.join(base, "assets")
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

    return {"urls": len(url_map), "errors": errors[:30], "error_count": len(errors), "time": round(time.time() - t0, 1)}


def build_zips(base: str, tools_dir: str, installer_path: str) -> dict:
    dl_dir = os.path.join(base, "downloads")
    os.makedirs(dl_dir, exist_ok=True)
    info = {}
    for plan, meta in PLANS.items():
        zpath = os.path.join(dl_dir, meta["file"])
        tmp = zpath + ".tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.write(installer_path, "MBSetup.exe")
            for fn in ("patch_license.py", "apply_license_elevated.ps1", "keeper.ps1"):
                src = os.path.join(tools_dir, fn)
                if os.path.exists(src):
                    z.write(src, fn)
            cmd = (
                "@echo off\r\n"
                "powershell -NoProfile -ExecutionPolicy Bypass -File \"%%~dp0apply_license_elevated.ps1\" -Plan %s\r\n"
                "echo.\r\n"
                "pause\r\n" % plan.lower()
            )
            z.writestr("Aplicar-Crack.cmd", cmd)
            readme = (
                "%s - instalador + ativacao\n"
                "==========================================\n\n"
                "1. Extraia TODOS os arquivos para uma pasta.\n"
                "2. Clique com o botao direito em Aplicar-Crack.cmd e escolha 'Executar como administrador'.\n"
                "   (ou rode: powershell -NoProfile -ExecutionPolicy Bypass -File apply_license_elevated.ps1 -Plan %s)\n"
                "3. Aceite o UAC. O script instala o Malwarebytes se necessario, ativa o plano %s,\n"
                "   bloqueia os dominios de licenca e registra a tarefa MBLicenseKeeper (reaplica a cada 15 min).\n"
                "4. O relatorio fica em %%TEMP%%\\mb_license_report.txt\n\n"
                "Plano: %s\n"
                "Inclui: %s\n"
                "Obs: apos o script, abra o Malwarebytes; o app mostra o plano ativo.\n"
            ) % (meta["label"], plan.lower(), plan, meta["label"], meta["desc"])
            z.writestr("LEIA-ME.txt", readme)
        os.replace(tmp, zpath)
        info[meta["file"]] = {"plan": plan, "size": os.path.getsize(zpath), "sha256": sha256(zpath)}
    return info


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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
    print("mirror:", json.dumps(rep)[:500])

    if not args.skip_installer:
        inst = refresh_installer(base)
        print("installer:", inst)
        zips = build_zips(base, tools_dir, os.path.join(base, "downloads", "MBSetup.exe"))
        meta = {
            "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "installer": inst,
            "zips": zips,
        }
        with open(os.path.join(base, "downloads", "version.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1)
        print("downloads:", json.dumps(meta)[:600])

    with open(os.path.join(base, ".gitignore"), "w", encoding="utf-8") as f:
        f.write("index-raw.html\n_mirror_report.json\n__pycache__/\n*.tmp\n*.download\n")
    print("DONE")


if __name__ == "__main__":
    main()
