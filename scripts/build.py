#!/usr/bin/env python3
"""Rebuilds README.md and assets/*.svg from live GitHub data.

    GITHUB_TOKEN=... python scripts/build.py          # live
    python scripts/build.py --data response.json      # from a saved API response

Standard library only. Text is drawn as vector outlines of Instrument Serif
and Inter (scripts/glyphs.json), so the SVGs need no font at view time. Every
image is written in a light and a dark variant; the README picks one with
<picture>, which follows the viewer's GitHub theme.
"""
import base64
import datetime
import html
import json
import os
import random
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
GLYPHS = json.loads((ROOT / "scripts" / "glyphs.json").read_text(encoding="utf-8"))
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

W = 864
# Palette from shubhjadiya.pages.dev (Work: the violet cutting mat on the desk at night).
LIME = "#7bf583"
THEMES = {  # quiet text colours that follow GitHub's theme; the lilac lives in the language bar
    "light": {"ink": "#1a1320", "muted": "#6f6878", "line": "#e4dfea", "dot": "#2f9e44",
              "pill": "#faf8fc", "pill_edge": "#e2dce8", "button": "#5b2785", "button_ink": "#fbfbfb",
              "tape": "#22102f", "tape_ink": "#f6e8ff",
              "bars": ["#3d1b5c", "#6d2d93", "#9a5fd0", "#c7a6ea", "#e6d8f2"]},
    "dark": {"ink": "#efeaf5", "muted": "#8f879c", "line": "#2b2633", "dot": LIME,
             "pill": "#16131c", "pill_edge": "#2f2a38", "button": "#fbfbfb", "button_ink": "#5b2785",
             "tape": "#2f1547", "tape_ink": "#f6e8ff",
             "bars": ["#efcdff", "#d28eff", "#a368d4", "#6d3fa8", "#46307a"]},
}

# Dependency name -> stack item, in display priority order.
TECH = [
    ("Next.js", {"next"}),
    ("React", {"react"}),
    ("React Native", {"react-native"}),
    ("Expo", {"expo"}),
    ("Three.js", {"three"}),
    ("Tailwind", {"tailwindcss"}),
    ("FastAPI", {"fastapi"}),
    ("Flask", {"flask"}),
    ("Django", {"django"}),
    ("Supabase", {"@supabase/supabase-js", "supabase"}),
    ("Express", {"express"}),
    ("Vue", {"vue"}),
    ("Svelte", {"svelte"}),
    ("Vite", {"vite"}),
    ("PyTorch", {"torch"}),
    ("TensorFlow", {"tensorflow"}),
    ("Pandas", {"pandas"}),
    ("NumPy", {"numpy"}),
    ("Prisma", {"prisma", "@prisma/client"}),
    ("SQLAlchemy", {"sqlalchemy"}),
    ("MapLibre", {"maplibre-gl"}),
    ("Vitest", {"vitest"}),
    ("Pytest", {"pytest"}),
]
LANG_LABEL = {"Jupyter Notebook": "Jupyter", "PLpgSQL": "Postgres SQL"}
PROVIDERS = {"LINKEDIN": "LinkedIn", "TWITTER": "X / Twitter", "YOUTUBE": "YouTube",
             "INSTAGRAM": "Instagram", "MASTODON": "Mastodon", "BLUESKY": "Bluesky",
             "FACEBOOK": "Facebook", "TWITCH": "Twitch", "REDDIT": "Reddit", "NPM": "npm"}

QUERY = """
query($login: String!) {
  user(login: $login) {
    name login bio websiteUrl
    socialAccounts(first: 6) { nodes { provider url } }
    contributionsCollection { contributionCalendar { totalContributions
      weeks { contributionDays { contributionCount } } } }
    repositories(first: 100, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false,
                 orderBy: {field: PUSHED_AT, direction: DESC}) { totalCount nodes { ...R } }
    repositoriesContributedTo(first: 10, privacy: PUBLIC, contributionTypes: [COMMIT, PULL_REQUEST],
                              orderBy: {field: STARGAZERS, direction: DESC}) { nodes { ...R } }
  }
}
fragment R on Repository {
  name nameWithOwner isArchived isFork
  owner { login }
  languages(first: 8, orderBy: {field: SIZE, direction: DESC}) { edges { size node { name } } }
  pkg: object(expression: "HEAD:package.json") { ... on Blob { text } }
  pkgFrontend: object(expression: "HEAD:frontend/package.json") { ... on Blob { text } }
  req: object(expression: "HEAD:requirements.txt") { ... on Blob { text } }
  reqBackend: object(expression: "HEAD:backend/requirements.txt") { ... on Blob { text } }
  pyproject: object(expression: "HEAD:pyproject.toml") { ... on Blob { text } }
}
"""


