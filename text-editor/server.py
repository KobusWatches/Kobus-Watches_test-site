#!/usr/bin/env python3
"""Kobus website text editor — local only.

Run:  python3 text-editor/server.py   (or double-click "Edit website text.command")
Then: http://localhost:4321

Finds every piece of text on the site's pages, shows it as an editable list,
and writes changes straight back into the HTML files. Nothing here is deployed
(see .vercelignore). Publishing = git commit + push of the edited pages, which
Vercel then deploys.
"""
import html
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PORT = 4321
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITOR_DIR = os.path.dirname(os.path.abspath(__file__))

PAGES = [
    ("index.html", "Home"),
    ("about.html", "About"),
    ("blog.html", "Journal"),
    ("journal-why-start-a-watch-brand.html", "Article: Why start a watch brand?"),
    ("journal-why-art-nouveau.html", "Article: Why Art Nouveau?"),
    ("signup.html", "Sign up"),
]
JS_FILE = "kobus.js"
MANAGED_FILES = [p for p, _ in PAGES] + [JS_FILE]
SHARED_ID = "shared"
SHARED_NAME = "Menu & footer (every page)"

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "source", "track", "wbr"}
INLINE_OK = {"em", "i", "strong", "b", "br"}
SKIP = {"script", "style", "svg", "noscript"}
SHARED_SECTIONS = {"Sign-up block"}
MULTILINE_LABELS = {"Main heading", "Heading", "Subheading", "Paragraph", "Quote", "Small text"}

LOCK = threading.Lock()


# --------------------------------------------------------------------------
# Text <-> HTML conversion
# --------------------------------------------------------------------------

def inner_to_text(inner):
    s = re.sub(r"\s+", " ", inner)
    s = re.sub(r"\s*<br\s*/?>\s*", "\n", s)
    s = re.sub(r"<(strong|b)>(.*?)</\1>", r"**\2**", s)
    s = re.sub(r"<(em|i)>(.*?)</\1>", r"*\2*", s)
    if "<" in re.sub(r"<(?![a-zA-Z/!])", "", s):
        return None  # unexpected markup: not safely editable
    return html.unescape(s).strip()


def smart_typography(t):
    t = t.replace("...", "…")
    t = re.sub(r"(^|[\s(\[{“—–-])'", r"\1‘", t)
    t = t.replace("'", "’")
    t = re.sub(r'(^|[\s(\[{‘—–-])"', r"\1“", t)
    t = t.replace('"', "”")
    return t


def clean(t):
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def text_to_inner(t):
    t = html.escape(smart_typography(clean(t)), quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"\*(.+?)\*", r"<em>\1</em>", t)
    return t.replace("\n", "<br>")


def text_to_attr(t):
    t = smart_typography(clean(t).replace("\n", " "))
    return html.escape(t, quote=True).replace("&#x27;", "'")


def text_to_js(t):
    t = smart_typography(clean(t).replace("\n", " "))
    return t.replace("\\", "\\\\").replace("'", "\\'")


# --------------------------------------------------------------------------
# Scanning a page
# --------------------------------------------------------------------------

def block_label(tag, cls):
    c = cls.split()
    if tag == "title":
        return "Browser tab & Google title"
    if tag == "h1":
        return "Main heading"
    if tag == "h2":
        return "Heading"
    if tag in ("h3", "h4", "h5", "h6"):
        return "Subheading"
    if "btn" in c or tag == "button":
        return "Button"
    if "nav-link" in c:
        return "Menu link"
    if tag == "a" or "link-line" in c:
        return "Link"
    if tag == "label":
        return "Form field label"
    if "label" in c:
        return "Small label"
    if "quote" in c or tag == "blockquote":
        return "Quote"
    if "caption" in c:
        return "Small text"
    if tag == "li":
        return "List item"
    if tag == "figcaption":
        return "Image caption"
    if tag == "time":
        return "Date"
    if tag == "p":
        return "Paragraph"
    return "Text"


def style_for(tag, cls, label):
    """Which visual style the editor field should borrow from the site."""
    c = cls.split()
    if tag == "h1" or "hero-title" in c or "h1" in c:
        return "h1"
    if tag == "h2" or "h2" in c:
        return "h2"
    if "h3" in c:
        return "h3"
    if tag in ("h3", "h4", "h5") or "h4" in c:
        return "h4"
    if "quote" in c:
        return "quote"
    if "label" in c:
        return "label"
    if label in ("Button", "Menu link", "Link", "Form field label"):
        return "ui"
    if "caption" in c:
        return "caption"
    return "body"


