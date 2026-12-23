#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""プリズム パイプライン

  python3 run.py template                        CSVの列の説明を出す
  python3 run.py seeds                           探索元の一覧
  python3 run.py submit --url URL [--offline]    掲載1件（取得→抽出→物品分解→送客解決）
  python3 run.py decompose --in data/listings.csv --out data/materials.csv
  python3 run.py coverage  --in data/listings.csv
"""
import argparse, csv, io, json, os, urllib.request
from datetime import datetime, timezone
from prism import schema, taxonomy, extract, decompose as dec, monetize, discover, sheet

NOW = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
HERE = os.path.dirname(os.path.abspath(__file__))

def rows_from(p): return list(csv.DictReader(io.StringIO(open(p, encoding="utf-8-sig").read())))
def write_csv(path, cols, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=schema.header(cols)); w.writeheader()
        for r in rows: w.writerow({k: r.get(k, "") for k in schema.header(cols)})
def act_of(r):
    return (r.get("act_group") or taxonomy.MEDIA.get(r.get("media_type",""), {}).get("act")
            or taxonomy.FORMAT_TO_ACT.get(r.get("format",""), "つかう"))
def fetch(url, offline):
    if offline: return f"<html><head><title>{url}</title></head><body>offline sample</body></html>"
    req = urllib.request.Request(url, headers={"User-Agent":"PrismCollector/0.2 (+contact@example.jp)"})
    with urllib.request.urlopen(req, timeout=20) as r: return r.read().decode("utf-8","replace")

def cmd_template(a):
    for name, cols in [("listings",schema.LISTINGS),("materials",schema.MATERIALS),
                       ("affiliate",schema.AFFILIATE),("sources",schema.SOURCES)]:
        write_csv(os.path.join(HERE,"templates",f"{name}_template.csv"), cols, [])
        print(f"■ {name}_template.csv"); print(schema.doc(cols)); print()
    print("語彙：")
    print("  何をしたいか :", " / ".join(taxonomy.ACT_GROUPS))
    print("  メディア種別 :", " / ".join(taxonomy.MEDIA.keys()))
    print("  提供者種別   :", " / ".join(taxonomy.PROVIDER_TYPES))

def cmd_seeds(a):
    cur = None
    for s in discover.SEEDS:
        if s["act"] != cur: cur = s["act"]; print(f"\n■ {cur}")
        print(f"   {s['media']:<11} {s['how']:<18} {s['note']}")

def cmd_submit(a):
    base = extract.from_html(a.url, fetch(a.url, a.offline))
    if a.title: base["title"] = a.title
    feed = extract.feed_for(a.url, base["media_type"], a.freq)
    mats = dec.decompose(text=base.get("description","")+" "+base.get("title",""),
        fmt=base["media_type"], field=a.field or "", topics=(a.topics or "").split("|"),
        act_group=a.act or base["act_group"], media_type=base["media_type"], far=a.far, outdoor=a.outdoor)
    listing = dict(id=a.id or 0, url=a.url, title=base["title"], provider=base["provider"],
        media_type=base["media_type"], act_group=a.act or base["act_group"], field=a.field or "",
        region_pref=a.pref or "", region_city=a.city or "", description=base.get("description",""),
        source_feed=feed["url"], status="needs_review", updated_at=NOW())
    print(f"■ 掲載候補  {listing['title'][:50]}")
    print(f"   媒体 {listing['media_type']} / 何をしたいか {listing['act_group']}")
    print(f"   更新監視 {feed['source_type']}（{feed['cadence']}） {feed['url'][:70]}")
    print(f"\n■ 物品分解  {len(mats)}点（毎回いるもの {sum(1 for m in mats if m['consumable'])}点）")
    for m in mats:
        r = monetize.goods_links(m, listing["region_pref"] + listing["region_city"])
        tag = "毎回" if m["consumable"] else "再利用"
        sub = f"／代用: {m['substitute']}" if m["substitute"] else ""
        dest = "／".join(r["links"].keys()) if not r["gated"] else f"× {r['reason']}"
        print(f"   [{m['category']}/{tag}] {m['name']}  {m['band']}{sub}")
        print(f"        → {dest}")
    t = monetize.travel_links(listing)
    if t and not t["gated"]: print(f"\n■ 旅行  宿泊・周辺 → {'／'.join(t['links'].keys())}")
    print("\n" + monetize.DISCLOSURE["goods"])
    print("※ status=needs_review。提供者が確認するまで公開しない。")
    if a.csv:
        write_csv(a.csv, schema.LISTINGS, [listing])
        print(f"→ {a.csv} に1行書き出しました。data/listings.csv に貼り足してください。")

# ── スプレッドシートの読み取り ─────────────────────────────
# 「ウェブに公開」で出る、タブごとのCSVリンクを読む（LISTINGS_CSV_URL / STREAM_CSV_URL）。
# シートIDで読む方式（SHEET_ID）は、ファイル全体を「リンクを知っている全員」に共有しないと
# 401 になる。同じファイルに「みんなの声」があるので、その共有はしない。
CSV_ENV  = {"listings": "LISTINGS_CSV_URL", "stream": "STREAM_CSV_URL"}
MUST_COL = {"listings": ("url", "title", "provider"), "stream": ("listing_id", "published_at")}
JA_NAME  = {"listings": "listings", "stream": "stream"}

class SheetError(Exception): pass

def read_sheet(kind, sid="", name=""):
    """kind = 'listings' か 'stream'。行のリストを返す。読めなければ SheetError。"""
    import urllib.error
    env = CSV_ENV[kind]
    url = os.environ.get(env, "").strip()
    if url:
        if "docs.google.com" in url and "output=csv" not in url:
            raise SheetError(f"{env} がCSVのリンクではありません。「ウェブに公開」の画面で"
                             "「カンマ区切り形式（.csv）」を選んだときのリンクを登録してください。")
        req = urllib.request.Request(url, headers={"User-Agent": "PrismSync/0.2"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8-sig", "replace")
        except urllib.error.HTTPError as e:
            raise SheetError(f"{env} のリンクを開けません（HTTP {e.code}）。"
                             f"{JA_NAME[kind]} タブが「ウェブに公開」されているか確認してください。")
        except Exception as e:
            raise SheetError(f"{env} のリンクを開けません（{type(e).__name__}）。")
    elif sid:
        try:
            text = sheet.fetch(sid, name or kind)
        except Exception as e:
            why = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
            raise SheetError(f"シートIDでは読めません（{why}）。Secrets に {env} を登録してください。")
    else:
        return None                       # 設定なし
    if text.lstrip()[:1] == "<":
        raise SheetError(f"{env} からCSVではなくウェブページが返りました。"
                         "「カンマ区切り形式（.csv）」のリンクを登録してください。")
    rows = sheet.parse(text.lstrip("\ufeff"))
    head = set(rows[0].keys()) if rows else set()
    if rows and not all(c in head for c in MUST_COL[kind]):
        other = "stream" if kind == "listings" else "listings"
        if all(c in head for c in MUST_COL[other]):
            raise SheetError(f"{env} に {other} タブのリンクが入っています。2つのリンクが逆です。")
        raise SheetError(f"{env} の1行目に {' / '.join(MUST_COL[kind])} の列がありません。")
    return rows


def cmd_sync(a):
    """Googleスプレッドシート → data/listings.csv"""
    sid = a.sheet or os.environ.get("SHEET_ID", "")
    try:
        rows = read_sheet("listings", sid, a.name)
    except SheetError as e:
        # 止める。公開中のサイトは前回のまま残る。
        print(f"::error title=スプレッドシートを読めません::{e} 今回は公開を止めます。")
        raise SystemExit(1)
    if rows is None:
        # Actions の実行結果に黄色い警告として出す。緑のチェックだけでは気づけないため。
        print("::warning title=スプレッドシートを読んでいません::LISTINGS_CSV_URL が未設定です。"
              "サイトはリポジトリ内の data/listings.csv（古い台帳）のまま公開されます。")
        print("設定がないので、いまの data/listings.csv をそのまま使います。"); return
    # 番号は「シートの何行目か」で決める（毎週の更新取得 weeklyUpdate と同じ数え方）。
    # 見送りの行を除いたあとで数えると番号がずれ、新着が別の掲載に付いてしまう。
    for n, r in enumerate(rows, start=1):
        if not str(r.get("id") or "").strip(): r["id"] = n
    ok, ng = sheet.validate(rows)
    if not ok or len(ng) > len(ok):
        # 列のずれなどで大半の行が通らなかったとき、ほとんど空のサイトを公開しない。
        print(f"::error title=掲載の大半が公開できません::シート {len(rows)}行のうち、公開できるのは {len(ok)}件だけです。"
              "列名と中身がずれていないか（url / title / provider / description）を確認してください。今回は公開を止めます。")
        for i, t, why in ng[:10]: print(f"   {i}行目 {t[:28]:<30} {why}")
        raise SystemExit(1)
    write_csv(a.out, schema.LISTINGS, [{k: r.get(k, "") for k in schema.header(schema.LISTINGS)} for r in ok])
    print(f"シートから {len(rows)}行 取得 → 公開 {len(ok)}件 / 見送り {len(ng)}件 → {a.out}")
    for i, t, why in ng[:20]:
        print(f"   {i}行目 {t[:28]:<30} {why}")
    if len(ng) > 20: print(f"   ほか {len(ng)-20}件")

def cmd_sync_stream(a):
    """Googleスプレッドシートの stream シート → data/stream.csv"""
    sid = a.sheet or os.environ.get("SHEET_ID", "")
    try:
        rows = read_sheet("stream", sid, a.name)
    except SheetError as e:
        # 止めない。掲載は公開し、「今週の更新」だけ空にする。
        print(f"::warning title=今週の更新を読めません::{e}")
        write_csv(a.out, schema.STREAM, []); return
    if rows is None:
        print("::warning title=今週の更新を読んでいません::STREAM_CSV_URL が未設定です。")
        write_csv(a.out, schema.STREAM, []); return
    ok = [r for r in rows if (r.get("title") or "").strip() and (r.get("status") or "ok") != "hidden"]
    # listings で auto_update を FALSE にした掲載は、溜まっている新着も出さない。
    # （関係のない記事を拾ってしまう掲載を、listings の1セルで止められるようにする）
    off = set()
    if os.path.exists(a.listings):
        off = {str(r.get("id") or "").strip() for r in rows_from(a.listings)
               if str(r.get("auto_update") or "").strip().upper() == "FALSE"}
    stopped = [r for r in ok if str(r.get("listing_id") or "").strip() in off]
    ok = [r for r in ok if str(r.get("listing_id") or "").strip() not in off]
    if stopped: print(f"auto_update=FALSE の掲載の新着 {len(stopped)}件は表示しません。")
    bad = 0
    for r in ok:
        # シートの日付は「2026/07/25」の形で届く。サイト側が読める「2026-07-25」に直す。
        iso = iso_date(r.get("published_at"))
        if iso: r["published_at"] = iso
        else: bad += 1
    write_csv(a.out, schema.STREAM, ok)
    print(f"stream シートから {len(rows)}行 → 表示対象 {len(ok)}件 → {a.out}")
    if bad: print(f"::warning title=日付を読めない行があります::published_at を読めない行が {bad}件あります。")

def iso_date(v):
    """'2026/07/25'・'2026/7/5 5:00:00'・'2026-07-25T05:00:00Z' などを ISO 形式にそろえる。読めなければ空。"""
    import re
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if not m: return ""
    y, mo, d, h, mi, se = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(se or 0),
                        tzinfo=timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return ""

def cmd_decompose(a):
    rows, out = rows_from(a.inp), []
    st = dict(n=0, con=0, gate=0, go=0)
    for i, r in enumerate(rows, start=1):
        act = act_of(r)
        mats = dec.decompose(text=r.get("description",""), fmt=r.get("format",""), field=r.get("field",""),
            topics=[t for t in (r.get("topics","") or "").split("|") if t], act_group=act,
            media_type=r.get("media_type",""), far=False,
            outdoor=("フィールド" in r.get("format","")))
        if act == "いく": st["go"] += 1
        for m in mats:
            st["n"] += 1; st["con"] += m["consumable"]; st["gate"] += bool(m["safety"])
            out.append(dict(listing_id=(r.get("id") or i), material_id=m["material_id"], name=m["name"],
                category=m["category"], consumable=str(m["consumable"]).upper(), qty_note="", spec="",
                substitute=m["substitute"] or "", likely_owned=str(m["likely_owned"]).upper(),
                safety=m["safety"] or "", inferred=str(m["inferred"]).upper(),
                review_state=m["review_state"], confidence=m["confidence"], source=m["source"]))
    write_csv(a.out, schema.MATERIALS, out)
    print(f"{len(rows)}件 → 物品 {st['n']}点（毎回いるもの {st['con']}点 = {round(st['con']/st['n']*100)}%）")
    print(f"  安全確認で購入導線を止めるもの {st['gate']}点／「いく」掲載 {st['go']}件")
    print(f"  → {a.out}")

def cmd_coverage(a):
    rows = rows_from(a.inp)
    for r in rows: r["act_group"] = act_of(r)
    c, m = discover.coverage(rows)
    print("■ 何をしたいか")
    for g in taxonomy.ACT_GROUPS:
        print(f"   {g:<8} {c.get(g,0):>4}件" + ("   ← 手薄" if c.get(g,0) < len(rows)*0.08 else ""))
    print("\n■ メディア種別")
    for k, v in m.most_common(12): print(f"   {k or '(未記入)':<12} {v:>4}件")

if __name__ == "__main__":
    p = argparse.ArgumentParser(); s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("template").set_defaults(f=cmd_template)
    s.add_parser("seeds").set_defaults(f=cmd_seeds)
    b = s.add_parser("submit")
    for x in ("url","title","act","field","topics","pref","city","csv"): b.add_argument("--"+x)
    b.add_argument("--freq", default="月次"); b.add_argument("--id", type=int, default=0)
    b.add_argument("--far", action="store_true"); b.add_argument("--outdoor", action="store_true")
    b.add_argument("--offline", action="store_true"); b.set_defaults(f=cmd_submit)
    c = s.add_parser("decompose"); c.add_argument("--in", dest="inp", default="data/listings.csv")
    c.add_argument("--out", default="data/materials.csv"); c.set_defaults(f=cmd_decompose)
    e = s.add_parser("sync"); e.add_argument("--sheet"); e.add_argument("--name", default="listings")
    e.add_argument("--out", default="data/listings.csv"); e.set_defaults(f=cmd_sync)
    g = s.add_parser("sync-stream"); g.add_argument("--sheet"); g.add_argument("--name", default="stream")
    g.add_argument("--out", default="data/stream.csv"); g.add_argument("--listings", default="data/listings.csv")
    g.set_defaults(f=cmd_sync_stream)
    d = s.add_parser("coverage"); d.add_argument("--in", dest="inp", default="data/listings.csv")
    d.set_defaults(f=cmd_coverage)
    a = p.parse_args(); a.f(a)