# ---------------------------------------------------------------- data

def fetch(login):
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        sys.exit("Set GITHUB_TOKEN, or pass --data <file> with a saved API response.")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": QUERY, "variables": {"login": login}}).encode(),
        headers={"Authorization": f"Bearer {token}", "User-Agent": "profile-readme"},
    )
    with urllib.request.urlopen(req, timeout=60) as res:
        body = json.load(res)
    for err in body.get("errors", []):
        print("GraphQL warning:", err.get("message"), file=sys.stderr)
    if not (body.get("data") or {}).get("user"):
        sys.exit("GitHub returned no user data.")
    return body["data"]["user"]


def blob(repo, key):
    return (repo.get(key) or {}).get("text") or ""


def dependencies(repo):
    names = set()
    for key in ("pkg", "pkgFrontend"):
        try:
            pkg = json.loads(blob(repo, key) or "{}")
        except ValueError:
            continue
        for field in ("dependencies", "devDependencies"):
            names.update(pkg.get(field) or {})
    for key in ("req", "reqBackend"):
        names.update(m.group(0).lower() for line in blob(repo, key).splitlines()
                     if (m := re.match(r"[A-Za-z0-9_.-]+", line.strip())))
    names.update(n.lower() for n in re.findall(r"[\"']([A-Za-z0-9_.-]+)", blob(repo, "pyproject")))
    return names


def techs(repo):
    deps = dependencies(repo)
    return [t[0] for t in TECH if t[1] & deps]


def summarise(user):
    hidden = set(CONFIG.get("hide", [])) | {user["login"]}
    own = [r for r in user["repositories"]["nodes"]
           if r["name"] not in hidden and not r["isArchived"] and not r["isFork"]]
    contributed = [r for r in (user.get("repositoriesContributedTo") or {}).get("nodes", [])
                   if r and r["owner"]["login"] != user["login"]]

    # Languages by bytes across owned repos, then frameworks by how many repos use them.
    langs = {}
    for r in own:
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]] = langs.get(e["node"]["name"], 0) + e["size"]
    all_bytes = sum(langs.values()) or 1

    counts = {}
    for r in own + contributed:
        for t in techs(r):
            counts[t] = counts.get(t, 0) + 1
    frameworks = sorted((t[0] for t in TECH if t[0] in counts), key=lambda t: -counts[t])
    share, other = [], 100
    for name, size in sorted(langs.items(), key=lambda kv: -kv[1])[:4]:
        pct = round(100 * size / all_bytes)
        if pct >= 2:
            share.append((LANG_LABEL.get(name, name), pct))
            other -= pct
    if share and other >= 2:
        share.append(("Other", other))

    calendar = user["contributionsCollection"]["contributionCalendar"]
    streak = run = 0
    for day in (day for week in calendar.get("weeks", []) for day in week["contributionDays"]):
        run = run + 1 if day["contributionCount"] else 0
        streak = max(streak, run)

    links = [(PROVIDERS.get(a["provider"], re.sub(r"^https?://(www\.)?|/.*$", "", a["url"])), a["url"])
             for a in (user.get("socialAccounts") or {}).get("nodes", [])]
    if user.get("websiteUrl"):
        url = user["websiteUrl"]
        links.insert(0, ("Website", url if "://" in url else f"https://{url}"))
    links += [tuple(pair) for pair in CONFIG.get("extra_links", [])]

    return {
        "login": user["login"],
        "name": user.get("name") or user["login"],
        "bio": user.get("bio") or "",
        "language_share": share,
        "frameworks": frameworks[:12],
        "streak": streak,
        "collaborations": [r["nameWithOwner"] for r in contributed],
        "links": links,
        "contributions": calendar["totalContributions"],
        # the profile repo itself is not a project
        "repo_count": user["repositories"]["totalCount"] - any(r["name"] == user["login"] for r in user["repositories"]["nodes"]),
    }


# ---------------------------------------------------------------- drawing

