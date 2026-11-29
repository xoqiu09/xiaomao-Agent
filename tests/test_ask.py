"""xiaomao ask: answers only from stored daily records, with cited days."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from tests.helpers import git, init_repo, website_fixture_config
from tests.plain_scenario import NOW, build, make_day, scan
from xiaomao.ask import ask_command, build_packet, recent_bundles, validated
from xiaomao.config import save_config
from xiaomao.daily_jobs import run_daily
from xiaomao.store import open_db, open_db_readonly, set_meta


class FakeClient:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return {"json": self.reply}


class AskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.cfg, cls.repos = build(Path(cls._tmp.name))
        cls.cfg.timezone = "Asia/Taipei"
        save_config(cls.cfg)
        make_day(cls.cfg, cls.repos)
        with patch("xiaomao.collect.utc_now", return_value=NOW.isoformat()):
            run_daily(cls.cfg, date="2026-10-02", now=NOW)
        cls.home = Path(cls.cfg.home)
        cls.db = cls.home / "xiaomao.sqlite"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def ask(self, question="xiuqiu-site 做了什么", reply=None, **opts):
        ns = Namespace(question=question, days=opts.pop("days", 7), project=opts.pop("project", None),
                       model=opts.pop("model", None))
        client = FakeClient(reply if reply is not None else
                            {"answer": "xiuqiu-site 加了空结果提示，还在本机。", "sources": ["2026-10-02"],
                             "not_in_records": False})
        out, err = io.StringIO(), io.StringIO()
        code = ask_command(ns, self.home, client_factory=lambda cfg: client, today="2026-10-03",
                           out=out, err=err, **opts)
        return code, out.getvalue(), err.getvalue(), client

    def packet(self, project=None):
        with open_db_readonly(self.db) as conn:
            return build_packet(recent_bundles(conn, self.cfg, days=7, until="2026-10-03"), project)

    def test_packet_holds_only_stored_report_facts(self):
        days = self.packet()
        self.assertEqual([d["date"] for d in days], ["2026-10-02"])
        text = json.dumps(days, ensure_ascii=False)
        self.assertIn("空结果提示", text)
        self.assertIn("🟠 仅本机", text)
        self.assertIn("旷野之心", days[0]["no_change"])
        # No paths, SHAs or file names reach the model.
        for repo in self.repos.values():
            self.assertNotIn(str(repo), text)
        self.assertNotIn(str(self.home), text)
        self.assertNotRegex(text, r"[0-9a-f]{40}")

    def test_project_filter(self):
        days = self.packet("notes")
        self.assertEqual([p["project"] for p in days[0]["projects"]], ["笔记工具"])
        self.assertEqual([s["project"] for s in days[0]["status"]], ["笔记工具"])
        self.assertTrue(days[0]["status"][0]["no_remote"])
        self.assertTrue(all(s.startswith("笔记工具") for s in days[0]["next_steps"]))
        self.assertNotIn("xiuqiu-site", days[0]["summary"])
        self.assertTrue(days[0]["summary"].startswith("今天 1 个项目有进展"))

    def test_ask_project_id_takes_precedence_over_another_projects_name(self):
        from tests.helpers import init_repo, website_fixture_config
        from tests.plain_scenario import _commit, scan
        from xiaomao.briefing import BriefingSource, briefing_path_for, write_cache
        from xiaomao.config import ProjectSpec, WorktreeSpec

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "home"
        notes, ledger = (init_repo(root / name) for name in ("notes", "ledger"))
        cfg = website_fixture_config(home, notes)
        cfg.projects = [
            ProjectSpec("ledger", "notes", str(ledger), [WorktreeSpec("ledger-main", str(ledger))]),
            ProjectSpec("notes", "读书笔记", str(notes), [WorktreeSpec("notes-main", str(notes))]),
        ]
        save_config(cfg)
        scan(cfg, "2026-10-01T13:40:00+00:00")
        for repo, subject, purpose in [(notes, "添加书签", "保存读书笔记和书签。"),
                                       (ledger, "添加月账单", "记录每月账单。")]:
            _commit(repo, "feature.py", "enabled = True\n", subject, "2026-10-02T06:00:00+00:00")
            source = BriefingSource(repo.name, briefing_path_for(cfg, repo.name), "", "a" * 64, 0)
            write_cache(cfg, source, {"purpose": purpose}, model=cfg.ask_model, chunk_count=1)
        with patch("xiaomao.collect.utc_now", return_value=NOW.isoformat()):
            run_daily(cfg, date="2026-10-02", now=NOW)

        for selector in ("notes", "读书笔记", "Notes"):
            with self.subTest(selector=selector):
                ns = Namespace(question="今天做了什么", days=7, project=selector, model=None)
                client = FakeClient({"answer": "添加了书签。", "sources": ["2026-10-02"]})
                code = ask_command(ns, home, client_factory=lambda cfg: client, today="2026-10-03",
                                   out=io.StringIO(), err=io.StringIO())
                self.assertEqual(code, 0)
                sent = json.loads(client.calls[0]["user"])
                day, = sent["records"]
                commits = [c["title"] for p in day["projects"] for c in p["commits"]]
                briefs = [(b["source"], b["purpose"]) for b in sent["project_briefs"]]
                self.assertEqual((day["summary"], commits, briefs), (
                    "今天 1 个项目有进展。", ["添加书签"], [("brief:notes", "保存读书笔记和书签。")]))
                self.assertNotIn("月账单", client.calls[0]["user"])

        cfg.projects[0].display_name = "NOTES"
        save_config(cfg)
        ns = Namespace(question="今天做了什么", days=7, project="NOTES", model=None)
        client = FakeClient({"answer": "添加了月账单。", "sources": ["2026-10-02"]})
        code = ask_command(ns, home, client_factory=lambda cfg: client, today="2026-10-03",
                           out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, 0)
        sent = json.loads(client.calls[0]["user"])
        day, = sent["records"]
        commits = [c["title"] for p in day["projects"] for c in p["commits"]]
        briefs = [(b["source"], b["purpose"]) for b in sent["project_briefs"]]
        self.assertEqual((commits, briefs), (["添加月账单"], [("brief:ledger", "记录每月账单。")]))

    def test_ask_by_second_registration_uses_shared_records_and_selected_brief(self):
        from tests.helpers import init_repo, website_fixture_config
        from tests.plain_scenario import _commit, scan
        from xiaomao.briefing import BriefingSource, briefing_path_for, write_cache
        from xiaomao.config import ProjectSpec, WorktreeSpec

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "home"
        repo = init_repo(root / "notes")
        cfg = website_fixture_config(home, repo)
        cfg.projects = [
            ProjectSpec("book-main", "读书工具", str(repo), [WorktreeSpec("book-tree", str(repo))]),
            ProjectSpec("notes", "读书笔记", str(repo), [WorktreeSpec("notes-tree", str(repo))]),
        ]
        save_config(cfg)
        scan(cfg, "2026-10-01T13:40:00+00:00")
        _commit(repo, "bookmarks.py", "enabled = True\n", "添加书签", "2026-10-02T06:00:00+00:00")
        for project_id, purpose in (("book-main", "整理书目。"), ("notes", "保存读书笔记。")):
            source = BriefingSource(project_id, briefing_path_for(cfg, project_id), "", "a" * 64, 0)
            write_cache(cfg, source, {"purpose": purpose}, model=cfg.ask_model, chunk_count=1)
        with patch("xiaomao.collect.utc_now", return_value=NOW.isoformat()):
            run_daily(cfg, date="2026-10-02", now=NOW)
        with open_db_readonly(home / "xiaomao.sqlite") as conn:
            bundle, = recent_bundles(conn, cfg, days=1, until="2026-10-02")
        project, = bundle["projects"]
        self.assertEqual(project["project_id"], "book-main")
        self.assertIn("notes", project["aliases"])

        ns = Namespace(question="今天做了什么", days=1, project="notes", model=None)
        client = FakeClient({"answer": "添加了书签。", "sources": ["2026-10-02"]})
        err = io.StringIO()
        code = ask_command(ns, home, client_factory=lambda cfg: client, today="2026-10-02",
                           out=io.StringIO(), err=err)
        self.assertEqual(code, 0, err.getvalue())
        sent = json.loads(client.calls[0]["user"])
        day, = sent["records"]
        record, = day["projects"]
        self.assertEqual([c["title"] for c in record["commits"]], ["添加书签"])
        self.assertEqual([(b["source"], b["purpose"]) for b in sent["project_briefs"]],
                         [("brief:notes", "保存读书笔记。")])

    def test_ask_receives_the_validated_change_displayed_in_the_evening_report(self):
        from tests.feature_helpers import response

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = init_repo(root / "repo")
        home = root / "home"
        cfg = website_fixture_config(home, repo)
        cfg.timezone = "Asia/Taipei"
        save_config(cfg)
        git(repo, "remote", "add", "origin", str(root / "remote.git"))
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        scan(cfg, "2026-10-01T13:40:00+00:00")

        (repo / "export.py").write_text("def export_notes(notes):\n    return [note.title for note in notes]\n")
        git(repo, "add", "export.py")
        at = "2026-10-02T03:00:00+00:00"
        with patch.dict("os.environ", {"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at}):
            git(repo, "commit", "-m", "调整导出")
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        scan(cfg, "2026-10-02T07:00:00+00:00")

        change = "导出时保留每条笔记的标题"
        daily_model = Mock()
        daily_model.generate_json.side_effect = lambda **kw: response(json.loads(kw["user"]), change)
        with patch("xiaomao.collect.utc_now", return_value=NOW.isoformat()):
            report, = run_daily(cfg, date="2026-10-02", now=NOW, with_model=True,
                                client_factory=lambda cfg: daily_model)
        self.assertIn(f"{change}  🟢 已合并", report.read_text())

        ns = Namespace(question="导出具体改了什么？", days=7, project="website", model=None)
        client = FakeClient({"answer": change, "sources": ["2026-10-02"]})
        code = ask_command(ns, home, client_factory=lambda cfg: client, today="2026-10-03",
                           out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, 0)
        day, = json.loads(client.calls[0]["user"])["records"]
        self.assertEqual(day["date"], "2026-10-02")
        project, = day["projects"]
        self.assertEqual(project["project"], "fixture")
        self.assertIn(change, json.dumps(project, ensure_ascii=False))
        self.assertEqual(project["changes"], [{"text": change, "where": "🟢 已合并"}])
        self.assertNotIn("export.py", client.calls[0]["user"])

        # Older backfills stored live labels next to the night's unpushed list.
        with open_db_readonly(home / "xiaomao.sqlite") as conn:
            bundle, = recent_bundles(conn, cfg, days=7, until="2026-10-03")
        stored_project, = bundle["projects"]
        info = stored_project["delivery_state"]
        sha, = info["commits"]
        rechecked_at = "2026-10-03T02:00:00+00:00"
        info.update(unpushed=[sha], unpushed_window_at=NOW.isoformat(),
                    unpushed_check={"at": rechecked_at, "count": 0, "incomplete": False})
        day, = build_packet([bundle], "website")
        project, = day["projects"]
        self.assertEqual(project["commits"], [{"title": "调整导出", "where": "🟠 仅本机"}])
        self.assertEqual(project["changes"], [{"text": change, "where": "🟠 仅本机"}])
        status, = day["status"]
        self.assertEqual(status["delivery_recheck"]["at"], rechecked_at)
        self.assertEqual(status["delivery_recheck"]["commits"], [{"title": "调整导出", "where": "🟢 已合并"}])

    def test_old_daily_without_functional_summary_keeps_redacted_test_commit_title(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = init_repo(root / "repo")
        home = root / "home"
        cfg = website_fixture_config(home, repo)
        cfg.timezone = "Asia/Taipei"
        save_config(cfg)
        scan(cfg, "2026-10-01T13:40:00+00:00")
        test_file = repo / "tests/test_reading.py"
        test_file.parent.mkdir()
        test_file.write_text("def test_empty_list():\n    assert reading_list() == []\n")
        git(repo, "add", "tests/test_reading.py")
        at = "2026-10-02T03:00:00+00:00"
        secret = "ghp_" + "a" * 36
        title = "补上空书单的回归测试"
        with patch.dict("os.environ", {"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at}):
            git(repo, "commit", "-m", f"{title} {secret}")
        with patch("xiaomao.collect.utc_now", return_value="2026-10-02T04:00:00+00:00"):
            report, = run_daily(cfg, date="2026-10-02", now=NOW)
        self.assertIn("更新了测试或测试样例", report.read_text())
        self.assertNotIn(title, report.read_text())

        # Simulate a stored report made before functional summaries existed.
        db = home / "xiaomao.sqlite"
        with open_db(db) as conn:
            bundle, = recent_bundles(conn, cfg, days=7, until="2026-10-03")
            bundle.pop("functional_records", None)
            conn.execute("UPDATE daily_windows SET bundle_json=?", (json.dumps(bundle, ensure_ascii=False),))
        ns = Namespace(question="哪条测试补上了？", days=7, project="website", model=None)
        client = FakeClient({"answer": title, "sources": ["2026-10-02"]})
        self.assertEqual(ask_command(ns, home, client_factory=lambda cfg: client, today="2026-10-03",
                                     out=io.StringIO(), err=io.StringIO()), 0)
        message = client.calls[0]["user"]
        self.assertNotIn(secret, message)
        project, = json.loads(message)["records"][0]["projects"]
        self.assertNotIn("changes", project)
        self.assertEqual(project["commits"], [{"title": f"{title} [redacted]", "where": "🟠 仅本机"}])

    def test_revoked_window_is_never_sent_to_model(self):
        from dataclasses import replace
        save_config(replace(self.cfg, projects=[p for p in self.cfg.projects if p.project_id != "website"]))
        try:
            code, _out, _err, client = self.ask(project="website")
            self.assertEqual((code, len(client.calls)), (2, 0))
            _code, _out, _err, client = self.ask()
            self.assertEqual(json.loads(client.calls[0]["user"])["records"], [])
        finally:
            save_config(self.cfg)

    def test_window_scope_and_date_must_match_row_metadata(self):
        import sqlite3
        with sqlite3.connect(":memory:") as conn, open_db_readonly(self.db) as original:
            conn.execute("CREATE TABLE daily_windows(date, scope_hash, bundle_json, completed_at)")
            date, scope_hash, raw, finished = original.execute(
                "SELECT date, scope_hash, bundle_json, completed_at FROM daily_windows").fetchone()
            conn.execute("INSERT INTO daily_windows VALUES(?,?,?,?)", (date, scope_hash, raw, finished))
            conn.execute("INSERT INTO daily_windows VALUES(?,?,?,?)", (date, "other", "{", finished))
            self.assertEqual(len(recent_bundles(conn, self.cfg, days=7, until=date)), 1)
            bundle = json.loads(raw)
            for bad in (dict(bundle, scope=[]), dict(bundle, window={"date": "2000-01-01"})):
                conn.execute("UPDATE daily_windows SET bundle_json=? WHERE scope_hash=?", (json.dumps(bad), scope_hash))
                self.assertEqual(recent_bundles(conn, self.cfg, days=7, until=date), [])

    def test_status_covers_projects_without_changes_that_day(self):
        """10/31: mini-exchange did not change but still held 5 unpushed commits."""
        def project(name, changed, unpushed=(), commits=None):
            return {"project_id": name, "display_name": name, "repo_id": name, "changed": changed,
                    "commits": [], "ongoing": [], "activity": [], "trees": [],
                    "delivery_state": {"has_remote": True, "default_ref": "refs/remotes/origin/main",
                                       "unpushed": list(unpushed), "dirty_files": 0, "commits": commits or {}}}
        bundle = {"window": {"date": "2026-10-31"}, "projects": [
            project("mini-exchange", False, unpushed=["a" * 40] * 5),
            project("Session Steward", True, commits={"b" * 40: "pushed"}),
            project("QAI", False)]}
        status = {s["project"]: s for s in build_packet([bundle])[0]["status"]}
        self.assertEqual(status["mini-exchange"]["unpushed_commits"], 5)
        self.assertEqual((status["Session Steward"]["unpushed_commits"],
                          status["Session Steward"]["pushed_not_merged_in_window"]), (0, 1))
        self.assertNotIn("QAI", status)                                   # nothing pending
        self.assertEqual(self.packet("不存在的项目"), [])

    def test_ask_for_one_project_keeps_the_latest_zero_or_failed_push_check(self):
        yesterday, today = "2026-10-02", "2026-10-03"
        first_check = f"{yesterday}T13:30:00+00:00"
        second_check = f"{today}T13:30:00+00:00"
        project = {"project_id": "notes", "repo_id": "notes", "display_name": "笔记工具", "changed": False,
                   "commits": [], "ongoing": [], "activity": [], "trees": []}
        first = {"has_remote": True, "unpushed": ["a" * 40], "dirty_files": 0, "unpushed_window_at": first_check}
        for lookup_failed, latest_count in ((False, 0), (True, None)):
            with self.subTest(lookup_failed=lookup_failed):
                second = {"has_remote": True, "unpushed": [], "dirty_files": 0, "unpushed_window_at": second_check,
                          "unpushed_incomplete": lookup_failed}
                bundles = [{"window": {"date": day}, "projects": [dict(project, delivery_state=state)]}
                           for day, state in ((yesterday, first), (today, second))]
                with patch("xiaomao.ask.recent_bundles", return_value=bundles):
                    code, _out, err, client = self.ask("笔记工具现在还有几条没推送？", project="notes", days=2)

                self.assertEqual(code, 0, err)
                records = json.loads(client.calls[0]["user"])["records"]
                counts = [[(s["unpushed_commits"], s["uncommitted_files"], s.get("unpushed_window_at"))
                           for s in day["status"]] for day in records]
                self.assertEqual(counts, [[(1, 0, first_check)], [(latest_count, 0, second_check)]])
                if lookup_failed:
                    self.assertIn("未推送数量没查到", records[1]["summary"])

    def test_pushed_not_merged_daily_count_is_not_the_project_total(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = init_repo(root / "repo")
        home = root / "home"
        cfg = website_fixture_config(home, repo)
        cfg.timezone = "Asia/Taipei"
        save_config(cfg)
        git(repo, "remote", "add", "origin", str(root / "remote.git"))
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        scan(cfg, "2026-11-24T14:00:00+00:00")

        git(repo, "switch", "-c", "export")
        (repo / "notes.py").write_text("def export_notes():\n    return 'notes'\n")
        git(repo, "add", "notes.py")
        at = "2026-11-25T03:00:00+00:00"
        with patch.dict("os.environ", {"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at}):
            git(repo, "commit", "-m", "Add note export")
        git(repo, "update-ref", "refs/remotes/origin/export", "HEAD")

        for day in ("2026-11-25", "2026-11-26"):
            if day == "2026-11-26":
                (repo / "draft.py").write_text("draft = True\n")
            scan(cfg, f"{day}T07:00:00+00:00")
            now = datetime.fromisoformat(f"{day}T14:00:00+00:00")
            with patch("xiaomao.collect.utc_now", return_value=now.isoformat()):
                run_daily(cfg, date=day, now=now)

        ns = Namespace(question="现在还有几条已推送、未合并的提交？", days=2, project="website", model=None)
        client = FakeClient({"answer": "资料不够。", "sources": ["2026-11-25"]})
        code = ask_command(ns, home, client_factory=lambda cfg: client, today="2026-11-26",
                           out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, 0)
        first, second = json.loads(client.calls[0]["user"])["records"]
        self.assertEqual(first["projects"][0]["commits"], [{"title": "Add note export", "where": "🔵 已推送"}])
        self.assertEqual(second["projects"][0]["commits"], [])
        statuses = [day["status"][0] for day in (first, second)]
        self.assertEqual([s.get("pushed_not_merged_in_window") for s in statuses], [1, 0], statuses)
        self.assertIn("pushed_not_merged_total", statuses[1])
        self.assertIsNone(statuses[1]["pushed_not_merged_total"])

    def test_previous_push_stays_visible_on_a_clean_day_or_after_removing_local_remote(self):
        project = {"project_id": "website", "repo_id": "site", "display_name": "笔记站", "changed": False,
                   "commits": [], "ongoing": [], "activity": [], "trees": []}
        yesterday = {"window": {"date": "2026-11-25"}, "projects": [dict(project, changed=True,
                     delivery_state={"has_remote": True, "commits": {"a" * 40: "pushed"}})]}
        for has_remote, dirty_files in ((True, 0), (False, 1), (False, 0), (None, None)):
            with self.subTest(has_remote=has_remote, dirty_files=dirty_files):
                delivery = {"has_remote": has_remote, "commits": {}, "dirty_files": dirty_files} if has_remote is not None else {}
                today = {"window": {"date": "2026-11-26"}, "projects": [dict(project, delivery_state=delivery)]}
                first, second = build_packet([yesterday, today], project="website")
                self.assertEqual(first["status"][0]["pushed_not_merged_in_window"], 1)
                self.assertEqual([
                    (s["project"], s["pushed_not_merged_in_window"], s["pushed_not_merged_total"], s["uncommitted_files"])
                    for s in second["status"]
                ], [("笔记站", 0, None, dirty_files)])

    def test_answer_names_its_days(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        code, out, _err, client = self.ask()
        self.assertEqual(code, 0)
        self.assertIn("xiuqiu-site 加了空结果提示", out)
        self.assertIn("依据：10月2日的晚报", out)
        self.assertIn("xiuqiu-site 做了什么", client.calls[0]["user"])
        self.assertEqual(client.calls[0]["model"], self.cfg.ask_model)                  # general model by default
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)   # nothing written

    def test_today_in_model_input_follows_configured_timezone(self):
        ns = Namespace(question="今天笔记项目有什么进展？", days=7, project="notes", model=None)
        for hour, expected_date in ((15, "2026-10-02"), (16, "2026-10-03")):
            with self.subTest(today=expected_date), patch("datetime.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 10, 2, hour, tzinfo=timezone.utc)
                client = FakeClient({"answer": "资料里没有记录。", "not_in_records": True})
                out = io.StringIO()
                code = ask_command(ns, self.home, client_factory=lambda cfg: client,
                                   out=out, err=io.StringIO())
                self.assertEqual(code, 0)
                call, = client.calls
                packet = json.loads(call["user"])
                self.assertEqual([record["date"] for record in packet["records"]], ["2026-10-02"])
                self.assertEqual(packet.get("today"), expected_date)
                self.assertIn("「今天」指 today", call["system"])
                self.assertIn("没有当天的晚报时，只能说当天没有晚报", call["system"])
                expected_answer = ("现有资料里没有这项记录。\n" if hour == 15 else
                                   "还没有 10 月 3 日的晚报，无法判断当天有没有进展。\n")
                self.assertEqual(out.getvalue(), expected_answer)

    def test_answer_uses_daily_report_when_handoff_library_is_locked(self):
        library = Path(self.enterContext(tempfile.TemporaryDirectory()))
        save_config(replace(self.cfg, docs_home=str(library)))
        self.addCleanup(save_config, self.cfg)
        with patch("xiaomao.documents.DocumentStore.list", side_effect=sqlite3.OperationalError("database is locked")):
            code, out, err, client = self.ask("那天的晚报怎么说")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(client.calls), 1)
        sent = json.loads(client.calls[0]["user"])
        self.assertEqual([record["date"] for record in sent["records"]], ["2026-10-02"])
        self.assertEqual(sent["handoffs"], [])
        self.assertIn("依据：10月2日的晚报", out)
        self.assertNotIn("交接《", out)
        self.assertIn("本次没有读到交接文档", out)

    def test_answer_without_valid_days_is_not_shown(self):
        code, out, err, _ = self.ask(reply={"answer": "做了很多。", "sources": ["2026-09-01"],
                                            "not_in_records": False})
        self.assertEqual((code, out), (3, ""))
        self.assertIn("没有注明依据", err)
        self.assertIsNone(validated({"json": {"answer": "", "sources": [], "not_in_records": True}}, {"2026-10-02"}))

    def test_answer_with_any_missing_cited_day_is_not_shown(self):
        code, out, err, _ = self.ask(reply={
            "kind": "project",
            "answer": "2 日加了空结果提示，3 日已发布。",
            "sources": ["2026-10-02", "2026-10-03"],
            "not_in_records": False,
            "handoff_question": "",
        })
        self.assertEqual((code, out), (3, ""))
        self.assertIn("没有注明依据", err)

    def test_not_in_records_ignores_the_models_claim(self):
        for question, sources in (("上个月部署了吗", []), ("上个月部署了吗", ["2026-10-02"]),
                                  ("今天想了解昨天做了什么", [])):
            with self.subTest(question=question, sources=sources):
                code, out, _err, _ = self.ask(question, reply={
                    "kind": "project",
                    "answer": "样例项目已经部署。",
                    "sources": sources,
                    "not_in_records": True,
                    "handoff_question": "",
                })
                self.assertEqual(code, 0)
                self.assertEqual(out, "现有资料里没有这项记录。\n")

    def test_model_failure_and_paused_inference(self):
        class Broken:
            def generate_json(self, **kwargs):
                raise TimeoutError("slow")
        ns = Namespace(question="q", days=7, project=None, model=None)
        err = io.StringIO()
        code = ask_command(ns, self.home, client_factory=lambda cfg: Broken(), today="2026-10-03",
                           out=io.StringIO(), err=err)
        self.assertEqual(code, 3)
        self.assertIn("本地模型调用失败", err.getvalue())
        with open_db(self.db) as conn:
            set_meta(conn, "infer_paused", "1")
        try:
            code, _out, err_text, client = self.ask()
        finally:
            with open_db(self.db) as conn:
                set_meta(conn, "infer_paused", "0")
        self.assertEqual(code, 3)
        self.assertIn("推理已暂停", err_text)
        self.assertEqual(client.calls, [])

    def test_nonlocal_ollama_is_rejected_before_lookup_or_prompt(self):
        save_config(replace(self.cfg, ollama_host="model.example.invalid:11434"))
        ns = Namespace(question="笔记工具做了什么", days=7, project=None, model=None)
        out, err = io.StringIO(), io.StringIO()
        try:
            with (
                patch("xiaomao.ollama_runtime.models_dir_allowed"),
                patch("xiaomao.ollama_runtime.running_ollama_pids", return_value=[]),
                patch("xiaomao.ollama_runtime.start_serve") as start,
                patch("socket.create_connection", side_effect=OSError("offline")) as connect,
            ):
                code = ask_command(ns, self.home, today="2026-10-03", out=out, err=err)
                self.assertEqual(code, 3)
                connect.assert_not_called()
                start.assert_not_called()
        finally:
            save_config(self.cfg)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Ollama 地址必须指向本机", err.getvalue())

    def test_shared_ollama_client_rejects_nonlocal_prompt(self):
        from xiaomao.ollama_runtime import OllamaClient

        client = OllamaClient(replace(self.cfg, ollama_host="model.example.invalid:11434"))
        with (
            patch("xiaomao.ollama_runtime.models_dir_allowed"),
            patch("socket.create_connection", side_effect=OSError("offline")) as connect,
        ):
            with self.assertRaisesRegex(ValueError, "Ollama 地址必须指向本机"):
                client.generate_json(model=self.cfg.ask_model, system="", user="虚构项目资料", schema={})
            connect.assert_not_called()

    def test_ollama_requests_connect_directly_even_with_proxy(self):
        from xiaomao.ollama_runtime import api_get, api_post

        connection = Mock()
        connection.makefile.side_effect = lambda *args: io.BytesIO(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        )
        for configured, host, port in (
            ("127.0.0.1:11434", "127.0.0.1", 11434),
            ("127.0.0.2:11434", "127.0.0.2", 11434),
            ("[::1]:11434", "::1", 11434),
            ("::1:11435", "::1", 11435),
            ("[0:0:0:0:0:0:0:1]:11434", "::1", 11434),
        ):
            with (
                self.subTest(configured=configured),
                patch("urllib.request._opener", None),
                patch("urllib.request.getproxies", return_value={"http": "http://proxy.example.invalid:8123"}),
                patch("urllib.request.proxy_bypass", return_value=False),
                patch("socket.create_connection", return_value=connection) as connect,
            ):
                cfg = replace(self.cfg, ollama_host=configured)
                self.assertEqual(api_get(cfg, "/api/tags"), {})
                self.assertEqual(api_post(cfg, "/api/chat", {"message": "虚构项目资料"}), {})
                self.assertEqual([call.args[0] for call in connect.call_args_list], [(host, port)] * 2)

    def test_ollama_requests_do_not_follow_redirects(self):
        from xiaomao.ollama_runtime import api_get, api_post

        connection = Mock()
        connection.makefile.side_effect = lambda *args: io.BytesIO(
            b"HTTP/1.1 302 Found\r\nLocation: http://other.example.invalid/api\r\nContent-Length: 0\r\n\r\n"
        )
        with (
            patch("urllib.request._opener", None),
            patch("urllib.request.getproxies", return_value={}),
            patch("socket.create_connection", return_value=connection) as connect,
        ):
            self.assertIsNone(api_get(self.cfg, "/api/tags"))
            with self.assertRaises(HTTPError) as error:
                api_post(self.cfg, "/api/chat", {"message": "虚构项目资料"})
            self.assertEqual(error.exception.code, 302)
            self.assertEqual([call.args[0] for call in connect.call_args_list], [("127.0.0.1", 11434)] * 2)

    def test_only_registered_models_and_no_records(self):
        code, _out, err, client = self.ask(model="some-cloud-model")
        self.assertEqual(code, 2)
        self.assertIn("只能使用配置里登记的本地模型", err)
        self.assertEqual(client.calls, [])
        ns = Namespace(question="q", days=3, project="xiuqiu-site", model=None)
        err = io.StringIO()
        self.assertEqual(ask_command(ns, self.home, client_factory=lambda cfg: None, today="2026-11-01",
                                     out=io.StringIO(), err=err), 2)
        self.assertIn("最近 3 天还没有这个项目的晚报记录", err.getvalue())

    def test_explicit_project_requires_sources_even_for_a_general_answer(self):
        reply = {"kind": "general", "answer": "笔记已经上线", "sources": [],
                 "not_in_records": False, "handoff_question": ""}
        code, out, err, client = self.ask("笔记项目上线了吗？", project="notes", reply=reply)
        project, = json.loads(client.calls[0]["user"])["records"][0]["projects"]
        self.assertEqual(project["commits"], [{"title": "待办列表", "where": "🟠 仅本机"}])
        self.assertNotIn("笔记已经上线", out + err)
        self.assertEqual((code, out), (3, ""))
        self.assertIn("现有记录无法确认", err)

        cited = dict(reply, answer="晚报只记录了本机的待办列表。", sources=["2026-10-02"])
        code, out, err, _ = self.ask("晚报怎么写的？", project="notes", reply=cited)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(cited["answer"], out)
        self.assertIn("依据：10月2日的晚报", out)

    def test_explicit_project_handoff_uses_a_fixed_reason_without_sources(self):
        question = "请核查笔记项目是否已经上线。"
        reply = {"kind": "defer", "answer": "笔记已经上线", "sources": [],
                 "not_in_records": False, "handoff_question": question}
        code, out, err, client = self.ask("笔记项目上线了吗？", project="notes", reply=reply)
        project, = json.loads(client.calls[0]["user"])["records"][0]["projects"]
        self.assertEqual(project["commits"], [{"title": "待办列表", "where": "🟠 仅本机"}])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines()[0], "现有记录无法确认。")
        self.assertNotIn(reply["answer"], out)
        self.assertIn(f"建议去问 Codex 或 Claude，可以直接粘贴：\n{question}", out)

    def test_general_answer_is_labelled_and_unsure_one_is_handed_off(self):
        code, out, _err, _ = self.ask("什么是 rebase", reply={
            "kind": "general", "answer": "rebase 把一串提交搬到另一个起点上重新提交。", "sources": [],
            "not_in_records": False, "handoff_question": ""})
        self.assertEqual(code, 0)
        self.assertIn("这是模型自己的回答，没有依据小猫的记录", out)
        code, out, _err, _ = self.ask("这段代码有没有并发问题", reply={
            "kind": "defer", "answer": "要看代码才能判断。", "sources": [], "not_in_records": False,
            "handoff_question": "请检查 xiuqiu-site 的筛选组件是否有并发问题"})
        self.assertEqual(code, 0)
        self.assertIn("建议去问 Codex 或 Claude，可以直接粘贴：\n请检查 xiuqiu-site 的筛选组件是否有并发问题", out)
        code, _out, err, _ = self.ask(reply={"kind": "defer", "answer": "不确定", "sources": [],
                                             "not_in_records": False, "handoff_question": ""})
        self.assertEqual(code, 3)                                         # a handoff needs the question

    def test_project_briefs_and_handoffs_are_bounded_sources(self):
        from xiaomao.documents import DocumentStore
        from xiaomao.briefing import BriefingSource, briefing_path_for, write_cache
        for project_id, purpose in [("website", "个人网站，展示简报与学习内容。"), ("wallet", "见 src/wallet/core.ts 文件")]:
            source = BriefingSource(project_id, briefing_path_for(self.cfg, project_id), "", "a" * 64, 0)
            write_cache(self.cfg, source, {"purpose": purpose, "identities": [{"note": "/Users/x/secret"}]},
                        model=self.cfg.ask_model, chunk_count=1)
        library = Path(self.enterContext(tempfile.TemporaryDirectory()))
        doc = DocumentStore(library).save(title="阶段一交接", content="下一步：补测试。" * 2000,
                                          source="claude-code", request_id="req-1")
        self.cfg.docs_home = str(library)
        save_config(self.cfg)
        try:
            code, out, _err, client = self.ask("xiuqiu-site 是做什么的", reply={
                "kind": "project", "answer": "它是个人网站。", "sources": ["brief:website", f"doc:{doc['document_id']}"],
                "not_in_records": False, "handoff_question": ""})
        finally:
            self.cfg.docs_home = ""
            save_config(self.cfg)
        self.assertEqual(code, 0)
        self.assertIn("依据：xiuqiu-site 的项目说明、交接《阶段一交接》", out)
        sent = json.loads(client.calls[0]["user"])
        self.assertEqual([b["source"] for b in sent["project_briefs"]], ["brief:website"])   # path-bearing purpose dropped
        self.assertNotIn("/Users/x/secret", client.calls[0]["user"])
        self.assertLessEqual(len(sent["handoffs"][0]["content"]), 1500)
        self.assertTrue(sent["handoffs"][0].get("excerpt"), "超出容量的交接应标为节选")

    def test_ask_reads_the_end_of_a_handoff_when_it_fits(self):
        from xiaomao.documents import DocumentStore

        library = Path(self.enterContext(tempfile.TemporaryDirectory()))
        draft = "草案：明天上线。\n"
        decision = "最终决定：推迟上线。"
        content = draft + "补" * (1548 - len(draft) - len(decision)) + decision
        doc = DocumentStore(library).save(title="上线安排", content=content,
                                          source="claude-code", request_id="release-plan")
        save_config(replace(self.cfg, docs_home=str(library)))
        self.addCleanup(save_config, self.cfg)

        code, out, err, client = self.ask("最后决定什么时候上线？", reply={
            "answer": "推迟上线。", "sources": [f"doc:{doc['document_id']}"]})

        self.assertEqual(code, 0, err)
        self.assertIn("依据：交接《上线安排》", out)
        handoff, = json.loads(client.calls[0]["user"])["handoffs"]
        self.assertEqual(handoff["content"][-len(decision):], decision)
        self.assertEqual(handoff["content"], content)
        self.assertFalse(handoff.get("excerpt"))

    def test_ask_keeps_the_saved_excerpt_label_on_short_and_paginated_handoffs(self):
        from xiaomao.documents import DocumentStore

        for content in ("草案：明天上线。", "补" * 1548):
            with self.subTest(length=len(content)), tempfile.TemporaryDirectory() as library:
                doc = DocumentStore(Path(library)).save(title="上线安排", content=content,
                                                        source="claude-code", request_id="excerpt",
                                                        completeness="excerpt")
                save_config(replace(self.cfg, docs_home=library))
                try:
                    code, _out, err, client = self.ask("保存的上线安排说了什么？", reply={
                        "answer": "只保存了节选。", "sources": [f"doc:{doc['document_id']}"]})
                finally:
                    save_config(self.cfg)

                self.assertEqual(code, 0, err)
                handoff, = json.loads(client.calls[0]["user"])["handoffs"]
                self.assertEqual(handoff["content"], content)
                self.assertIs(handoff["excerpt"], True)

    def test_ask_includes_a_shorter_handoff_preview_when_space_is_tight(self):
        from xiaomao.documents import DocumentStore

        question = "上线安排说了什么？"
        _, _, _, client = self.ask(question)
        packet = json.loads(client.calls[0]["user"])
        packet.pop("question")
        budget = len(json.dumps(packet, ensure_ascii=False)) + 500

        library = Path(self.enterContext(tempfile.TemporaryDirectory()))
        draft = "草案：明天上线。\n"
        content = draft + '"\\\n补' * 385
        doc = DocumentStore(library).save(title="上线安排", content=content,
                                          source="claude-code", request_id="short-preview")
        save_config(replace(self.cfg, docs_home=str(library)))
        self.addCleanup(save_config, self.cfg)

        with patch("xiaomao.ask.PACKET_CHAR_BUDGET", budget):
            code, _out, err, client = self.ask(question)

        self.assertEqual(code, 0, err)
        packet = json.loads(client.calls[0]["user"])
        packet.pop("question")
        self.assertEqual(len(packet["handoffs"]), 1)
        handoff = packet["handoffs"][0]
        self.assertEqual(handoff["source"], f"doc:{doc['document_id']}")
        self.assertTrue(handoff["content"].startswith(draft))
        self.assertTrue(content.startswith(handoff["content"]))
        self.assertIs(handoff["excerpt"], True)
        self.assertLessEqual(len(json.dumps(packet, ensure_ascii=False)), budget)

    def test_brief_digest_does_not_follow_old_registration_or_read_raw_document(self):
        from dataclasses import replace
        from xiaomao.ask import project_briefs
        from xiaomao.briefing import BriefingSource, briefing_path_for, cache_paths, write_cache
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(self.cfg, home=tmp)
            spec = cfg.project("website")
            source = BriefingSource("website", briefing_path_for(cfg, "website"), "", "a" * 64, 0)
            write_cache(cfg, source, {"purpose": "原来的用途"}, model=cfg.ask_model, chunk_count=1)
            with patch("xiaomao.briefing.load_source", side_effect=AssertionError("read source")):
                self.assertEqual(project_briefs(cfg, "website")[0]["purpose"], "原来的用途")
                moved = replace(cfg, projects=[replace(spec, approved_root=tmp)])
                self.assertEqual(project_briefs(moved, "website"), [])
                self.assertEqual(project_briefs(replace(cfg, briefing_docs_root=tmp), "website"), [])
                body, meta = cache_paths(cfg, "website")
                body.write_text(body.read_text().replace("原来的用途", "错误的用途"))
                self.assertEqual(project_briefs(cfg, "website"), [])
                meta.unlink()
                self.assertEqual(project_briefs(cfg, "website"), [])

    def test_menu_offers_the_ask_dialog(self):
        from xiaomao.swiftbar import render_menu
        line = next(l for l in render_menu(self.home).splitlines() if l.startswith("问小猫…"))
        self.assertIn("ask-dialog.py", line)
        self.assertIn("terminal=false", line)

    def test_dialog_passes_text_only_as_argv(self):
        import importlib.util
        import base64
        spec = importlib.util.spec_from_file_location(
            "ask_dialog", Path(__file__).resolve().parents[1] / "scripts" / "ask-dialog.py")
        dialog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dialog)
        calls = []

        def fake_osascript(script, *args):
            calls.append((script, args))
            reply = 'x"; do shell script "rm -rf ~"' if "default answer" in script else "好"
            return type("P", (), {"returncode": 0, "stdout": reply})()
        payload = base64.urlsafe_b64encode(json.dumps([str(self.home)]).encode()).decode()
        seen = {}

        def fake_ask(ns, home, out, err):
            seen["q"] = ns.question
            out.write("ANSWER-TEXT")
            return 0
        with patch.object(dialog, "osascript", fake_osascript), patch("xiaomao.ask.ask_command", fake_ask):
            self.assertEqual(dialog.main(["ask-dialog.py", payload]), 0)
        self.assertEqual(seen["q"], 'x"; do shell script "rm -rf ~"')     # data, never script text
        self.assertTrue(all(arg not in script for script, args in calls for arg in args))
        self.assertEqual(calls[-1][1], ("ANSWER-TEXT",))


if __name__ == "__main__":
    unittest.main()