ATTR_META = {
    "description": "Google description",
    "og:title": "Social share title",
    "og:description": "Social share description",
    "twitter:title": "Social share title",
    "twitter:description": "Social share description",
}
ATTR_DATA = {
    "data-name": "Name (card & pop-up)",
    "data-role": "Role (card & pop-up)",
    "data-bio": "Bio (shown in pop-up)",
}


def section_name(comment):
    c = comment.strip()
    main, _, rest = c.partition(" — ")
    main = main.strip()
    if main.isupper():
        main = main.capitalize()
    main = re.sub(r"\bcta\b", "sign-up block", main, flags=re.I)
    main = main.replace("Quiet sign-up block", "Sign-up block")
    return main, rest.strip()


class Scanner(HTMLParser):
    def __init__(self, src):
        super().__init__(convert_charrefs=True)
        self.src = src
        self.line_starts = [0]
        for m in re.finditer("\n", src):
            self.line_starts.append(m.end())
        self.stack = []
        self.occ = []  # occurrences in document order
        self.region = "head"
        self.section = ("Search & social sharing", "")
        self.in_form = 0
        self.in_team = None
        self.team_n = 0

    def src_offset(self):
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def skipping(self):
        return any(f["tag"] in SKIP for f in self.stack)

    def add(self, **kw):
        if not re.search(r"\w", kw["text"]):
            return  # symbols only (e.g. the × close button)
        kw.setdefault("section", self.section)
        region = self.region
        if region == "body" and kw["section"][0] in SHARED_SECTIONS:
            region = "shared"  # identical block repeated on several pages
        kw.setdefault("region", region)
        kw.setdefault("team", self.in_team)
        self.occ.append(kw)

    def handle_comment(self, data):
        if self.region == "body" and not self.in_form:
            self.section = section_name(data)

    def _attr_occurrences(self, tag, attrs, start):
        raw = self.get_starttag_text()
        a = dict(attrs)

        def attr_span(name):
            m = re.search(r'\s%s\s*=\s*"([^"]*)"' % re.escape(name), raw)
            if not m:
                return None
            return start + m.start(1), start + m.end(1)

        def emit(name, label, hidden, style):
            span = attr_span(name)
            if not span:
                return
            value = html.unescape(self.src[span[0]:span[1]]).strip()
            if not value:
                return
            self.add(kind="attr", start=span[0], end=span[1], text=value,
                     label=label, hidden=hidden, style=style, lead="", trail="")

        if tag == "meta":
            key = a.get("name") or a.get("property") or ""
            if key in ATTR_META:
                emit("content", ATTR_META[key], True, "body")
        if tag == "img" and "alt" in a:
            emit("alt", "Image description (for screen readers & Google)", True, "caption")
        if tag in ("input", "textarea") and a.get("placeholder"):
            emit("placeholder", "Placeholder text", False, "ui")
        for name, label in ATTR_DATA.items():
            if name in a:
                emit(name, label, name == "data-bio",
                     {"data-name": "h4", "data-role": "caption"}.get(name, "body"))

    def handle_starttag(self, tag, attrs):
        start = self.src_offset()
        raw = self.get_starttag_text()
        a = dict(attrs)
        if tag == "body":
            self.region = "body"
            self.section = ("Page", "")
        shared_root = False
        cls_list = (a.get("class") or "").split()
        if tag == "header" and "site-header" in cls_list and self.region == "body":
            self.region = "shared"
            self.section = ("Menu", "")
            shared_root = True
        elif tag == "footer" and "site-footer" in cls_list and self.region == "body":
            self.region = "shared"
            self.section = ("Footer", "")
            shared_root = True
        if tag == "form":
            self.in_form += 1
        if tag == "button" and "team-card" in (a.get("class") or ""):
            self.team_n += 1
            self.in_team = self.team_n

        if not self.skipping():
            self._attr_occurrences(tag, attrs, start)

        if self.stack:
            parent = self.stack[-1]
            if tag not in INLINE_OK:
                parent["bad"] = True
        if tag in VOID:
            return
        self.stack.append({"tag": tag, "attrs": a, "inner_start": start + len(raw),
                           "bad": False, "shared_root": shared_root})

    def handle_startendtag(self, tag, attrs):
        if not self.skipping():
            self._attr_occurrences(tag, attrs, self.src_offset())
        if self.stack and tag not in INLINE_OK:
            self.stack[-1]["bad"] = True

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                idx = i
                break
        if idx is None:
            return
        end = self.src_offset()
        frames = self.stack[idx:]
        del self.stack[idx:]
        frame = frames[0]
        skipped = frame["tag"] in SKIP or self.skipping()
        if (not skipped and not frame["bad"] and tag not in INLINE_OK
                and tag not in ("html", "head", "body")):
            inner = self.src[frame["inner_start"]:end]
            text = inner_to_text(inner)
            if text:
                lead = re.match(r"\s*", inner).group(0)
                trail = re.search(r"\s*$", inner).group(0)
                cls = frame["attrs"].get("class") or ""
                label = block_label(tag, cls)
                self.add(kind="inner", start=frame["inner_start"], end=end, text=text,
                         label=label, hidden=(self.region == "head"),
                         style=style_for(tag, cls, label), lead=lead, trail=trail)

        if tag == "form":
            self.in_form = max(0, self.in_form - 1)
        if tag == "button" and self.in_team and frame["attrs"].get("class", "").find("team-card") >= 0:
            self.in_team = None
        if frame.get("shared_root"):
            self.region = "body"
            self.section = ("Page", "")
        if tag == "head":
            self.region = "between"