class Canvas:
    def __init__(self, h, label, theme, w=W):
        self.w, self.h, self.title, self.t = w, h, label, THEMES[theme]
        self.defs, self.body = {}, []

    def add(self, s):
        self.body.append(s)

    def line(self, y):
        self.add(f'<rect x="0" y="{y}" width="{self.w}" height="1" fill="{self.t["line"]}"/>')

    def text(self, x, y, size, string, fill, face="sans", anchor="start", spacing=0, bold=0, attrs=""):
        """Draws `string` with its baseline at y and returns its width. `spacing` is tracking in em/1000;
        `bold` thickens the outlines by stroking them (in em/1000)."""
        width = text_w(string, size, face, spacing)
        x = x - width / 2 if anchor == "middle" else x - width if anchor == "end" else x
        uses, pen = [], 0
        for ch in string:
            f = face if ch in GLYPHS[face] else "sans"
            ch = ch if ch in GLYPHS[f] else "?"
            advance, d = GLYPHS[f][ch]
            if d:
                gid = f"{f[:2]}{ord(ch):x}"
                self.defs[gid] = f'<path id="{gid}" d="{d}"/>'
                uses.append(f'<use href="#{gid}" x="{pen}"/>')
            pen += advance + spacing
        stroke = f' stroke="{fill}" stroke-width="{bold}" stroke-linejoin="round"' if bold else ""
        self.add(f'<g fill="{fill}"{stroke}{attrs} transform="translate({x:.1f} {y}) '
                 f'scale({size / 1000:.4f})">{"".join(uses)}</g>')
        return width

    def tape(self, x, y, string, size=13, bg=None, ink=None, angle=-1.5):
        """A strip of label-maker tape with `string` on it, top-left at (x, y). Returns its width."""
        bg, ink = bg or self.t["tape"], ink or self.t["tape_ink"]
        pad, h = size * 0.8, size * 1.75
        w = text_w(string, size, spacing=20) + 2 * pad
        self.add(f'<g transform="rotate({angle} {x + w / 2:.1f} {y + h / 2:.1f})">'
                 f'<rect x="{x + 1:.1f}" y="{y + 2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="1.5" fill="#0a0414" opacity=".45"/>'
                 f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="1.5" fill="{bg}"/>'
                 f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="1" fill="#ffffff" opacity=".12"/>')
        self.text(x + pad, y + h * 0.69, size, string, ink, spacing=20, bold=8)
        self.add("</g>")
        return w

    def caption(self, x, y, string):
        """A quiet lowercase section caption followed by a small green dot, as on the Work page."""
        w = self.text(x, y, 13, string.lower(), self.t["muted"], spacing=60)
        self.add(f'<circle cx="{x + w + 9:.1f}" cy="{y - 4.5}" r="3" fill="{self.t["dot"]}"/>')
        return w

    def render(self):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                f'viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{html.escape(self.title)}">'
                f'<title>{html.escape(self.title)}</title>'
                f'<defs>{"".join(self.defs.values())}</defs>{"".join(self.body)}</svg>\n')



def text_w(string, size, face="sans", spacing=0):
    sans = GLYPHS["sans"]
    units = sum((GLYPHS[face].get(ch) or sans.get(ch) or sans["?"])[0] + spacing for ch in string)
    return units * size / 1000


def wrap(words, size, width, face="sans", joiner=" "):
    lines, line = [], []
    for word in words:
        if line and text_w(joiner.join(line + [word]), size, face) > width:
            lines.append(line)
            line = []
        line.append(word)
    return lines + [line] if line else lines


def shade(t, i, n):
    """Colour of the i-th of n language segments; the most used is the strongest."""
    bars = t["bars"]
    return bars[round(i * (len(bars) - 1) / max(1, n - 1))] if n > 1 else bars[0]


