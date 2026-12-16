"""ネットワークなしで collect.py を検証するテスト。 python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect  # noqa: E402

NOW = datetime.now(collect.JST)


def rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>{u}</link><pubDate>{d.strftime('%a, %d %b %Y %H:%M:%S %z')}</pubDate>"
        f"<description>{desc}</description></item>"
        for t, u, d, desc in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


class FakeResp:
    def __init__(self, content=b"", js=None, status=200):
        self.content, self._js, self.status_code = content, js, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._js


class FakeSession:
    headers: dict = {}

    def __init__(self, routes):
        self.routes = routes
        self.headers = {}

    def get(self, url, params=None, timeout=None):
        for key, resp in self.routes.items():
            if key in url:
                return resp
        return FakeResp(status=404)


CFG = """
feeds:
  - {name: AI専門, url: https://ai.example/feed, region: jp, filter: false}
  - {name: 総合, url: https://news.example/feed, region: jp, filter: true}
  - {name: Global, url: https://global.example/feed, region: global, filter: true}
  - {name: 落ちる, url: https://broken.example/feed, region: global, filter: true}
tdnet: {enabled: true, url: https://tdnet.example/recent.json, limit: 10}
keywords:
  watch: [sakana ai, sakana]
  ai: [生成ai, ai, llm]
  robot: [ロボット, robot]
  it: [クラウド, security]
exclude: [人事異動, 配当]
"""


def routes():
    recent, old = NOW - timedelta(hours=3), NOW - timedelta(hours=100)
    return {
        "ai.example": FakeResp(rss([
            ("新しいモデルの話", "https://ai.example/1", recent, "詳細"),
            ("古い記事", "https://ai.example/old", old, ""),
        ])),
        "news.example": FakeResp(rss([
            ("生成AIで業務効率化", "https://news.example/a", recent, ""),
            ("天気の話", "https://news.example/b", recent, ""),
            ("生成AI担当の人事異動", "https://news.example/c", recent, ""),
            ("生成AIで業務効率化！", "https://news.example/dup", recent, ""),  # 見出し重複
        ])),
        "global.example": FakeResp(rss([
            ("He said nothing new", "https://global.example/said", recent, ""),  # "ai" 誤検出しない
            ("New humanoid robot ships", "https://global.example/robot", recent, ""),
            ("Sakana raises new round", "https://global.example/sakana", recent, ""),
        ])),
        "broken.example": FakeResp(status=500),
        "tdnet.example": FakeResp(js={"items": [
            {"Tdnet": {"pubdate": (NOW - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
                       "company_code": "39990", "company_name": "テスト工業",
                       "title": "生成AIを活用した新サービスに関するお知らせ",
                       "document_url": "https://webapi.yanoshin.jp/rd.php?https://www.release.tdnet.info/inbs/a.pdf"}},
            {"TDnet": {"pubdate": (NOW - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
                       "company_code": "13010", "company_name": "配当商事",
                       "title": "剰余金の配当に関するお知らせ",
                       "document_url": "https://tdnet.example/b.pdf"}},
            {"TDnet": {"pubdate": (NOW - timedelta(hours=90)).strftime("%Y-%m-%d %H:%M:%S"),
                       "company_code": "40000", "company_name": "古い社",
                       "title": "ロボット事業の開始", "document_url": "https://tdnet.example/c.pdf"}},
        ]}),
    }


class CollectTest(unittest.TestCase):
    def run_once(self, out):
        cfg = Path(out) / "feeds.yaml"
        cfg.write_text(CFG, encoding="utf-8")
        with mock.patch.object(collect.requests, "Session", lambda: FakeSession(routes())):
            rc = collect.main(["--config", str(cfg), "--out", str(Path(out) / "data")])
        return rc, json.loads((Path(out) / "data" / "latest.json").read_text(encoding="utf-8"))

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            rc, data = self.run_once(d)
            self.assertEqual(rc, 0)
            titles = [i["title"] for i in data["items"]]
            self.assertIn("新しいモデルの話", titles)          # filter:false は全件
            self.assertNotIn("古い記事", titles)              # 期間外
            self.assertIn("生成AIで業務効率化", titles)
            self.assertNotIn("天気の話", titles)              # キーワード不一致
            self.assertFalse(any("人事異動" in t for t in titles))  # 除外語
            self.assertEqual(sum("業務効率化" in t for t in titles), 1)  # 重複除去
            self.assertNotIn("He said nothing new", titles)   # 単語境界
            self.assertIn("New humanoid robot ships", titles)
            td = [i for i in data["items"] if i["source"] == "TDnet"]
            self.assertEqual(len(td), 1)
            self.assertEqual(td[0]["code"], "3999")
            self.assertEqual(td[0]["categories"], ["ai"])
            self.assertEqual(td[0]["url"], "https://www.release.tdnet.info/inbs/a.pdf")  # 中継URLを外す
            self.assertEqual(len(data["errors"]), 1)          # 落ちたフィードは記録のみ
            md = (Path(d) / "data" / "latest.md").read_text(encoding="utf-8")
            self.assertIn("[3999]", md)
            self.assertIn("## 取得失敗", md)
            self.assertIn("★Sakana raises new round", md)  # 注目企業は★付きで残る
            海外 = md.split("## 海外")[1]
            self.assertLess(海外.index("Sakana"), 海外.index("humanoid"))  # ★が先頭

    def test_history_skips_repeats(self):
        with tempfile.TemporaryDirectory() as d:
            _, first = self.run_once(d)
            _, second = self.run_once(d)
            self.assertGreater(first["count"], 0)
            self.assertEqual(second["count"], 0)  # 同じ記事は翌日出さない


if __name__ == "__main__":
    unittest.main()
