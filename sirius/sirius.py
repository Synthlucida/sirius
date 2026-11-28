#!/usr/bin/env python3
"""
Sirius – denní seznam tracků z https://siriuswarp.com/ (DI.FM Tracks Log).

Co dělá:
  1. stáhne historii přehraných tracků pro vybrané kanály (stránkuje zpět do minulosti),
  2. sloučí je s data.json (pro případ, že web vrací jen omezený počet stránek),
  3. vygeneruje index.html: unikátní tracky za posledních 24 h podle kanálů
     + odkaz na YouTube vyhledávání + tlačítko "Kopírovat odkaz".

Spouští se z GitHub Actions (.github/workflows/sirius.yml), jde ale i ručně:
    pip install requests beautifulsoup4
    python sirius/sirius.py
"""
import html
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- nastavení
BASE = "https://siriuswarp.com/Default.aspx"

# id kanálu na siriuswarp.com -> název. 0 = všechny kanály DI.FM najednou.
# Chceš jen vybrané? Např. {3: "Chillout", 12: "Ambient", 285: "Psybient"}
CHANNELS = {0: "Vše"}

HOURS = 24            # okno, které se zobrazí na stránce
RETENTION_DAYS = 7    # jak dlouho držet data v data.json
MAX_PAGES = 10        # web ukazuje jen 10 stránek (~270 tracků na kanál), víc nebereme
DELAY = 1.0           # pauza mezi požadavky (s) – ať web nezatěžujeme

HERE = Path(__file__).resolve().parent
DATA_FILE = HERE / "data.json"
OUT_FILE = HERE / "index.html"

MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}


# ---------------------------------------------------------------- stahování
def parse_dt(text):
    """'28/Nov/2026 11:39' -> datetime (nezávisle na locale)."""
    m = re.match(r"(\d{1,2})/(\w{3})/(\d{4}) (\d{1,2}):(\d{2})", text.strip())
    if not m or m[2] not in MONTHS:
        return None
    return datetime(int(m[3]), MONTHS[m[2]], int(m[1]), int(m[4]), int(m[5]))


def parse_rows(page_html):
    soup = BeautifulSoup(page_html, "html.parser")
    rows = []
    for tr in soup.select("table tr"):
        td = tr.find_all("td")
        if len(td) < 7:
            continue
        dt = parse_dt(td[2].get_text(" ", strip=True))
        if not dt:
            continue
        rows.append({
            "artist": td[0].get_text(" ", strip=True),
            "title": td[1].get_text(" ", strip=True),
            "dt": dt,
            "channel": td[6].get_text(" ", strip=True),
        })
    return rows


