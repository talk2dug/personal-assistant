"""Build the local Actobotics STEP library (D:\\CAD\\Actobotics) for the Quest rover builder.

Jack, 2026-10-13: "I want to look at creating a 3D model builder using Actobotics parts ... I want
this to live in the quest." Actobotics was discontinued in 2023, but ServoCity still serves every
part's STEP zip, and a 2015 GitHub mirror (develar/actobotics-parts, 847 parts) covers most of them.

    python scripts/actobotics_library.py develar     unpack the GitHub mirror zip into step/<part>/
    python scripts/actobotics_library.py plan        what's still missing, from the parts CSV
    python scripts/actobotics_library.py servocity   fetch those from ServoCity, 10 s apart

ServoCity's robots.txt asks AI agents for Crawl-delay: 10 and disallows /search.php -- this only
fetches /content/... download links, never search, and waits 10 s between requests.

Layout: D:\\CAD\\Actobotics\\step\\<part_number>\\*.step   (one folder per part: assemblies have several)
        D:\\CAD\\Actobotics\\parts.csv                       part_number,name,category,step_url,source
        D:\\CAD\\Actobotics\\fetch_log.csv                   what came from where
"""
import csv
import io
import re
import sys
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(r"D:\CAD\Actobotics")
STEP = ROOT / "step"
CSV = ROOT / "parts.csv"
LOG = ROOT / "fetch_log.csv"
DEVELAR_ZIP = ROOT / "sources" / "develar-actobotics-parts.zip"
CRAWL_DELAY = 10.0
UA = "Jarvis personal CAD library fetch (owner: Jack Swayze; respects Crawl-delay 10)"
STEP_EXT = (".step", ".stp")
# Parts in the kit BOMs (Mantis 4WD/6WD/Mini, Nomad, Agent 390): always fetched fresh from
# ServoCity, since the 2015 mirror may hold an older revision.
KIT_PARTS_FILE = ROOT / "kit_parts.txt"


def part_of(name: str) -> str | None:
    m = re.match(r"(\d{5,6})", Path(name).name)
    return m.group(1) if m else None


def log(part: str, source: str, files: int, note: str = "") -> None:
    new = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["part_number", "source", "files", "note", "at"])
        w.writerow([part, source, files, note, time.strftime("%Y-%m-%d %H:%M:%S")])


def extract_steps(zf: zipfile.ZipFile, part: str, members=None) -> int:
    """Every STEP in the zip (or the given members) into step/<part>/, flattened."""
    out = STEP / part
    n = 0
    for info in members or zf.infolist():
        if info.is_dir() or not info.filename.lower().endswith(STEP_EXT):
            continue
        out.mkdir(parents=True, exist_ok=True)
        target = out / Path(info.filename).name
        target.write_bytes(zf.read(info))
        n += 1
    return n


def develar() -> None:
    with zipfile.ZipFile(DEVELAR_ZIP) as zf:
        by_part: dict[str, list] = {}
        for info in zf.infolist():
            if info.filename.lower().endswith(STEP_EXT):
                part = part_of(info.filename)
                if part:
                    by_part.setdefault(part, []).append(info)
        for part, members in sorted(by_part.items()):
            if (STEP / part).exists():
                continue
            log(part, "github develar 2015", extract_steps(zf, part, members))
    print(f"develar: {len(by_part)} parts with STEP files; library now has {len(list(STEP.iterdir()))} parts")


def wanted() -> list[dict]:
    rows = list(csv.DictReader(CSV.open(encoding="utf-8")))
    kit = set(KIT_PARTS_FILE.read_text().split()) if KIT_PARTS_FILE.exists() else set()
    have = {p.name for p in STEP.iterdir()} if STEP.exists() else set()
    fetched = set()
    if LOG.exists():
        fetched = {r["part_number"] for r in csv.DictReader(LOG.open(encoding="utf-8")) if r["source"].startswith("servocity")}
    todo = []
    for r in rows:
        url = r["step_url"].strip()
        if "servocity.com" not in url or r["part_number"] in fetched:
            continue
        if r["part_number"] not in have or r["part_number"] in kit:
            todo.append(r)
    return todo


def plan() -> None:
    todo = wanted()
    print(f"{len(todo)} parts to fetch from ServoCity (~{len(todo) * CRAWL_DELAY / 60:.0f} min at {CRAWL_DELAY:.0f} s apart)")


def servocity() -> None:
    todo = wanted()
    print(f"fetching {len(todo)} parts from ServoCity, {CRAWL_DELAY:.0f} s apart", flush=True)
    with httpx.Client(headers={"User-Agent": UA}, timeout=60, follow_redirects=True) as http:
        for i, r in enumerate(todo, 1):
            part, url = r["part_number"], r["step_url"].strip()
            started = time.monotonic()
            try:
                resp = http.get(url)
                if resp.status_code != 200:
                    log(part, "servocity", 0, f"HTTP {resp.status_code}")
                elif resp.content[:2] == b"PK":
                    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                        if (STEP / part).exists():
                            for old in (STEP / part).iterdir():
                                old.unlink()
                        log(part, "servocity", extract_steps(zf, part), url)
                else:
                    log(part, "servocity", 0, "not a zip")
            except Exception as e:  # noqa: BLE001 -- note it and carry on
                log(part, "servocity", 0, f"{type(e).__name__}: {e}"[:200])
            if i % 25 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
            time.sleep(max(0.0, CRAWL_DELAY - (time.monotonic() - started)))
    print("done", flush=True)


if __name__ == "__main__":
    {"develar": develar, "plan": plan, "servocity": servocity}[sys.argv[1]]()
