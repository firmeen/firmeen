"""Refresh public GitHub profile graphics. Run from any working directory.

GH_TOKEN (or GITHUB_TOKEN) enables GitHub GraphQL contribution statistics.
The public REST data is also available without a token, subject to rate limits.
A failed fetch must not replace previously valid statistics with empty data.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
USER = "firmeen"
TOKEN = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or ""
API = "https://api.github.com"
COLORS = ["#73c8bb", "#6f9cd3", "#d9b96f", "#b6a0d7", "#a2b9c9", "#7c8c9b"]


def request(url, payload=None, *, authenticated=True):
    headers = {"User-Agent": "firmeen-profile-generator"}
    if authenticated and urlparse(url).hostname == "api.github.com":
        headers.update({"Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"})
        if TOKEN:
            headers["Authorization"] = f"Bearer {TOKEN}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    with urlopen(Request(url, data=data, headers=headers), timeout=30) as response:
        return response.read()


def api(path, payload=None):
    return json.loads(request(API + path, payload))


def write_changed(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8", newline="\n")
    temp.replace(path)
    return True


def public_repositories():
    repos = []
    page = 1
    while True:
        batch = api(f"/users/{USER}/repos?" + urlencode({
            "type": "owner", "per_page": 100, "page": page, "sort": "full_name",
        }))
        if not isinstance(batch, list):
            raise ValueError("Unexpected repository response")
        repos.extend(r for r in batch
                     if r.get("private") is False
                     and r["owner"]["login"].lower() == USER.lower())
        if len(batch) < 100:
            break
        page += 1
    # The API returns only repository metadata; never fetch repository contents.
    return repos


def month_keys(now):
    return [f"{(now.year * 12 + now.month - 1 - i) // 12:04d}-"
            f"{(now.year * 12 + now.month - 1 - i) % 12 + 1:02d}"
            for i in reversed(range(12))]


def contributions(now):
    if not TOKEN:
        raise RuntimeError("GitHub token is unavailable")
    months = month_keys(now)
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          totalPullRequestContributions
          totalPullRequestReviewContributions
          contributionCalendar {
            totalContributions
            weeks { contributionDays { date contributionCount } }
          }
        }
      }
    }
    """
    result = api("/graphql", {
        "query": query,
        "variables": {
            "login": USER,
            "from": months[0] + "-01T00:00:00Z",
            "to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    })
    if result.get("errors"):
        raise RuntimeError("GitHub GraphQL contribution query failed")
    collection = result["data"]["user"]["contributionsCollection"]
    calendar = collection["contributionCalendar"]
    monthly = dict.fromkeys(months, 0)
    for week in calendar["weeks"]:
        for day in week["contributionDays"]:
            month = day["date"][:7]
            if month in monthly:
                monthly[month] += int(day["contributionCount"])
    return {
        "contributions": int(calendar["totalContributions"]),
        "pull_requests": int(collection["totalPullRequestContributions"]),
        "reviews": int(collection["totalPullRequestReviewContributions"]),
        "monthly": monthly,
    }


def collect_stats(now, user, old):
    repos = public_repositories()
    languages = Counter()
    for repo in repos:
        if repo["fork"]:
            continue
        # Use the canonical public owner/name path, not an arbitrary API URL.
        data = api("/repos/" + repo["full_name"] + "/languages")
        if not isinstance(data, dict):
            raise ValueError("Unexpected language response")
        for name, count in data.items():
            languages[name] += int(count)
    ordered = sorted(languages.items(), key=lambda p: (-p[1], p[0]))
    top = ordered[:5]
    if len(ordered) > 5:
        top.append(("Other", sum(n for _, n in ordered[5:])))
    recent = sorted(
        (r for r in repos if not r["fork"] and r["name"].lower() != USER.lower()
         and r.get("pushed_at")),
        key=lambda r: (r["pushed_at"], r["name"]), reverse=True,
    )[:3]
    stats = {
        "public_repos": int(user["public_repos"]),
        "stars": sum(int(r["stargazers_count"]) for r in repos),
        "followers": int(user["followers"]),
        "languages": top,
        "recent": [[r["name"], r["pushed_at"][:10]] for r in recent],
    }
    try:
        stats["activity"] = contributions(now)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        # An installation token may not expose user contributions. On first run,
        # show real REST statistics only; never erase a previously valid chart.
        if "ACTIVITY=complete" in old:
            raise RuntimeError("Keeping last complete dashboard: contribution query failed") from exc
        print("Contribution data unavailable; displaying public REST statistics only.", file=sys.stderr)
        stats["activity"] = None
    return stats


def svg_text(x, y, value, size=16, color="#dce9ef", weight=400, anchor="start"):
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{escape(str(value))}</text>')


def render_metrics(stats, stamp, fingerprint):
    activity = stats["activity"]
    mode = "complete" if activity else "partial"
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="595" '
        'viewBox="0 0 960 595" role="img" aria-labelledby="title desc">',
        '<title id="title">GitHub development intelligence</title>',
        '<desc id="desc">Public repository statistics, GitHub-visible contributions, '
        'language distribution and recently pushed public projects.</desc>',
        f'<!-- DATA_HASH={fingerprint} ACTIVITY={mode} -->',
        '<rect x="1" y="1" width="958" height="593" rx="12" fill="#101b27" stroke="#456675"/>',
        '<g font-family="system-ui,sans-serif">',
        svg_text(30, 38, "DEVELOPMENT INTELLIGENCE", 22, "#a8ded5", 700),
        svg_text(930, 38, "GITHUB API", 13, "#91aebd", anchor="end"),
    ]
    items = [
        ("Public repositories", stats["public_repos"]),
        ("Public repo stars", stats["stars"]),
        ("Followers", stats["followers"]),
        ("Visible contributions", activity["contributions"] if activity else None),
        ("Pull requests", activity["pull_requests"] if activity else None),
        ("PR reviews", activity["reviews"] if activity else None),
    ]
    for i, (label, number) in enumerate(items):
        x = 30 + (i % 3) * 305
        y = 56 + (i // 3) * 80
        parts.append(f'<rect x="{x}" y="{y}" width="290" height="69" rx="6" fill="#192b38" stroke="#365461"/>')
        parts.extend([svg_text(x + 14, y + 29, f"{number:,}" if number is not None else "Unavailable",
                               24 if number is not None else 17, "#b6e2dc", 700),
                      svg_text(x + 14, y + 53, label, 13, "#b2c6d1")])
    parts.append(svg_text(30, 232, "Monthly activity · current and previous 11 calendar months (UTC)", 15, "#c7dbe4", 600))
    if activity:
        values = list(activity["monthly"].items())
        peak = max((v for _, v in values), default=0) or 1
        for i, (month, value) in enumerate(values):
            x = 45 + i * 75
            height = 78 * value / peak
            parts.append(f'<rect x="{x}" y="{337-height:.2f}" width="44" height="{height:.2f}" rx="2" fill="#73c8bb"/>')
            parts.extend([svg_text(x + 22, round(330-height), value, 11, "#c5dbe5", anchor="middle"),
                          svg_text(x + 22, 355, month[2:], 11, "#9eb5c1", anchor="middle")])
    else:
        parts.append(svg_text(30, 283, "Contribution data unavailable with the current API access.", 16, "#9eb5c1"))
    parts.append(svg_text(30, 387, "Source-language distribution · owned public non-fork repositories", 15, "#c7dbe4", 600))
    total = sum(n for _, n in stats["languages"])
    x = 30.0
    if total:
        for i, (name, count) in enumerate(stats["languages"]):
            w = 900 * count / total
            parts.append(f'<rect x="{x:.2f}" y="403" width="{w:.2f}" height="13" fill="{COLORS[i]}"/>')
            x += w
            lx = 30 + (i % 3) * 305
            ly = 437 + (i // 3) * 22
            parts.append(f'<circle cx="{lx+5}" cy="{ly-4}" r="4" fill="{COLORS[i]}"/>')
            parts.append(svg_text(lx+15, ly, f"{name[:25]}  {100*count/total:.1f}%", 13, "#bdcfd8"))
    else:
        parts.append(svg_text(30, 432, "No public source-language data.", 14, "#9eb5c1"))
    parts.append(svg_text(30, 491, "Recently pushed public projects", 15, "#c7dbe4", 600))
    if stats["recent"]:
        for i, (name, day) in enumerate(stats["recent"]):
            parts.append(svg_text(30 + 305 * i, 515, name[:32], 15, "#b6e2dc", 600))
            parts.append(svg_text(30 + 305 * i, 535, day, 12, "#9eb5c1"))
    else:
        parts.append(svg_text(30, 520, "No public projects to show.", 14, "#9eb5c1"))
    parts.extend([svg_text(30, 575, f"Data snapshot: {stamp} UTC · source: GitHub API", 12, "#9eb5c1"),
                  "</g></svg>\n"])
    return "\n".join(parts)


def refresh_metrics(user, now):
    path = ASSETS / "github-metrics.svg"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    stats = collect_stats(now, user, old)
    encoded = json.dumps(stats, sort_keys=True, ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    if f"DATA_HASH={digest} " in old:
        print("Metrics unchanged.")
        return
    write_changed(path, render_metrics(stats, now.strftime("%Y-%m-%d %H:%M"), digest))


def refresh_avatar(user):
    url = user["avatar_url"]
    if urlparse(url).scheme != "https" or urlparse(url).hostname != "avatars.githubusercontent.com":
        raise ValueError("Unexpected avatar URL")
    raw = request(url, authenticated=False)
    with Image.open(io.BytesIO(raw)) as source:
        # Fit to a rectangular character grid; glyph cells are taller than wide.
        gray = ImageOps.grayscale(ImageOps.fit(source.convert("RGB"), (34, 24)))
        gray = ImageOps.autocontrast(gray)
        pixels = list(gray.getdata())
    chars = " .:-=+*#%@"
    for theme, color, base in [("dark", "#a6ded5", "#0c1520"), ("light", "#236d70", "#f1f6f8")]:
        path = ASSETS / f"header-{theme}.svg"
        text = path.read_text(encoding="utf-8")
        rows = ['<g aria-label="ASCII rendering of GitHub avatar">'
                f'<rect x="698" y="43" width="194" height="176" rx="7" fill="{base}" stroke="{color}" opacity=".92"/>']
        for r in range(24):
            line = "".join(chars[pixels[r*34+c] * (len(chars)-1) // 255] for c in range(34))
            rows.append(f'<text x="705" y="{55+r*6.9:.1f}" font-size="8.5" '
                        f'textLength="180" lengthAdjust="spacingAndGlyphs" '
                        f'xml:space="preserve" fill="{color}">{escape(line)}</text>')
        rows.append("</g>")
        content = "<!-- AVATAR_START -->\n" + "\n".join(rows) + "\n<!-- AVATAR_END -->"
        new, count = re.subn(r"<!-- AVATAR_START -->.*?<!-- AVATAR_END -->",
                             lambda _: content, text, flags=re.S)
        if count != 1:
            raise ValueError(f"Expected one avatar block in {path.name}")
        write_changed(path, new)


def main():
    now = datetime.now(timezone.utc)
    user = api(f"/users/{USER}")
    # Metrics are authoritative; a failure stops the run before any git commit.
    refresh_metrics(user, now)
    try:
        refresh_avatar(user)
    except (OSError, ValueError, KeyError) as exc:
        # Avatar unavailability must not discard valid metrics or a prior portrait.
        print(f"Avatar unchanged ({type(exc).__name__}).", file=sys.stderr)


if __name__ == "__main__":
    main()
