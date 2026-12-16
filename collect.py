#!/usr/bin/env python3
"""noteネタ候補の収集スクリプト。

RSS と TDnet（適時開示）を巡回し、キーワードで絞り込んで
data/latest.json と data/latest.md（モデルに読ませる軽量版）を書き出す。
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import re
import sys
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

JST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (compatible; neta-collector/1.0; +https://github.com/)"
ROOT = Path(__file__).resolve().parent


@dataclass
class Item:
    title: str
    url: str
    source: str
    region: str
    published: str  # ISO8601 (JST)
    categories: list[str] = field(default_factory=list)
    summary: str = ""
    code: str = ""  # 銘柄コード（TDnetのみ）
    company: str = ""

    @property
    def key(self) -> str:
        return hashlib.sha1(norm_title(self.title).encode()).hexdigest()[:12]


# ---------- 判定 ----------

def norm_title(t: str) -> str:
    t = t.lower()
    t = re.sub(r"[\s　「」『』【】\[\]()（）:：・,、。!！?？\-–—|｜\"']", "", t)
    return t


def compile_keywords(kw: dict[str, list[str]]) -> dict[str, list[re.Pattern]]:
    out = {}
    for cat, words in kw.items():
        pats = []
        for w in words:
            w = w.lower()
            if re.fullmatch(r"[a-z0-9 .+\-]+", w):
                # 英数字の語は単語境界で判定（"ai" が "said" に一致しないように）
                pats.append(re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])"))
            else:
                pats.append(re.compile(re.escape(w)))
        out[cat] = pats
    return out


def classify(text: str, pats: dict[str, list[re.Pattern]]) -> list[str]:
    text = text.lower()
    return [cat for cat, ps in pats.items() if any(p.search(text) for p in ps)]


def is_excluded(title: str, exclude: list[str]) -> bool:
    t = title.lower()
    return any(x.lower() in t for x in exclude)


def clean_summary(html: str, limit: int = 120) -> str:
    text = BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:limit] + ("…" if len(text) > limit else "")


# ---------- RSS ----------

def entry_time(e) -> datetime | None:
    for k in ("published_parsed", "updated_parsed"):
        st = e.get(k)
        if st:
            return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc).astimezone(JST)
    return None


def fetch_feed(feed: dict, session: requests.Session, since: datetime,
               pats, exclude) -> list[Item]:
    r = session.get(feed["url"], timeout=20)
    r.raise_for_status()
    parsed = feedparser.parse(r.content)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"parse error: {parsed.bozo_exception}")
    items = []
    for e in parsed.entries[: feed.get("max_items", 30)]:
        title = (e.get("title") or "").strip()
        link = (e.get("link") or "").strip()
        if not title or not link:
            continue
        ts = entry_time(e)
        if ts and ts < since:
            continue
        if is_excluded(title, exclude):
            continue
        summary = clean_summary(e.get("summary", ""))
        cats = classify(title + " " + summary, pats)
        if feed.get("filter", True) and not cats:
            continue
        items.append(Item(
            title=title, url=link, source=feed["name"], region=feed["region"],
            published=(ts or datetime.now(JST)).isoformat(timespec="minutes"),
            categories=cats, summary=summary,
        ))
    return items


# ---------- TDnet（非公式 TDnet WEB-API 経由） ----------
# TDnet 本体は robots.txt で自動取得が禁止されているため、
# 開示一覧を JSON で配信している webapi.yanoshin.jp を使う。

def parse_tdnet_json(data: dict) -> list[dict]:
    rows = []
    for it in data.get("items", []):
        # json は "Tdnet" で包まれている（json2 は包みなし）
        d = it.get("Tdnet") or it.get("TDnet") or it
        rows.append({
            "pubdate": d.get("pubdate", ""),
            "code": str(d.get("company_code", ""))[:4],
            "company": d.get("company_name", ""),
            "title": d.get("title", ""),
            # 中継URL（rd.php?）を外して TDnet の PDF に直リンクする
            "url": re.sub(r"^https?://webapi\.yanoshin\.jp/rd\.php\?", "", d.get("document_url", "")),
        })
    return rows


def fetch_tdnet(cfg: dict, session: requests.Session, since: datetime,
                pats, exclude) -> list[Item]:
    url = cfg.get("url", "https://webapi.yanoshin.jp/webapi/tdnet/list/recent.json")
    r = session.get(url, params={"limit": cfg.get("limit", 1500)}, timeout=30)
    r.raise_for_status()
    items = []
    for row in parse_tdnet_json(r.json()):
        try:
            ts = datetime.strptime(row["pubdate"][:16], "%Y-%m-%d %H:%M").replace(tzinfo=JST)
        except ValueError:
            continue
        if ts < since or not row["title"] or is_excluded(row["title"], exclude):
            continue
        cats = classify(row["title"], pats)
        if not cats:
            continue
        items.append(Item(
            title=f"{row['company']}：{row['title']}",
            url=row["url"], source="TDnet", region="jp",
            published=ts.isoformat(timespec="minutes"),
            categories=cats, code=row["code"], company=row["company"],
        ))
    return items


# ---------- 履歴・出力 ----------

def load_history(path: Path, keep_days: int, now: datetime) -> dict[str, str]:
    if not path.exists():
        return {}
    hist = json.loads(path.read_text(encoding="utf-8"))
    cutoff = (now - timedelta(days=keep_days)).isoformat()
    return {k: v for k, v in hist.items() if v >= cutoff}


def dedupe(items: list[Item]) -> list[Item]:
    seen_url, seen_key, out = set(), set(), []
    for it in items:
        if it.url in seen_url or it.key in seen_key:
            continue
        seen_url.add(it.url)
        seen_key.add(it.key)
        out.append(it)
    return out


def to_markdown(items: list[Item], now: datetime, errors: list[str],
                per_source: int = 4, tdnet_max: int = 12) -> str:
    """モデルに読ませる軽量版。★と TDnet を優先し、出典ごとに件数を絞る。"""
    lines = [f"# ネタ候補の素材 {now:%Y-%m-%d %H:%M} JST", "",
             f"収集: {len(items)}件（日本 {sum(i.region == 'jp' for i in items)} / "
             f"海外 {sum(i.region == 'global' for i in items)}）。"
             f"ここには★とTDnetを優先し、出典ごとに最大{per_source}件を載せる。全件は latest.json", ""]
    for region, label in (("jp", "日本"), ("global", "海外")):
        lines.append(f"## {label}")
        # ★（注目企業）を先頭に
        regional = sorted((i for i in items if i.region == region),
                          key=lambda i: "watch" not in i.categories)
        used: dict[str, int] = {}
        for it in regional:
            cap = tdnet_max if it.source == "TDnet" else per_source
            if "watch" not in it.categories:
                if used.get(it.source, 0) >= cap:
                    continue
                used[it.source] = used.get(it.source, 0) + 1
            cats = "/".join(c for c in it.categories if c != "watch") or "-"
            code = f" [{it.code}]" if it.code else ""
            star = "★" if "watch" in it.categories else ""
            lines.append(f"- {star}{it.title}{code} | {it.source} | {cats} | {it.published[5:16]} | {it.url}")
            if it.summary:
                lines.append(f"  - {it.summary[:60]}")
        lines.append("")
    if errors:
        lines.append("## 取得失敗")
        lines += [f"- {e}" for e in errors]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "feeds.yaml"))
    ap.add_argument("--out", default=str(ROOT / "data"))
    ap.add_argument("--hours", type=int, default=48, help="何時間前までの記事を対象にするか")
    ap.add_argument("--history-days", type=int, default=7, help="同じ記事を再掲しない日数")
    args = ap.parse_args(argv)

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    pats = compile_keywords(cfg["keywords"])
    exclude = cfg.get("exclude", [])
    now = datetime.now(JST)
    since = now - timedelta(hours=args.hours)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    hist_path = out / "history.json"
    history = load_history(hist_path, args.history_days, now)

    session = requests.Session()
    session.headers["User-Agent"] = UA

    items: list[Item] = []
    errors: list[str] = []
    for feed in cfg.get("feeds", []):
        try:
            got = fetch_feed(feed, session, since, pats, exclude)
            items += got
            print(f"[ok] {feed['name']}: {len(got)}", file=sys.stderr)
        except Exception as e:  # 1つ失敗しても全体は止めない
            errors.append(f"{feed['name']}: {type(e).__name__}: {e}"[:200])
            print(f"[ng] {feed['name']}: {e}", file=sys.stderr)

    if cfg.get("tdnet", {}).get("enabled"):
        try:
            got = fetch_tdnet(cfg["tdnet"], session, since, pats, exclude)
            items += got
            print(f"[ok] TDnet: {len(got)}", file=sys.stderr)
        except Exception as e:
            errors.append(f"TDnet: {type(e).__name__}: {e}"[:200])
            print(f"[ng] TDnet: {e}", file=sys.stderr)

    items = dedupe(items)
    fresh = [i for i in items if i.key not in history]
    fresh.sort(key=lambda i: i.published, reverse=True)

    for it in fresh:
        history[it.key] = now.isoformat()

    payload = {
        "generated_at": now.isoformat(timespec="minutes"),
        "window_hours": args.hours,
        "count": len(fresh),
        "errors": errors,
        "items": [asdict(i) for i in fresh],
    }
    (out / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "latest.md").write_text(to_markdown(fresh, now, errors), encoding="utf-8")
    archive = out / "archive"
    archive.mkdir(exist_ok=True)
    (archive / f"{now:%Y-%m-%d}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    hist_path.write_text(json.dumps(history, ensure_ascii=False, sort_keys=True), encoding="utf-8")

    print(f"done: {len(fresh)} items, {len(errors)} errors", file=sys.stderr)
    # 全ソースが失敗したときだけ異常終了にする
    return 1 if errors and not fresh and len(errors) >= len(cfg.get("feeds", [])) else 0


if __name__ == "__main__":
    sys.exit(main())
