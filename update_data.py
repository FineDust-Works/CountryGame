#!/usr/bin/env python3
"""나라 열다섯 고개: 데이터 업데이트 스크립트 (Python 3.8+, 추가 설치 없음)

  python update_data.py index.html              인구·GDP 갱신
  python update_data.py index.html --dry-run    바뀔 내용만 확인하고 저장하지 않음
  python update_data.py index.html --wb         기대수명·출산율·도시 인구 비율도 세계은행 값으로 교체
  python update_data.py index.html --fix fix.json   직접 고칠 값 적용 (아래 형식)
  python update_data.py index.html --force      변화 폭이 커서 보류된 값까지 적용

fix.json 예: {"KIR": {"cap": "타라와"}, "NER": {"lang": ["하우사어", "프랑스어"]}}
인구와 GDP를 모두 받으면 화면 아래 "자료"의 기준 연도와 확인일도 함께 갱신합니다.
저장 전에 원본을 index.html.bak 으로 복사합니다.
"""
import argparse, csv, io, json, re, shutil, sys, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

CSV = {
    "pop": "https://raw.githubusercontent.com/datasets/population/main/data/population.csv",
    "gdp": "https://raw.githubusercontent.com/datasets/gdp/main/data/gdp.csv",
}
WB = {"life": "SP.DYN.LE00.IN", "tfr": "SP.DYN.TFRT.IN", "urb": "SP.URB.TOTL.IN.ZS"}
WB_URL = "https://api.worldbank.org/v2/country/all/indicator/{}?format=json&mrnev=1&per_page=500"
LABEL = {"pop": "인구", "gdp": "GDP", "life": "기대수명", "tfr": "합계출산율", "urb": "도시 인구 비율"}
# 한 번에 이만큼 넘게 바뀌면 자료 오류일 수 있어 보류 (비율, urb 만 %p)
LIMIT = {"pop": 0.10, "gdp": 0.40, "life": 0.08, "tfr": 0.30, "urb": 15}
RANGE = {"pop": (100, 3e9), "gdp": (1e6, 1e14), "life": (30, 100), "tfr": (0.3, 10), "urb": (0, 100)}
DIGITS = {"life": 1, "tfr": 2, "urb": 1}
BLOCK = re.compile(r'(<script type="application/json" id="data">)(.*?)(</script>)', re.S)
ASOF = re.compile(r'(<span id="asof">)(.*?)(</span>)', re.S)
KST = timezone(timedelta(hours=9))


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "country-game-updater"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8-sig")


def from_csv(text):
    """나라별로 값이 있는 가장 최근 연도 -> {코드: (값, 연도)}"""
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row["Value"]:
            code, year = row["Country Code"], int(row["Year"])
            if code not in out or year > out[code][1]:
                out[code] = (float(row["Value"]), year)
    return out


def from_wb(text):
    data = json.loads(text)
    if len(data) < 2 or not data[1]:
        raise ValueError("세계은행 응답에 데이터가 없습니다")
    if data[0].get("pages", 1) > 1:
        raise ValueError("세계은행 응답이 여러 쪽으로 나뉘었습니다")
    return {r["countryiso3code"]: (float(r["value"]), int(r["date"]))
            for r in data[1] if r["value"] is not None and r["countryiso3code"]}


def clean(key, value):
    if key == "pop":
        return round(value)
    if key == "gdp":
        return float("%.4g" % value)
    return round(value, DIGITS[key])


def merge(countries, key, latest, force):
    changed, held = [], []
    for c in countries:
        hit = latest.get("XKX" if c["id"] == "UNK" else c["id"])
        if not hit:
            continue
        value, year = clean(key, hit[0]), hit[1]
        old = c.get(key)
        if key == "gdp" and c.get("gy") and year < c["gy"]:
            continue  # 이미 더 최근 값이 들어 있음 (예: 쿠바)
        if value == old:
            if key == "gdp":
                c["gy"] = year
            continue
        lo, hi = RANGE[key]
        diff = 0 if not old else abs(value - old) if key == "urb" else abs(value / old - 1)
        line = f"{c['n']}: {old:,} -> {value:,} ({year}년)" if old is not None else f"{c['n']}: 없음 -> {value:,} ({year}년)"
        if not lo <= value <= hi or (diff > LIMIT[key] and not force):
            held.append(line)
            continue
        c[key] = value
        if key == "gdp":
            c["gy"] = year
        changed.append(line)
    return changed, held


