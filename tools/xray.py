#!/usr/bin/env python3
"""Factory X-ray: turn a Band room download and the result repo's Git history into
one self-contained HTML report of how the seats shared the work.

Usage:
    python3 tools/xray.py room.json --repo . --out docs/xray.html

Reads only what the Band download and `git log` already hold. Standard library only.
"""
import argparse
import datetime as dt
import html
import json
import pathlib
import re
import subprocess
from collections import Counter, defaultdict

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SERIES_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
REJECT = re.compile(r"\b(REJECT(ED|S)?|reject(ed|s|ing)?)\b")
ACCEPT = re.compile(r"\bACCEPT(ED|S)?\b")
REPORT = re.compile(r"(stage report|final report|stage \d+ is (done|accepted))", re.I)
MENTION = re.compile(r"@\[\[([^\]]+)\]\]")


def when(stamp):
    return dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone()


def load(path):
    room = json.loads(pathlib.Path(path).read_text())
    msgs = sorted(room["messages"], key=lambda m: m["insertedAt"])
    seats = {}
    for m in msgs:
        if str(m.get("senderType", "")).lower() == "agent" and m.get("senderId"):
            seats.setdefault(m["senderId"], m.get("senderName") or m["senderId"])
    said = [m for m in msgs if str(m.get("senderType", "")).lower() == "agent"
            and m.get("messageType") == "text"]
    return room, msgs, seats, said


