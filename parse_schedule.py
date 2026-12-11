#!/usr/bin/env python3
"""Достаёт занятия одного преподавателя из PDF-расписания (rasp.vksit.ru/spo.pdf) в schedule.json."""
import re, sys, json, urllib.request, tempfile, os
import pdfplumber

TEACHER = sys.argv[1] if len(sys.argv) > 1 else "Секретарев"
OUT = sys.argv[2] if len(sys.argv) > 2 else "schedule.json"
SOURCES = sys.argv[3:] or ["https://rasp.vksit.ru/spo.pdf", "https://rasp.vksit.ru/npo.pdf"]

TIMES_BY_BUILDING = {}
PAIR_TIMES = {1: ("8:30", "10:00"), 2: ("10:10", "11:40"), 3: ("12:10", "13:40"),
              4: ("13:50", "15:20"), 5: ("15:40", "17:10"), 6: ("17:20", "18:50")}
TEACH_RE = re.compile(r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)? ?[А-ЯЁ]\.[А-ЯЁ]\.")
GROUP_RE = re.compile(r"^[А-ЯЁ]{2,5}-\d{3}[а-яё]*$")
ROOM_RE = re.compile(r"СЗ/\d|\d{1,3}/\d|\d{1,2} цех|Акт\. ?[Зз]ал")
DAYS = {"понедельник": "Пн", "вторник": "Вт", "среда": "Ср", "четверг": "Чт",
        "пятница": "Пт", "суббота": "Сб", "воскресенье": "Вс"}


def get_runs(page):
    """Символы в порядке потока PDF -> цельные текстовые куски (ячейки не перемешиваются)."""
    runs, cur = [], []
    for c in page.chars:
        if cur:
            l = cur[-1]
            if abs(c["top"] - l["top"]) > 1.0 or c["x0"] < l["x0"] - 1 or c["x0"] - l["x1"] > 3:
                runs.append(cur); cur = []
        cur.append(c)
    if cur: runs.append(cur)
    return runs


def tokens_of_run(run):
    """Режем кусок на токены: преподаватели / (дисциплина, аудитория). Возвращает [(kind, text, x0, x1)]."""
    s = "".join(c["text"] for c in run)
    xs0 = [c["x0"] for c in run]; xs1 = [c["x1"] for c in run]
    out = []
    # 1) преподаватели
    pos = 0
    for m in TEACH_RE.finditer(s):
        out.append(("T", re.sub(r"\s+", " ", m.group()), xs0[m.start()], xs1[m.end() - 1]))
    if out:
        return out
    return out


def disc_tokens(chars):
    """chars: символы строки (по порядку потока). -> [(disc, room, x0_disc, x1_room)]"""
    s = "".join(c["text"] for c in chars)
    n = len(s); out = []; i = 0; buf_start = None; buf = ""
    while i < n:
        m = ROOM_RE.match(s, i)
        if m and buf.strip():
            out.append((buf.strip(), m.group(), chars[buf_start]["x0"], chars[m.end() - 1]["x1"]))
            buf = ""; buf_start = None; i = m.end(); continue
        if m and not buf.strip():
            # аудитория без названия: пропускаем
            i = m.end(); continue
        ch = s[i]
        if ch == "Д" and buf.strip():
            nxt = s[i + 1:].lstrip()[:1]
            is_dcg = s[i:i + 3] == "ДЦГ"
            in_word = buf.endswith("Пи") and s[i:i + 3] == "ДИС"      # ПиДИС
            digit_ok = (not nxt.isdigit()) or (not buf.endswith("ТРиЗБ"))
            if not nxt.islower() and digit_ok and not is_dcg and not in_word:
                out.append((buf.strip(), "Д", chars[buf_start]["x0"], chars[i]["x1"]))
                buf = ""; buf_start = None; i += 1; continue
        if buf_start is None and ch.strip():
            buf_start = i
        if buf_start is not None:
            buf += ch
        i += 1
    if buf.strip():
        out.append((buf.strip(), "", chars[buf_start]["x0"], chars[-1]["x1"]))
    return out