def read(path):
    with open(os.path.join(ROOT, path), "r", encoding="utf-8", newline="") as f:
        return f.read()


def write(path, src):
    with open(os.path.join(ROOT, path), "w", encoding="utf-8", newline="") as f:
        f.write(src)


def scan_page(path):
    src = read(path)
    s = Scanner(src)
    s.feed(src)
    s.close()
    for i, o in enumerate(s.occ):
        o["file"] = path
        o["n"] = i
    return s.occ


JS_RE = re.compile(r"btn\.textContent\s*=\s*'((?:[^'\\]|\\.)*)'")


def scan_js():
    src = read(JS_FILE)
    out = []
    for i, m in enumerate(JS_RE.finditer(src)):
        out.append({"file": JS_FILE, "n": i, "kind": "js", "start": m.start(1), "end": m.end(1),
                    "text": re.sub(r"\\(.)", r"\1", m.group(1)), "label": "Button text while sending",
                    "hidden": False, "style": "ui", "lead": "", "trail": "",
                    "section": ("Sign-up form", ""), "region": "body", "team": None})
    return out


# --------------------------------------------------------------------------
# Building the editable item list
# --------------------------------------------------------------------------

def build_items():
    """Group raw occurrences into editable items. One item can write to
    several places (e.g. a page title also used for social sharing, the menu
    on every page, a team name on the card and in the pop-up)."""
    items = []
    by_key = {}

    def put(key, page, occ, label=None):
        if key in by_key:
            it = by_key[key]
            it["occurrences"].append(occ)
            if label and label not in it["labels"]:
                it["labels"].append(label)
            return
        it = {"id": key, "page": page, "section": occ["section"][0], "sectionNote": occ["section"][1],
              "labels": [label or occ["label"]], "text": occ["text"], "hidden": occ["hidden"],
              "style": occ["style"], "occurrences": [occ]}
        by_key[key] = it
        items.append(it)

    for path, _name in PAGES:
        for o in scan_page(path):
            if o["region"] == "shared":
                # Same text in the same shared block = one item, wherever it repeats
                # (desktop + mobile menu, every page's footer, the sign-up block).
                put("shared:%s:%s:%s" % (o["section"][0], o["label"], o["text"]), SHARED_ID, o)
            elif o["region"] == "head":
                key = None
                for it in items:
                    if (it["page"] == path and it["occurrences"][0]["region"] == "head"
                            and it["text"] == o["text"]):
                        key = it["id"]
                        break
                put(key or "%s:%d" % (path, o["n"]), path, o, o["label"])
            elif o["team"]:
                key = None
                for it in items:
                    first = it["occurrences"][0]
                    if (it["page"] == path and first["team"] == o["team"]
                            and it["text"] == o["text"]):
                        key = it["id"]
                        break
                put(key or "%s:%d" % (path, o["n"]), path, o)
            else:
                put("%s:%d" % (path, o["n"]), path, o)
    for o in scan_js():
        put("js:%d" % o["n"], "signup.html", o)
    return items


def public(items):
    out = []
    for it in items:
        files = sorted({o["file"] for o in it["occurrences"]})
        out.append({
            "id": it["id"], "page": it["page"], "section": it["section"],
            "sectionNote": it["sectionNote"], "label": it["labels"][0],
            "text": it["text"], "hidden": it["hidden"], "style": it["style"],
            "places": len(it["occurrences"]), "files": files,
            "multiline": all(o["kind"] == "inner" and o["label"] in MULTILINE_LABELS
                             for o in it["occurrences"]),
        })
    return out