def commits(repo):
    try:
        out = subprocess.run(["git", "-C", str(repo), "log", "--format=%an\t%aI\t%h\t%s"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    rows = []
    for line in out.splitlines():
        author, stamp, sha, subject = (line.split("\t", 3) + ["", "", "", ""])[:4]
        rows.append({"author": author, "at": when(stamp), "sha": sha, "subject": subject})
    return rows


def analyse(room_path, repo):
    room, msgs, seats, said = load(room_path)
    names = list(seats.values())
    order = sorted(names)
    color = {n: i for i, n in enumerate(order)}
    edges = Counter()
    events = []
    for m in said:
        src = seats.get(m["senderId"], m.get("senderName"))
        text = str(m.get("content") or "")
        for target in MENTION.findall(text):
            if target in seats and seats[target] != src:
                edges[(src, seats[target])] += 1
        kind = ("reject" if REJECT.search(text) else "accept" if ACCEPT.search(text)
                else "report" if REPORT.search(text) else "message")
        plain = MENTION.sub(lambda g: "@" + seats.get(g.group(1), "someone"), text)
        events.append({"seat": src, "at": when(m["insertedAt"]), "kind": kind,
                       "text": re.sub(r"\s+", " ", plain)[:220]})
    tools = Counter(seats.get(m["senderId"]) for m in msgs
                    if str(m.get("senderType", "")).lower() == "agent"
                    and m.get("messageType") != "text")
    log = commits(repo) if repo else []
    by_author = Counter(c["author"] for c in log)
    start = events[0]["at"] if events else None
    end = events[-1]["at"] if events else None
    return {"room": room.get("room"), "order": order, "color": color, "edges": edges,
            "events": events, "said": Counter(e["seat"] for e in events), "tools": tools,
            "commits": log, "by_author": by_author, "start": start, "end": end}


def esc(s):
    return html.escape(str(s), quote=True)


def fmt_span(a, b):
    if not a or not b:
        return "n/a"
    mins = int((b - a).total_seconds() // 60)
    return f"{mins // 60}h {mins % 60:02d}m"


def bars(title, counts, order, color, unit):
    top = max([counts.get(n, 0) for n in order] + [1])
    rows, h = [], 26
    for i, n in enumerate(order):
        v = counts.get(n, 0)
        w = 0 if v == 0 else max(4, 680 * v / top)
        y = 8 + i * h
        rows.append(
            f'<g class="hit"><title>{esc(n)}: {v} {unit}</title>'
            f'<text x="0" y="{y + 15}" class="lab">{esc(n)}</text>'
            f'<rect x="110" y="{y + 4}" width="{w:.1f}" height="16" rx="4" '
            f'fill="var(--s{color[n]})"/>'
            f'<text x="{110 + w + 8:.1f}" y="{y + 16}" class="val">{v}</text></g>')
    height = 16 + len(order) * h
    return (f'<figure><figcaption>{esc(title)}</figcaption>'
            f'<svg viewBox="0 0 900 {height}" role="img" aria-label="{esc(title)}">'
            f'{"".join(rows)}</svg></figure>')


def timeline(data):
    ev, order, color = data["events"], data["order"], data["color"]
    if not ev:
        return ""
    t0, t1 = data["start"], data["end"]
    span = max((t1 - t0).total_seconds(), 1)
    x0, x1, lane = 110, 880, 34
    X = lambda t: x0 + (x1 - x0) * (t - t0).total_seconds() / span
    parts = []
    hours = int(span // 3600) + 1
    step = 1 if hours <= 12 else 2
    for hh in range(0, hours + 1, step):
        t = t0 + dt.timedelta(hours=hh)
        if t > t1:
            break
        x = X(t)
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="24" y2="{30 + lane * len(order)}" class="grid"/>'
                     f'<text x="{x:.1f}" y="16" class="tick" text-anchor="middle">+{hh} h</text>')
    for i, n in enumerate(order):
        y = 44 + i * lane
        parts.append(f'<text x="0" y="{y + 4}" class="lab">{esc(n)}</text>'
                     f'<line x1="{x0}" x2="{x1}" y1="{y}" y2="{y}" class="lane"/>')
    for e in ev:
        y = 44 + order.index(e["seat"]) * lane
        x = X(e["at"])
        tip = esc(f'{e["seat"]} · {e["at"].strftime("%H:%M")} · {e["kind"]}: {e["text"]}')
        if e["kind"] == "reject":
            mark = (f'<path d="M{x-6:.1f} {y-6}L{x+6:.1f} {y+6}M{x+6:.1f} {y-6}L{x-6:.1f} {y+6}" '
                    f'class="rej"/>')
        elif e["kind"] in ("accept", "report"):
            mark = (f'<path d="M{x:.1f} {y-8}l8 8l-8 8l-8 -8z" class="acc" '
                    f'fill="var(--s{color[e["seat"]]})"/>')
        else:
            mark = f'<circle cx="{x:.1f}" cy="{y}" r="4" fill="var(--s{color[e["seat"]]})" class="dot"/>'
        parts.append(f'<g class="hit"><title>{tip}</title>'
                     f'<rect x="{x-7:.1f}" y="{y-12}" width="14" height="24" fill="transparent"/>{mark}</g>')
    h = 60 + lane * len(order)
    return (f'<figure><figcaption>Every message, by seat, over the run '
            f'(circle = message, diamond = acceptance or stage report, cross = rejection)</figcaption>'
            f'<svg viewBox="0 0 900 {h}" role="img" aria-label="Message timeline by seat">'
            f'{"".join(parts)}</svg></figure>')


def matrix(data):
    order, edges = data["order"], data["edges"]
    top = max(list(edges.values()) + [1])
    head = "".join(f"<th>{esc(n)}</th>" for n in order)
    body = []
    for a in order:
        cells = []
        for b in order:
            v = edges.get((a, b), 0)
            if a == b:
                cells.append('<td class="self">·</td>')
            else:
                alpha = 0 if v == 0 else 0.12 + 0.6 * v / top
                cells.append(f'<td style="background:rgba(37,125,224,{alpha:.2f})" '
                             f'title="{esc(a)} to {esc(b)}: {v} handoffs">{v}</td>')
        body.append(f"<tr><th>{esc(a)}</th>{''.join(cells)}</tr>")
    return (f'<figure><figcaption>Handoffs: who addressed whom by @handle '
            f'(row = sender, column = receiver)</figcaption>'
            f'<table class="matrix"><thead><tr><th>from \\ to</th>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></figure>')


def report(data):
    ev = data["events"]
    rejects = [e for e in ev if e["kind"] == "reject"]
    accepts = [e for e in ev if e["kind"] == "accept"]
    pairs = {tuple(sorted(k)) for k in data["edges"]
             if (k[1], k[0]) in data["edges"]}
    tiles = [("Delivery time", fmt_span(data["start"], data["end"])),
             ("Seats that spoke", str(len(data["said"]))),
             ("Handoffs by @handle", str(sum(data["edges"].values()))),
             ("Two-way seat pairs", str(len(pairs))),
             ("Rejections", str(len(rejects))),
             ("Acceptances", str(len(accepts))),
             ("Commits", str(len(data["commits"])))]
    tile_html = "".join(f'<div class="tile"><div class="k">{esc(k)}</div>'
                        f'<div class="v">{esc(v)}</div></div>' for k, v in tiles)
    caught = "".join(
        f'<tr><td>{e["at"].strftime("%H:%M")}</td><td>{esc(e["seat"])}</td><td>{esc(e["text"])}</td></tr>'
        for e in rejects) or '<tr><td colspan="3">No rejections recorded.</td></tr>'
    commit_rows = "".join(
        f'<tr><td>{c["at"].strftime("%H:%M")}</td><td>{esc(c["author"])}</td>'
        f'<td><code>{esc(c["sha"])}</code></td><td>{esc(c["subject"])}</td></tr>'
        for c in reversed(data["commits"]))
    order = data["order"]
    authors = sorted(data["by_author"])
    acolor = {a: data["color"].get(a, len(order) + i) % 8 for i, a in enumerate(authors)}
    legend = "".join(f'<span class="key"><i style="background:var(--s{data["color"][n]})"></i>{esc(n)}</span>'
                     for n in order)
    css_vars = "".join(f"--s{i}:{c};" for i, c in enumerate(SERIES))
    css_dark = "".join(f"--s{i}:{c};" for i, c in enumerate(SERIES_DARK))
    title = (data["room"] or {}).get("name") if isinstance(data["room"], dict) else None
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Factory X-ray{(' · ' + esc(title)) if title else ''}</title>
<style>
.viz-root{{color-scheme:light;--bg:#fff;--surface:#f6f6f4;--ink:#191919;--ink2:#666;--grid:#e3e3e0;{css_vars}}}
@media (prefers-color-scheme:dark){{.viz-root{{color-scheme:dark;--bg:#191919;--surface:#222;--ink:#efefef;--ink2:#9c9c9c;--grid:#333;{css_dark}}}}}
body{{margin:0}}
.viz-root{{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;padding:32px;max-width:1000px;margin:auto}}
h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:18px;margin:36px 0 8px}}
.sub{{color:var(--ink2);margin:0 0 24px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}}
.tile{{background:var(--surface);border-radius:8px;padding:12px 14px}}
.tile .k{{color:var(--ink2);font-size:13px}} .tile .v{{font-size:24px;font-weight:600}}
figure{{margin:16px 0}} figcaption{{color:var(--ink2);font-size:13px;margin-bottom:8px}}
svg{{width:100%;height:auto;overflow:visible}}
svg .lab{{fill:var(--ink);font-size:13px}} svg .val,svg .tick{{fill:var(--ink2);font-size:12px}}
svg .grid{{stroke:var(--grid);stroke-width:1}} svg .lane{{stroke:var(--grid);stroke-width:1}}
svg .rej{{stroke:#ec4647;stroke-width:2.5;stroke-linecap:round}}
svg .acc,svg .dot{{stroke:var(--bg);stroke-width:2}}
svg .hit:hover .dot,svg .hit:hover .acc{{stroke:var(--ink)}}
.keys{{display:flex;flex-wrap:wrap;gap:14px;font-size:13px;color:var(--ink2)}}
.key i{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:-1px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}}
.matrix td{{text-align:center;font-variant-numeric:tabular-nums}} .matrix td.self{{color:var(--ink2)}}
code{{font-size:12px}} details{{margin-top:8px}} summary{{cursor:pointer;color:var(--ink2)}}
</style></head>
<body><main class="viz-root">
<h1>Factory X-ray</h1>
<p class="sub">How the five seats shared the work, read straight from the Band room download and the result repository's Git history. Nothing here is hand-entered.</p>
<div class="tiles">{tile_html}</div>
<h2>Who did the work</h2>
<div class="keys">{legend}</div>
{bars("Messages each seat sent in the room", data["said"], order, data["color"], "messages")}
{bars("Tool calls each seat made (commands, file edits, checks)", data["tools"], order, data["color"], "tool calls")}
<h2>How work moved between seats</h2>
{matrix(data)}
<h2>The run, minute by minute</h2>
{timeline(data)}
<h2>Bad work caught</h2>
<table><thead><tr><th>Time</th><th>Seat</th><th>Rejection</th></tr></thead><tbody>{caught}</tbody></table>
<h2>Commits</h2>
<details><summary>{len(data["commits"])} commits, newest first</summary>
<table><thead><tr><th>Time</th><th>Author</th><th>Commit</th><th>Message</th></tr></thead><tbody>{commit_rows}</tbody></table>
</details>
</main></body></html>
"""


def summary_md(data):
    lines = [f"- Delivery time (first to last seat message): {fmt_span(data['start'], data['end'])}",
             f"- Handoffs by @handle: {sum(data['edges'].values())}",
             f"- Rejections: {sum(1 for e in data['events'] if e['kind'] == 'reject')}, "
             f"acceptances: {sum(1 for e in data['events'] if e['kind'] == 'accept')}",
             f"- Commits: {len(data['commits'])}"]
    lines += [f"- {n}: {data['said'].get(n, 0)} messages, {data['tools'].get(n, 0)} tool calls"
              for n in data["order"]]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("room")
    ap.add_argument("--repo", default=None)
    ap.add_argument("--out", default="docs/xray.html")
    args = ap.parse_args()
    data = analyse(args.room, args.repo)
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report(data))
    print(summary_md(data))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
