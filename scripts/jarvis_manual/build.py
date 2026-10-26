"""Build the Jarvis Manual web page from the Obsidian note (the note is the source of truth).

Usage: python scripts/jarvis_manual/build.py "D:/Obsidian/Jarvis/00-About Me/Jarvis Manual.md" out.html
then publish out.html to the same artifact: https://claude.ai/artifact/VjXjVrh7N3M3hF1hiEjEFT
"""
import html
import re
import sys
from pathlib import Path

SRC = Path(sys.argv[1])
OUT = Path(sys.argv[2])
TEMPLATE = Path(__file__).with_name("template.html")

text = SRC.read_text(encoding="utf-8")
lines = text.splitlines()


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def inline(s):
    s = html.escape(s, quote=False)
    s = re.sub(r"\[\[#([^\]]+)\]\]", lambda m: f'<a href="#{slug(m.group(1))}">{m.group(1)}</a>', s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    # spoken phrases: "..." (straight quotes) become say-chips
    s = re.sub(r'\*\*"([^"]+)"\*\*', r'<q class="say">\1</q>', s)
    s = re.sub(r'(?<![\w=])"([^"<>]{2,80})"', r'<q class="say">\1</q>', s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', s)
    return s


body, toc = [], []
i = 0
in_section = False
skip_contents = False
while i < len(lines):
    ln = lines[i]
    if ln.startswith("# "):
        i += 1
        continue
    if ln.startswith("**Contents**"):
        skip_contents = True
        i += 1
        continue
    if skip_contents:
        if ln.strip().startswith(tuple(f"{n}." for n in range(1, 30))) or not ln.strip():
            i += 1
            continue
        skip_contents = False
    if ln.strip() == "---":
        i += 1
        continue
    if ln.startswith("## "):
        title = ln[3:].strip()
        sid = slug(title)
        num, _, name = title.partition(". ")
        toc.append((sid, num, name or title))
        if in_section:
            body.append("</section>")
        body.append(f'<section id="{sid}" class="chapter"><h2><span class="num">{html.escape(num)}</span>{inline(name or title)}</h2>')
        in_section = True
        i += 1
        continue
    if ln.startswith("### "):
        body.append(f"<h3>{inline(ln[4:].strip())}</h3>")
        i += 1
        continue
    if ln.startswith("> "):
        block = []
        while i < len(lines) and lines[i].startswith(">"):
            block.append(lines[i][1:].strip())
            i += 1
        body.append(f'<aside class="note">{inline(" ".join(block))}</aside>')
        continue
    if ln.startswith("|"):
        rows = []
        while i < len(lines) and lines[i].startswith("|"):
            rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
            i += 1
        head, rest = rows[0], [r for r in rows[1:] if not all(re.fullmatch(r":?-+:?", c) for c in r)]
        t = ['<div class="table"><table><thead><tr>' + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"]
        for r in rest:
            t.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
        t.append("</tbody></table></div>")
        body.append("".join(t))
        continue
    m = re.match(r"^(\s*)(-|\d+\.) (.*)", ln)
    if m:
        ordered = m.group(2) != "-"
        items = []
        while i < len(lines):
            mm = re.match(r"^(\s*)(-|\d+\.) (.*)", lines[i])
            if not mm:
                if lines[i].startswith("  ") and lines[i].strip() and items:
                    items[-1] = (items[-1][0], items[-1][1] + " " + lines[i].strip())
                    i += 1
                    continue
                break
            items.append((len(mm.group(1)), mm.group(3)))
            i += 1
        tag = "ol" if ordered else "ul"
        out, open_sub = [f"<{tag}>"], False
        for k, (ind, txt) in enumerate(items):
            if ind < 2:
                if open_sub:
                    out.append("</li></ul>")
                    open_sub = False
                if k:
                    out.append("</li>")
                out.append(f"<li>{inline(txt)}")
            else:
                out.append("</li>" if open_sub else "<ul>")
                open_sub = True
                out.append(f"<li>{inline(txt)}")
        if open_sub:
            out.append("</li></ul>")
        out.append(f"</li></{tag}>")
        body.append("".join(out))
        continue
    if ln.strip():
        para = [ln.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|\||>|\s*-|\s*\d+\.|---)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        p = " ".join(para)
        cls = ' class="lede"' if p.startswith("How to use every part") else (' class="foot"' if p.startswith("*Kept current") else "")
        body.append(f"<p{cls}>{inline(p)}</p>")
        continue
    i += 1
if in_section:
    body.append("</section>")

nav = "".join(f'<li><a href="#{sid}"><span class="num">{html.escape(num)}</span>{html.escape(name)}</a></li>' for sid, num, name in toc)
page = TEMPLATE.read_text(encoding="utf-8").replace("{{NAV}}", nav).replace("{{BODY}}", "\n".join(body))
OUT.write_text(page, encoding="utf-8")
print("chapters", len(toc), "bytes", len(page))