def save_item(item_id, old, new):
    with LOCK:
        items = build_items()
        it = next((i for i in items if i["id"] == item_id), None)
        if it is None:
            return 409, {"error": "This text has moved since the page was loaded. Reload the editor."}
        if it["text"] != old:
            return 409, {"error": "This text was changed somewhere else since you opened the editor. "
                                  "Reload to see the current version.", "current": it["text"]}
        if not clean(new):
            return 400, {"error": "Text can't be empty. To remove a piece of text completely, ask Claude."}
        by_file = {}
        for o in it["occurrences"]:
            by_file.setdefault(o["file"], []).append(o)
        for path, occs in by_file.items():
            src = read(path)
            for o in sorted(occs, key=lambda x: x["start"], reverse=True):
                if o["kind"] == "inner":
                    rep = o["lead"] + text_to_inner(new) + o["trail"]
                elif o["kind"] == "attr":
                    rep = text_to_attr(new)
                else:
                    rep = text_to_js(new)
                src = src[:o["start"]] + rep + src[o["end"]:]
            write(path, src)
        first = it["occurrences"][0]
        fresh_items = build_items()
        updated = next((i for i in fresh_items
                        if any(o["file"] == first["file"] and o["n"] == first["n"]
                               for o in i["occurrences"])), None)
        out = public([updated])[0] if updated else None
        return 200, {"item": out}


# --------------------------------------------------------------------------
# Publishing (git)
# --------------------------------------------------------------------------

def git(*args):
    p = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def unpublished():
    code, out = git("diff", "--name-only", "HEAD", "--", *MANAGED_FILES)
    if code != 0:
        return None, out
    files = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return files, ""


def publish(message):
    with LOCK:
        files, err = unpublished()
        if files is None:
            return 500, {"error": "Couldn't read git status: " + err}
        if not files:
            return 200, {"published": False, "message": "Nothing to publish. The live site already has this text."}
        msg = (message or "").strip() or "Update website text"
        code, out = git("commit", "-m", msg, "--", *files)
        if code != 0:
            return 500, {"error": "Commit failed:\n" + out}
        code, out2 = git("push", "origin", "HEAD")
        if code != 0:
            return 500, {"error": "Saved as a commit, but the upload to GitHub failed:\n" + out2 +
                                  "\n\nNothing went live. Ask Claude to push it."}
        return 200, {"published": True, "files": files,
                     "message": "Published. kobuswatches.com updates in about a minute."}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

ALLOWED_HOSTS = {"localhost:%d" % PORT, "127.0.0.1:%d" % PORT}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def do_GET(self):
        if not self.host_ok():
            return self.send_error(403)
        path = self.path.split("?")[0]
        if path in ("/", "/editor", "/editor/"):
            with open(os.path.join(EDITOR_DIR, "editor.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if path == "/api/content":
            with LOCK:
                items = public(build_items())
            pages = [{"id": p, "name": n} for p, n in PAGES] + [{"id": SHARED_ID, "name": SHARED_NAME}]
            files, _ = unpublished()
            return self.send_json(200, {"pages": pages, "items": items, "unpublished": files or []})
        if path == "/api/status":
            files, err = unpublished()
            return self.send_json(200, {"unpublished": files or [], "error": err})
        return super().do_GET()

    def do_POST(self):
        # Custom header + JSON body: browsers won't send this cross-site
        # without a CORS preflight, which this server never approves.
        if not self.host_ok() or self.headers.get("X-Kobus-Editor") != "1":
            return self.send_error(403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            return self.send_json(400, {"error": "Bad request"})
        if self.path == "/api/save":
            code, obj = save_item(str(data.get("id", "")), str(data.get("old", "")), str(data.get("new", "")))
            return self.send_json(code, obj)
        if self.path == "/api/publish":
            code, obj = publish(str(data.get("message", "")))
            return self.send_json(code, obj)
        return self.send_error(404)


def main():
    url = "http://localhost:%d/" % PORT
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("The editor is already running. Opening it in your browser…")
        webbrowser.open(url)
        return
    print("Kobus text editor running at " + url)
    print("Keep this window open while you edit. Close it (or press Ctrl+C) when you're done.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEditor stopped.")


if __name__ == "__main__":
    main()