def parse_page(page):
    runs = get_runs(page)
    R = []
    for r in runs:
        t = "".join(c["text"] for c in r).strip()
        if t: R.append(dict(t=t, x0=r[0]["x0"], x1=r[-1]["x1"], top=r[0]["top"], run=r))
    title = next((r["t"] for r in R if r["t"].startswith("на ") and "г." in r["t"]), "")
    m = re.search(r"(\d\d)\.(\d\d)\.(\d{4}).*\((\w+)\)", title)
    if not m: return None
    date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    wd = DAYS.get(m.group(4), m.group(4))
    bm = re.search(r"(\d)\s*КОРПУС", title)
    building = int(bm.group(1)) if bm else None
    # блоки по заголовкам групп
    heads = [r for r in R if GROUP_RE.match(r["t"]) and r["top"] > 100]
    ytops = sorted({round(r["top"]) for r in heads})
    blocks = []
    for yt in ytops:
        hs = sorted([h for h in heads if abs(h["top"] - yt) < 2], key=lambda h: h["x0"])
        blocks.append(dict(top=min(h["top"] for h in hs), heads=hs))
    # номера уроков слева
    lab = [r for r in R if r["x0"] < 70 and re.fullmatch(r"\d{1,2}", r["t"]) and r["x0"] > 62 and r["top"] > 125]
    lab.sort(key=lambda r: r["top"])
    # урок 1..12 для каждого блока
    for bi, b in enumerate(blocks):
        nxt = blocks[bi + 1]["top"] if bi + 1 < len(blocks) else 1e9
        ls = {}
        for l in lab:
            if b["top"] < l["top"] < nxt:
                ls[int(l["t"])] = l["top"]
        b["lessons"] = ls
        b["bottom"] = nxt
        tl = sorted([r for r in R if r["x0"] < 100 and b["top"] < r["top"] < nxt
                     and re.fullmatch(r"\d{1,2}:\d\d-\d{1,2}:\d\d", r["t"])], key=lambda r: r["top"])
        b["times"] = {i + 1: tuple(t["t"].split("-")) for i, t in enumerate(tl)} if len(tl) == 6 else {}
        if b["times"]: TIMES_BY_BUILDING[building] = b["times"]
    lessons, notes = [], []
    for bi, b in enumerate(blocks):
        hs = b["heads"]; Ls = [h["x0"] for h in hs]
        W = (Ls[-1] - Ls[0]) / (len(Ls) - 1) if len(Ls) > 1 else 78.5
        grid = []  # (x, gi, k)
        for gi, L in enumerate(Ls):
            grid += [(L, gi, 0), (L + W / 2, gi, 1)]
        def cell(x0):
            return min(grid, key=lambda g: abs(g[0] - x0))
        def lesson_of(top):
            best = min(b["lessons"].items(), key=lambda kv: abs(kv[1] - top))
            return best[0] if abs(best[1] - top) < 4.5 else None
        disc_cells, teach = {}, []
        rows = {}
        for r in R:
            if not (b["top"] + 5 < r["top"] < b["bottom"] - 0.1) or r["x0"] < 100: continue
            j = lesson_of(r["top"])
            if j is None: continue
            pair = (j + 1) // 2
            if j % 2 == 0:
                for tk in tokens_of_run(r["run"]):
                    if tk[0] == "T":
                        _, name, x0, x1 = tk
                        _, gi, k = cell(x0)
                        teach.append((pair, gi, k, name, x0))
            else:
                if re.match(r"^(Обед|до \d|\d{1,2}:\d\d)", r["t"]): continue   # обеденный перерыв
                rows.setdefault(j, []).append(r["run"])
        disc_alt = {}
        for j, rr in rows.items():
            pair = (j + 1) // 2
            orders = (
                ("x", [c for run in sorted(rr, key=lambda run: run[0]["x0"]) for c in run]),
                ("s", [c for run in rr for c in run]),            # порядок потока PDF
            )
            for tag, chars in orders:
                target = disc_cells if tag == "x" else disc_alt
                for disc, room, dx0, rx1 in disc_tokens(chars):
                    _, gi, k = cell(dx0)
                    whole = k == 0 and rx1 > Ls[gi] + 0.72 * W
                    target.setdefault((pair, gi, k), []).append((disc, room, whole))
        for key, v in disc_alt.items():
            disc_cells.setdefault(key, v)
        for pair, gi, k, name, x0 in teach:
            if TEACHER.lower() not in name.lower(): continue
            dl = disc_cells.get((pair, gi, k), [])
            disc, room, whole = dl[0] if dl else ("?", "", False)
            # подгруппа: если есть соседняя половина в этой ячейке -> подгруппа
            other = (pair, gi, 1 - k)
            has_other = other in disc_cells or any(t[0] == pair and t[1] == gi and t[2] == 1 - k for t in teach)
            sub = None if (whole or not has_other) else k + 1
            if disc.startswith("Обед"): continue
            st, en = (b["times"] or TIMES_BY_BUILDING.get(building) or PAIR_TIMES)[pair]
            lessons.append(dict(date=date, weekday=wd, building=building, pair=pair,
                                start=st, end=en,
                                group=hs[gi]["t"], subgroup=sub,
                                discipline=disc.strip(), room=room, teacher=name))
    # свободные текстовые блоки (экзамены, защиты) с фамилией
    for r in R:
        if TEACHER.lower() in r["t"].lower() and len(r["t"]) > 20 and not TEACH_RE.fullmatch(r["t"]):
            notes.append(dict(date=date, weekday=wd, building=building, text=r["t"]))
    return date, lessons, notes


def merge(lessons):
    """Склеиваем подряд идущие пары с тем же предметом/группой/аудиторией не будем — оставляем по парам."""
    def key(l):
        h, m = l["start"].split(":")
        return (l["date"], int(h) * 60 + int(m), l["building"] or 0, l["group"])
    lessons.sort(key=key)
    return lessons


def fetch(src):
    if not src.startswith("http"): return src
    path = os.path.join(tempfile.gettempdir(), os.path.basename(src))
    req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
    open(path, "wb").write(urllib.request.urlopen(req, timeout=60).read())
    return path


def main():
    all_l, all_n, dates, errors = [], [], set(), []
    for src in SOURCES:
        try:
            path = fetch(src)
            with pdfplumber.open(path) as pdf:
                for p in pdf.pages:
                    res = parse_page(p)
                    if not res: continue
                    d, ls, ns = res
                    dates.add(d); all_l += ls; all_n += ns
        except Exception as e:      # один корпус недоступен — остальные всё равно сохраняем
            errors.append(f"{src}: {e}")
    if not all_l and errors:
        raise SystemExit("\n".join(errors))
    data = dict(teacher=TEACHER, dates=sorted(dates), lessons=merge(all_l), notes=all_n, errors=errors)
    json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for l in data["lessons"]:
        print(l["date"], l["weekday"], f"к{l['building']}", l["pair"], l["start"], l["group"], l["subgroup"], "|", l["discipline"], "|", l["room"])
    for n in data["notes"]: print("NOTE", n)
    for e in errors: print("ERROR", e)


if __name__ == "__main__":
    main()