def header(d, theme):
    """The real desk from the Work page (scripts/desk.webp, a looping recording of shubhjadiya.pages.dev/work),
    with the nameplate and the bio on label tapes lying in the lamp's light, and dust drifting through it."""
    h = 360
    c = Canvas(h, f'{d["name"]}. {d["bio"]}', theme)
    rng = random.Random(333)
    photo = base64.b64encode((ROOT / "scripts" / "desk.webp").read_bytes()).decode()
    c.defs["clip"] = f'<clipPath id="clip"><rect width="{W}" height="{h}" rx="20"/></clipPath>'
    c.defs["pool"] = ('<radialGradient id="pool" cx=".5" cy=".5" r=".5">'
                      '<stop offset="0" stop-color="#f6ecff" stop-opacity=".16"/>'
                      '<stop offset="1" stop-color="#f6ecff" stop-opacity="0"/></radialGradient>')

    c.add(f'<g clip-path="url(#clip)">'
          f'<image href="data:image/webp;base64,{photo}" width="{W}" height="{h}" preserveAspectRatio="xMidYMid slice"/>')

    # the lamp light breathes a little
    c.add('<ellipse cx="350" cy="205" rx="190" ry="62" fill="url(#pool)">'
          '<animate attributeName="opacity" values="1;.35;1;.8;1;1" keyTimes="0;.06;.12;.5;.56;1" dur="7s" '
          'repeatCount="indefinite"/></ellipse>')

    # nameplate on the desk beside the lamp, then the bio on tapes below it, as on every project
    plate = d["name"].lower()
    lines = wrap(d["bio"].rstrip(".").lower().split(), 10, 172)[:3]
    c.add('<g transform="rotate(-3 330 210)">')
    pw = text_w(plate, 14, spacing=20) + 2 * 14 * .8
    c.tape(330 - pw / 2, 162, plate, 14, bg="#1c1626", ink="#f3ecfa", angle=0)
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        text = " ".join(line)
        tw = text_w(text, 10, spacing=20) + 2 * 10 * .8
        c.tape(330 - tw / 2 - 6 + i * 3, 189 + i * 18, text, 10,
               bg="#c4925e" if last else "#1c1626", ink="#241205" if last else "#efe6f7", angle=-1 + i)
    c.add("</g>")

    # dust drifting down the lamp's beam
    for i in range(22):
        t = rng.uniform(0, 1)
        sx = 368 + rng.uniform(-40, 40) + (rng.uniform(-90, 90)) * t
        sy = 118 + 110 * t
        o = rng.uniform(.3, .8)
        c.add(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{rng.uniform(.5, 1.1):.2f}" fill="#fff6ea" opacity="{o:.2f}">'
              f'<animateTransform attributeName="transform" type="translate" values="0 0;{rng.uniform(-10, 10):.1f} '
              f'{rng.uniform(6, 16):.1f};0 0" dur="{rng.uniform(8, 15):.1f}s" begin="-{rng.uniform(0, 8):.1f}s" '
              f'repeatCount="indefinite"/><animate attributeName="opacity" values="{o:.2f};.05;{o:.2f}" '
              f'dur="{rng.uniform(4, 8):.1f}s" begin="-{rng.uniform(0, 4):.1f}s" repeatCount="indefinite"/></circle>')

    status = CONFIG.get("status")
    if status:
        c.add(f'<circle cx="{W - 40}" cy="{h - 22}" r="3" fill="{LIME}"/>')
        c.text(W - 50, h - 18, 10.5, status.lower(), "#e9dcf5", anchor="end", spacing=60)

    c.add(f'</g><rect x=".5" y=".5" width="{W - 1}" height="{h - 1}" rx="20" fill="none" '
          'stroke="#8a6cf5" stroke-opacity=".25"/>')
    return c.render()


# The sections sit on panels cut from the same night desk as the header, in both themes.
PANEL = {"bg": ["#1b1236", "#140d29"], "edge": "#7d66e0", "grid": "#b9a6f7", "lamp": "#c9a8ff",
         "plate": "#0e0919", "plate_edge": "#3a2d63", "ink": "#f3ecfa", "muted": "#a89cc4",
         "chip": "#120c22", "chip_edge": "#33285a", "rule": "#ffffff",
         "bars": ["#efcdff", "#d28eff", "#a368d4", "#7a4fc0", "#4f3a8c"]}
PAD = 30


def panel(c, w, h, round_l=True, round_r=True, rx=20, lamp=True):
    """A panel of the night desk: deep violet, a faint 1 cm grid, lamp light in the top-left corner.
    Unrounded sides run past the edge so neighbouring tiles join into one panel."""
    P = PANEL
    c.defs["pbg"] = ('<linearGradient id="pbg" x1="0" y1="0" x2="0" y2="1">'
                     f'<stop offset="0" stop-color="{P["bg"][0]}"/><stop offset="1" stop-color="{P["bg"][1]}"/></linearGradient>')
    c.defs["pgrid"] = ('<pattern id="pgrid" width="24" height="24" patternUnits="userSpaceOnUse">'
                       f'<path d="M24 0H0V24" fill="none" stroke="{P["grid"]}" stroke-width=".6" opacity=".06"/></pattern>')
    c.defs["plamp"] = ('<radialGradient id="plamp" cx="0" cy="0" r="1">'
                       f'<stop offset="0" stop-color="{P["lamp"]}" stop-opacity=".13"/>'
                       f'<stop offset="1" stop-color="{P["lamp"]}" stop-opacity="0"/></radialGradient>')
    x0 = .5 if round_l else -rx - 2
    x1 = w - .5 if round_r else w + rx + 2
    box = f'x="{x0}" y=".5" width="{x1 - x0}" height="{h - 1}" rx="{rx}"'
    c.add(f'<rect {box} fill="url(#pbg)"/><rect {box} fill="url(#pgrid)"/>')
    if lamp:
        c.add(f'<ellipse cx="0" cy="0" rx="{min(w, 520)}" ry="{h * 1.1:.0f}" fill="url(#plamp)"/>')
    c.add(f'<rect {box} fill="none" stroke="{P["edge"]}" stroke-opacity=".28"/>')


