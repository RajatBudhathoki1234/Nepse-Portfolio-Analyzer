"""Integration checks between app.py and the nepse package.

Regression for: AttributeError: 'PortfolioDB' object has no attribute 'has_article'
(a Streamlit server started before nepse/db.py gained the method kept the old class in memory).
"""
import ast
import inspect
import os
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
MODULES = ["advisor", "ai", "fees", "history", "i18n", "insights", "market", "meroshare", "news",
           "portfolio", "rebalance", "risk", "scenario", "statements", "tax"]


def _app_attribute_uses():
    """(object name, attribute, Call node or None) for every `name.attr` in app.py."""
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    calls = {id(n.func): n for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            yield n.value.id, n.attr, calls.get(id(n)), n.lineno


def test_every_db_module_and_ui_attribute_used_by_app_exists_with_compatible_signature(tmp_path):
    import importlib
    from nepse import i18n
    from nepse.db import PortfolioDB
    targets = {m: importlib.import_module(f"nepse.{m}") for m in MODULES}
    targets["db"] = PortfolioDB(tmp_path / "t.db")
    targets["ui"] = i18n.UI("en")
    problems = []
    for name, attr, call, line in _app_attribute_uses():
        if name not in targets:
            continue
        obj = getattr(targets[name], attr, None)
        if obj is None and not hasattr(targets[name], attr):
            problems.append(f"app.py:{line} {name}.{attr} does not exist")
            continue
        if call is None or not callable(obj) or inspect.isclass(obj):
            continue
        if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
            continue
        try:
            inspect.signature(obj).bind(*[None] * len(call.args), **{k.arg: None for k in call.keywords})
        except TypeError as e:
            problems.append(f"app.py:{line} {name}.{attr}(...) does not match its signature: {e}")
        except ValueError:
            pass   # builtins without a signature
    assert problems == [], "\n".join(problems)


def test_news_functions_receive_existing_db_methods(tmp_path):
    """The db methods app.py hands to nepse.news as callbacks."""
    from nepse.db import PortfolioDB
    db = PortfolioDB(tmp_path / "t.db")
    for m in ("has_article", "add_article", "news_articles", "delete_article", "get_cached", "save_cached"):
        assert callable(getattr(db, m)), m
    assert db.has_article("nope") is False


def test_existing_database_gets_news_table_without_losing_data(tmp_path):
    import sqlite3
    from nepse.db import PortfolioDB
    path = tmp_path / "old.db"
    db = PortfolioDB(path)
    db.add_transaction("2025-01-10", "NABIL", "BUY", 10, 500, 0)
    db.save_cached("k", {"v": 1})
    db.conn.execute("DROP TABLE news_articles")          # an older database had no news table
    db.conn.commit()
    db.conn.close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT name FROM sqlite_master WHERE name='news_articles'").fetchone() is None
    con.close()
    db2 = PortfolioDB(path)                              # reopening adds it, nothing else changes
    assert db2.news_articles().empty
    assert len(db2.transactions()) == 1 and db2.get_cached("k") == {"v": 1}
    from nepse import news
    a = news.manual_article("Title", "NEPSE notice", "Body", "", "2026-11-26")
    assert db2.add_article(a) is True and db2.has_article(a["id"]) and db2.add_article(a) is False
    assert len(db2.news_articles()) == 1
    assert len(db2.news_articles(since="2026-11-27")) == 0
    db2.delete_article(a["id"])
    assert not db2.has_article(a["id"])


def test_app_reloads_stale_nepse_modules_instead_of_crashing(tmp_path, monkeypatch):
    """Simulate a long-running server holding a PortfolioDB class without has_article."""
    from streamlit.testing.v1 import AppTest
    import nepse
    import nepse.db as old_db
    saved_modules = {n: m for n, m in sys.modules.items() if n == "nepse" or n.startswith("nepse.")}
    monkeypatch.delattr(old_db.PortfolioDB, "has_article")
    monkeypatch.setattr(nepse, "_source_mtimes", {"nepse.db": 0.0}, raising=False)   # "file changed"
    monkeypatch.setenv("NEPSE_DB_PATH", str(tmp_path / "app.db"))
    try:
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
        at.session_state["auto_refreshed"] = True        # no network in tests
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        fresh = sys.modules["nepse.db"]
        assert fresh is not old_db and hasattr(fresh.PortfolioDB, "has_article")
        at.run()                                          # unchanged files -> no second reload
        assert sys.modules["nepse.db"] is fresh
    finally:
        for n in [n for n in sys.modules if n == "nepse" or n.startswith("nepse.")]:
            del sys.modules[n]
        sys.modules.update(saved_modules)


def test_merolagani_fetch_and_duplicates_do_not_call_claude(tmp_path):
    import json
    from types import SimpleNamespace
    from nepse import news
    from nepse.db import PortfolioDB
    db = PortfolioDB(tmp_path / "t.db")
    ml_list = ('<div class="media-news"><h4 class="media-title"><a href="/NewsDetail.aspx?newsID=7">'
               'नाफा बढ्यो</a></h4>'
               '<span class="media-label">Nov 26, 2026 05:18 PM</span></div>')
    detail = '<div id="ctl00_ContentPlaceHolder1_newsDetail">नबिल NABIL</div>'

    class R:
        def __init__(self, t, ctype="text/html"):
            self.text, self.content, self.status_code, self.headers = t, t.encode(), 200, {"content-type": ctype}

        def raise_for_status(self):
            pass

    def get(url):
        if url.endswith("robots.txt"):
            return R("<html>404 page</html>")             # MeroLagani serves an HTML page here: allowed
        return R(detail if "newsID=7" in url else ml_list)

    r = news.fetch_source("MeroLagani", db.has_article, get=get, sleep=lambda s: None)
    assert r.error is None and len(r.new) == 1 and r.new[0]["language"] == "ne"
    assert r.new[0]["url"] == "https://merolagani.com/NewsDetail.aspx?newsID=7"
    assert r.new[0]["published_at"] == "2026-11-26 17:18" and "NABIL" in r.new[0]["body"]
    assert db.add_article(r.new[0])
    manual_dup = news.manual_article(r.new[0]["title"], "MeroLagani", "", r.new[0]["url"], "2026-11-26")
    assert db.add_article(manual_dup) is False                 # same link typed by hand = same article
    assert news.fetch_source("MeroLagani", db.has_article, get=get, sleep=lambda s: None).duplicates == 1

    calls = []

    class Fake:
        def __init__(self):
            self.messages = self

        def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(text=json.dumps({"results": [
                {"article_id": r.new[0]["id"], "sentiment": "positive", "confidence": "low", "summary": "s",
                 "reason": "r", "symbols": ["NABIL"], "sectors": []}]}))])

    arts = db.news_articles().to_dict("records")
    assert len(arts) == 1
    for _ in range(2):
        news.analyze(arts, db.get_cached, db.save_cached, {"NABIL"}, [], client=Fake())
    assert len(calls) == 1
    assert news.uncached([a["id"] for a in arts], db.get_cached, "English") == []