def basis(countries, pop):
    """실제로 들어 있는 값의 기준 연도와 확인일 문구"""
    years = {"인구": Counter(), "GDP": Counter()}
    for c in countries:
        hit = pop.get("XKX" if c["id"] == "UNK" else c["id"])
        if hit and clean("pop", hit[0]) == c["pop"]:  # 보류된 값의 연도는 세지 않음
            years["인구"][hit[1]] += 1
        if c.get("gy"):
            years["GDP"][c["gy"]] += 1
    top = {k: v.most_common(1)[0][0] for k, v in years.items() if v}
    if len(set(top.values())) == 1:
        text = f"대부분 {next(iter(top.values()))}년"
    else:
        text = ", ".join(f"{k} 대부분 {y}년" for k, y in top.items())
    now = datetime.now(KST)
    return f"{text}, {now.year}년 {now.month}월 {now.day}일 확인"


def apply_fix(countries, path):
    by_id = {c["id"]: c for c in countries}
    with open(path, encoding="utf-8") as f:
        fixes = json.load(f)
    lines = []
    for code, values in fixes.items():
        if code not in by_id:
            sys.exit(f"fix 파일 오류: {code} 라는 나라 코드가 없습니다")
        c = by_id[code]
        for key, value in values.items():
            if key not in c or key == "id":
                sys.exit(f"fix 파일 오류: {code} 의 {key} 는 고칠 수 없는 항목입니다. 가능한 항목: {', '.join(k for k in c if k != 'id')}")
            old = c[key]
            num = (int, float)
            if old is not None and not (isinstance(value, type(old)) or isinstance(old, num) and isinstance(value, num)):
                sys.exit(f"fix 파일 오류: {code}.{key} 는 {type(old).__name__} 형식이어야 합니다")
            if old != value:
                lines.append(f"{c['n']} {key}: {old} -> {value}")
                c[key] = value
    return lines


def report(title, lines, show):
    print(f"  {title} {len(lines)}건")
    for line in lines[:show]:
        print("    " + line)
    if len(lines) > show:
        print(f"    ... 외 {len(lines) - show}건 (--all 로 모두 보기)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html")
    ap.add_argument("--wb", action="store_true")
    ap.add_argument("--fix", metavar="JSON")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--all", action="store_true", help="변경 내역을 모두 출력")
    a = ap.parse_args()

    with open(a.html, encoding="utf-8", newline="") as f:
        page = f.read()
    m = BLOCK.search(page)
    if not m:
        sys.exit("이 HTML 에서 게임 데이터를 찾지 못했습니다")
    if not ASOF.search(page):
        sys.exit('이 HTML 에서 데이터 기준 표시(<span id="asof">)를 찾지 못했습니다')
    countries = json.loads(m[2])
    before = json.dumps(countries, sort_keys=True)
    show = 10**6 if a.all else 5

    jobs = [(k, u, from_csv) for k, u in CSV.items()]
    if a.wb:
        jobs += [(k, WB_URL.format(i), from_wb) for k, i in WB.items()]
    failed, sources = 0, {}
    for key, url, parse in jobs:
        print(LABEL[key])
        try:
            latest = parse(fetch(url))
            found = sum(("XKX" if c["id"] == "UNK" else c["id"]) in latest for c in countries)
            if found < 150:
                raise ValueError(f"{found}곳만 있어 자료가 온전하지 않습니다")
        except Exception as e:
            print(f"  실패, 기존 값을 유지합니다: {e}")
            failed = 1
            continue
        sources[key] = latest
        changed, held = merge(countries, key, latest, a.force)
        report("변경", changed, show)
        if held:
            report("보류 (변화가 커서 확인 필요)", held, 10**6)
    if a.fix:
        print("직접 수정")
        report("변경", apply_fix(countries, a.fix), 10**6)

    new_page = page
    if json.dumps(countries, sort_keys=True) != before:
        body = json.dumps(countries, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        new_page = page[:m.start(2)] + body + page[m.end(2):]
    if "pop" in sources and "gdp" in sources:
        text = basis(countries, sources["pop"])
        print("데이터 기준\n  " + text)
        new_page = ASOF.sub(lambda s: s[1] + text + s[3], new_page, count=1)

    if new_page == page:
        print("\n바뀐 내용이 없습니다.")
    elif a.dry_run:
        print("\n--dry-run 이라 저장하지 않았습니다.")
    else:
        shutil.copy2(a.html, a.html + ".bak")
        with open(a.html, "w", encoding="utf-8", newline="") as f:
            f.write(new_page)
        print(f"\n저장했습니다: {a.html} (이전 파일: {a.html}.bak)")
    return failed


if __name__ == "__main__":
    sys.exit(main())