def plate(c, x, y, title):
    """A nameplate like the one under each diorama: straight, dark, lowercase."""
    P, size = PANEL, 12.5
    w, h = text_w(title, size, spacing=30) + 22, 24
    c.add(f'<rect x="{x}" y="{y}" width="{w:.1f}" height="{h}" rx="3" fill="{P["plate"]}" stroke="{P["plate_edge"]}"/>')
    c.text(x + 11, y + 16.3, size, title, P["ink"], spacing=30, bold=10)
    return w


def stack(d, theme):
    """Language share as a slim lilac bar with a legend, then the frameworks as neat label chips."""
    P = PANEL
    langs, frames = d["language_share"], d["frameworks"]
    L = W - 2 * PAD
    size, gap, ch = 13, 8, 28
    rows, row, x = [], [], 0
    for name in frames:
        cw = text_w(name, size) + 24
        if row and x + cw > L:
            rows.append(row)
            row, x = [], 0
        row.append((name, cw))
        x += cw + gap
    if row:
        rows.append(row)
    h = 70 + (72 if langs else 0) + (ch + 9) * len(rows) + 22
    c = Canvas(h, "Stack. " + ", ".join(f"{n} {p}%" for n, p in langs) + ". " + ", ".join(frames), theme)
    panel(c, W, h)
    plate(c, PAD, 24, "stack")
    y = 70
    if langs:
        n = len(langs)
        col = lambda i: P["bars"][round(i * (len(P["bars"]) - 1) / max(1, n - 1))]
        x = PAD
        for i, (name, pct) in enumerate(langs):
            w = max(3, L * pct / 100 - 3)
            c.add(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="8" rx="4" fill="{col(i)}"/>')
            x += L * pct / 100
        x = PAD
        for i, (name, pct) in enumerate(langs):
            c.add(f'<circle cx="{x + 4}" cy="{y + 33}" r="3.5" fill="{col(i)}"/>')
            x += 14 + c.text(x + 14, y + 38, 13.5, name, P["ink"])
            x += 6 + c.text(x + 6, y + 38, 13.5, f"{pct}%", P["muted"]) + 28
        y += 72
    for i, row in enumerate(rows):
        x = PAD
        for name, cw in row:
            yy = y + i * (ch + 9)
            c.add(f'<rect x="{x + .5:.1f}" y="{yy + .5}" width="{cw - 1:.1f}" height="{ch - 1}" rx="4" '
                  f'fill="{P["chip"]}" stroke="{P["chip_edge"]}"/>')
            c.text(x + 12, yy + 18.5, size, name, P["ink"])
            x += cw + gap
    return c.render()


def figure(number, what, linked, theme, i=0, n=4):
    """One summary figure. The four join into a single panel; the first carries the nameplate."""
    P = PANEL
    h, w = 150, W // 4
    c = Canvas(h, f"{number} {what}", theme, w)
    panel(c, w, h, round_l=i == 0, round_r=i == n - 1, lamp=i == 0)
    if i == 0:
        plate(c, PAD, 24, "summary")
    else:
        c.add(f'<rect x="0" y="78" width="1" height="46" fill="{P["rule"]}" opacity=".08"/>')
    x = PAD if i == 0 else 24
    nx = c.text(x - 1, 112, 38, number, P["ink"], bold=22)
    if linked:
        c.text(x + nx + 6, 92, 13, "↗", P["muted"])
    c.text(x, 134, 12.5, what, P["muted"])
    return c.render()


def where(url):
    """The address as a reader would say it: no scheme, no www, no trailing slash."""
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def link(text, url, theme, i=0, n=1):
    """A panel of the same desk: the address as a caption, the name, and a lilac arrow button.
    The cards share one row edge to edge, with a small gap between neighbours."""
    P, gap = PANEL, 5
    full, h = W // n, 76
    x0 = gap if i > 0 else 0
    w = full - x0 - (gap if i < n - 1 else 0)
    c = Canvas(h, text, theme, full)
    c.add(f'<g transform="translate({x0} 0)">')
    panel(c, w, h, rx=16)
    c.text(PAD, 31, 11, where(url), P["muted"], spacing=20)
    c.text(PAD, 55, 17, text, P["ink"], bold=16)
    cx = w - 40
    c.add(f'<circle cx="{cx}" cy="{h / 2}" r="17" fill="#efcdff"/>')
    c.text(cx, h / 2 + 5.5, 15, "↗", "#2a1450", anchor="middle", bold=14)
    c.add("</g>")
    return c.render()


def figures(d):
    """(number, caption, link) for each summary figure; a link opens the list being counted."""
    profile = f'https://github.com/{d["login"]}'
    out = [(f'{d["contributions"]:,}', "contributions this year", None),
           (str(d["streak"]), "day longest streak", None),
           (str(d["repo_count"]), "public repositories", f"{profile}?tab=repositories")]
    repos = d["collaborations"]
    if len(repos) == 1:
        out.append(("1", "collaboration", f"https://github.com/{repos[0]}"))
    elif repos:
        # GitHub has no page for repos contributed to, so search for exactly these
        query = urllib.parse.quote(" ".join(f"repo:{r}" for r in repos))
        out.append((str(len(repos)), "collaborations", f"https://github.com/search?q={query}&type=repositories"))
    return out


# ---------------------------------------------------------------- output

def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def build(user):
    d = summarise(user)
    ASSETS.mkdir(exist_ok=True)
    for old in ASSETS.glob("*.svg"):
        old.unlink()

    def picture(name, draw, alt, width="100%"):
        for theme in THEMES:
            (ASSETS / f"{name}-{theme}.svg").write_text(draw(theme), encoding="utf-8", newline="\n")
        return (f'<picture><source media="(prefers-color-scheme: dark)" srcset="assets/{name}-dark.svg">'
                f'<img src="assets/{name}-light.svg" width="{width}" alt="{html.escape(alt, quote=True)}"></picture>')

    # the header is the same scene in both themes (and carries the recorded loop), so it is written once
    (ASSETS / "header.svg").write_text(header(d, "dark"), encoding="utf-8", newline="\n")
    out = ["<!-- Generated by scripts/build.py. Change config.json or the script, not this file. -->", "",
           f'<img src="assets/header.svg" width="100%" alt="{html.escape(d["name"] + ". " + d["bio"], quote=True)}">', ""]

    if d["language_share"] or d["frameworks"]:
        alt = ", ".join([f"{n} {p}%" for n, p in d["language_share"]] + d["frameworks"])
        out += [picture("stack", lambda th: stack(d, th), "Stack: " + alt), ""]
    row = []
    figs = figures(d)
    for i, (number, what, url) in enumerate(figs):
        image = picture("figure-" + slug(what), lambda th: figure(number, what, url, th, i, len(figs)),
                        f"{number} {what}", f"{100 // len(figs)}%")
        row.append(f'<a href="{html.escape(url, quote=True)}">{image}</a>' if url else image)
    # one line, no gaps: whitespace between the images would push the fourth onto a new row
    out += ["<p>" + "".join(row) + "</p>", ""]
    if d["links"]:
        n, cells = len(d["links"]), []
        for i, (text, url) in enumerate(d["links"]):
            cells.append(f'<a href="{html.escape(url, quote=True)}">'
                         f'{picture("link-" + slug(text), lambda th: link(text, url, th, i, n), text, f"{100 // n}%")}</a>')
        out += ["<p>" + "".join(cells) + "</p>", ""]
    (ROOT / "README.md").write_text("\n".join(out), encoding="utf-8", newline="\n")
    print(f'Built README for {d["login"]}: {d["contributions"]} contributions, '
          f'languages {d["language_share"]}, frameworks {d["frameworks"]}')


if __name__ == "__main__":
    login = CONFIG.get("login") or os.environ.get("GITHUB_REPOSITORY_OWNER")
    if "--data" in sys.argv:
        saved = json.loads(Path(sys.argv[sys.argv.index("--data") + 1]).read_text(encoding="utf-8"))
        build(saved["data"]["user"] if "data" in saved else saved)
    else:
        build(fetch(login))