def test_batched_cache_lookup_and_data_version_change_on_writes(tmp_path):
    import sqlite3
    from nepse import news
    from nepse.db import PortfolioDB
    db = PortfolioDB(tmp_path / "v.db")
    v0 = db.data_version()
    db.save_cached(news.cache_key("a1", "English"), {"sentiment": "positive"})
    db.save_cached("other", {"x": 1})
    v1 = db.data_version()
    assert v1 != v0                                            # own write changes the cache key
    other = sqlite3.connect(tmp_path / "v.db")                 # a second process / connection writes
    other.execute("INSERT INTO settings (key, value) VALUES ('k', 'v')")
    other.commit()
    other.close()
    assert db.data_version() != v1
    hits = db.get_cached_many([news.cache_key("a1", "English"), news.cache_key("zz", "English"), "other"])
    assert set(hits) == {news.cache_key("a1", "English"), "other"}
    many = news.cached_results(["a1", "zz"], db.get_cached, "English", db.get_cached_many)
    assert many == news.cached_results(["a1", "zz"], db.get_cached, "English") == {"a1": {"sentiment": "positive"}}
    assert db.get_cached_many([]) == {}
    keys = [f"k{i}" for i in range(1200)]                      # above SQLite's parameter limit -> chunked
    assert db.get_cached_many(keys) == {}