def fetch_page(session, channel, page):
    for attempt in range(3):
        try:
            r = session.get(BASE, params={"channel": channel, "page": page}, timeout=30)
            r.raise_for_status()
            return parse_rows(r.text)
        except requests.RequestException as e:
            print(f"  chyba ({e}), pokus {attempt + 1}/3", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    return []


def collect(session):
    first = {}
    for ch in CHANNELS:
        first[ch] = fetch_page(session, ch, 1)
        time.sleep(DELAY)

    everything = [r for rows in first.values() for r in rows]
    if not everything:
        sys.exit("Z webu se nepodařilo načíst žádné tracky – změnil se web, nebo je nedostupný?")

    newest = max(r["dt"] for r in everything)
    cutoff = newest - timedelta(hours=HOURS)

    collected = []
    for ch, name in CHANNELS.items():
        reached = False
        for page in range(1, MAX_PAGES + 1):
            if page == 1:
                rows = first[ch]
            else:
                time.sleep(DELAY)
                rows = fetch_page(session, ch, page)
            if not rows:
                break
            collected += [r for r in rows if r["dt"] >= cutoff]
            if min(r["dt"] for r in rows) < cutoff:
                reached = True
                break
        print(f"{name}: načteno stránek {page}"
              + ("" if reached else f" (web nedal celých {HOURS} h, bereme, co je k dispozici)"))
    return collected, newest


# ---------------------------------------------------------------- úložiště
def row_key(r):
    return f'{r["channel"]}|{r["artist"]}|{r["title"]}|{r["dt"]:%Y-%m-%dT%H:%M}'


def load_store():
    if not DATA_FILE.exists():
        return {}
    store = {}
    for r in json.loads(DATA_FILE.read_text(encoding="utf-8")):
        r["dt"] = datetime.fromisoformat(r["dt"])
        store[row_key(r)] = r
    return store


def save_store(store):
    rows = sorted(store.values(), key=lambda r: r["dt"], reverse=True)
    DATA_FILE.write_text(
        json.dumps([{**r, "dt": r["dt"].isoformat(timespec="minutes")} for r in rows],
                   ensure_ascii=False, indent=0),
        encoding="utf-8")


# ---------------------------------------------------------------- HTML
def yt_url(artist, title):
    return "https://www.youtube.com/results?search_query=" + quote_plus(f"{artist} {title}")


def build_html(rows, newest):
    groups = {}
    for r in rows:
        g = groups.setdefault(r["channel"], {})
        k = (r["artist"].casefold(), r["title"].casefold())
        t = g.setdefault(k, {"artist": r["artist"], "title": r["title"], "last": r["dt"], "plays": 0})
        t["plays"] += 1
        t["last"] = max(t["last"], r["dt"])

    esc = html.escape
    sections, total = [], 0
    for channel in sorted(groups, key=str.casefold):
        tracks = sorted(groups[channel].values(), key=lambda t: t["last"], reverse=True)
        total += len(tracks)
        items = []
        for t in tracks:
            url = yt_url(t["artist"], t["title"])
            plays = f'<span class="n">{t["plays"]}×</span>' if t["plays"] > 1 else ""
            q = esc(f'{t["artist"]} {t["title"]}'.casefold(), quote=True)
            items.append(
                f'<li data-q="{q}"><time>{t["last"]:%d.%m. %H:%M}</time>'
                f'<span class="t"><b>{esc(t["artist"])}</b> {esc(t["title"])}{plays}</span>'
                f'<span class="a"><a href="{esc(url, quote=True)}" target="_blank" rel="noopener">YouTube</a>'
                f'<button type="button" data-url="{esc(url, quote=True)}">Kopírovat odkaz</button></span></li>')
        sections.append(
            f'<details open><summary>{esc(channel)}<span>{len(tracks)}</span></summary>'
            f'<ul>{"".join(items)}</ul></details>')

    now = datetime.now(timezone.utc)
    meta = (f"Posledních {HOURS} h do {newest:%d.%m.%Y %H:%M} (čas podle siriuswarp.com). "
            f"Unikátních tracků: {total}. Aktualizováno {now:%d.%m.%Y %H:%M} UTC.")
    return (TEMPLATE
            .replace("__META__", esc(meta))
            .replace("__BODY__", "\n".join(sections) or "<p>Žádné tracky v daném okně.</p>"))


TEMPLATE = """<!doctype html>
<html lang="cs">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Sirius – co se hrálo</title>
<style>
:root{--bg:#eef2f5;--card:#f8fafb;--ink:#14202b;--muted:#5b6b79;--line:#cdd8e0;--accent:#0b5d8a}
@media (prefers-color-scheme:dark){:root{--bg:#0f171d;--card:#142029;--ink:#e3ecf2;--muted:#8aa0b0;--line:#243541;--accent:#6cc0ee}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:56rem;margin:0 auto;padding:1.5rem 1rem 4rem}
h1{font-size:1.6rem;margin:0 0 .25rem;font-weight:650}
.meta{color:var(--muted);font-size:.9rem;margin:0 0 .5rem}
.filter{position:sticky;top:0;z-index:1;background:var(--bg);padding:.6rem 0}
input{width:100%;font:inherit;padding:.6rem .8rem;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--ink)}
details{border-top:1px solid var(--line)}
summary{cursor:pointer;padding:.8rem 0;font-weight:600}
summary span{color:var(--muted);font-weight:400;margin-left:.5rem}
ul{list-style:none;margin:0 0 1rem;padding:0}
li{display:grid;grid-template-columns:6rem 1fr auto;gap:.75rem;align-items:center;padding:.45rem 0;border-bottom:1px solid var(--line)}
time{color:var(--muted);font-variant-numeric:tabular-nums;font-size:.85rem}
.t b{font-weight:600}
.n{color:var(--muted);font-size:.8rem;margin-left:.5rem}
.a{display:flex;gap:.4rem}
.a a,.a button{font:inherit;font-size:.85rem;padding:.3rem .65rem;border-radius:6px;border:1px solid var(--accent);color:var(--accent);background:transparent;text-decoration:none;cursor:pointer}
.a a{background:var(--accent);color:var(--bg)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media (max-width:560px){li{grid-template-columns:1fr auto}time{grid-column:1/-1}}
</style>
</head>
<body>
<main>
<h1>Sirius – co se hrálo</h1>
<p class="meta">__META__</p>
<div class="filter"><input id="q" type="search" placeholder="Filtrovat podle interpreta nebo názvu" aria-label="Filtr"></div>
__BODY__
</main>
<script>
const q = document.getElementById('q');
q.addEventListener('input', () => {
  const s = q.value.trim().toLowerCase();
  document.querySelectorAll('details').forEach(d => {
    let shown = 0;
    d.querySelectorAll('li').forEach(li => {
      const ok = !s || li.dataset.q.includes(s);
      li.hidden = !ok; if (ok) shown++;
    });
    d.hidden = shown === 0;
  });
});
function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  const ta = document.createElement('textarea');
  ta.value = text; document.body.appendChild(ta); ta.select();
  document.execCommand('copy'); ta.remove();
  return Promise.resolve();
}
document.addEventListener('click', e => {
  const b = e.target.closest('button[data-url]');
  if (!b) return;
  copyText(b.dataset.url).then(() => {
    const old = b.textContent; b.textContent = 'Zkopírováno';
    setTimeout(() => { b.textContent = old; }, 1500);
  });
});
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- main
def main():
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; sirius-daily/1.0)"

    collected, newest = collect(session)

    store = load_store()
    for r in collected:
        store[row_key(r)] = r
    keep_from = newest - timedelta(days=RETENTION_DAYS)
    store = {k: r for k, r in store.items() if r["dt"] >= keep_from}
    save_store(store)

    window_from = newest - timedelta(hours=HOURS)
    window = [r for r in store.values() if r["dt"] >= window_from]
    OUT_FILE.write_text(build_html(window, newest), encoding="utf-8")
    print(f"Hotovo: {len(window)} přehrání v okně, zapsáno {OUT_FILE.name}")


if __name__ == "__main__":
    main()
