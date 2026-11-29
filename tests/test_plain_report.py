"""Plain evening report on the synthetic four-state scenario."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.plain_scenario import NOW, build, make_day
from xiaomao.daily_jobs import run_daily
from xiaomao.feature_render import BANNED_TERMS, PLAIN_MAX_LINES, plain_menu_lines, render_plain_summary


class PlainReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.cfg, cls.repos = build(Path(cls._tmp.name))
        make_day(cls.cfg, cls.repos)
        with patch("xiaomao.collect.utc_now", return_value=NOW.isoformat()):
            cls.dest = run_daily(cls.cfg, date="2026-10-02", now=NOW)[0]
        cls.body = cls.dest.read_text()
        cls.evidence = (Path(cls.cfg.home) / "reports/daily-evidence/2026-10-02.txt").read_text()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def line(self, text):
        return next(l for l in self.body.splitlines() if text in l)

    def test_first_line_and_shape(self):
        lines = self.body.splitlines()
        self.assertEqual(lines[0], "小猫晚报 · 10月2日（周五）")
        self.assertEqual(lines[1], "今天 3 个项目有进展，xiuqiu-site 有 1 个提交还没推送。")
        self.assertLessEqual(len(lines), PLAIN_MAX_LINES)
        self.assertLessEqual(sum(l.startswith("★ ") for l in lines), 3)
        for term in BANNED_TERMS:
            self.assertNotIn(term, self.body)

    def test_each_of_four_states(self):
        self.assertIn("🟢 已合并", self.line("筛选可一键清除"))
        self.assertIn("🔵 已推送", self.line("数据来源可配置"))
        self.assertIn("🟠 仅本机", self.line("空结果提示"))
        self.assertIn("另有 1 处改动还没提交", self.body)

    def test_rule_report_attributes_commit_title_separately_from_code_state(self):
        bundle = self._export_bundle()
        project, = bundle["projects"]
        for subject, text in (
            ("测试全部通过，已上线", "提交说明写着「测试全部通过，已上线」"),
            ("这条看不出具体做了什么", "提交说明写着「这条看不出具体做了什么」"),
            ("", "这条看不出具体做了什么"),
            ("未核实的提交标题", "这条看不出具体做了什么"),
        ):
            with self.subTest(subject=subject):
                project["commits"][0]["subject"] = subject
                line = f"{text}  🟢 已合并"
                self.assertIn(f"  · {line}", render_plain_summary(bundle, {}).splitlines())
                self.assertIn(f"读书笔记：{line}", plain_menu_lines(bundle, {}))

    def test_default_branch_not_main(self):
        self.assertIn("🟢 已合并", self.line("对账异常时暂停签名"))   # on trunk
        self.assertIn("🔵 已推送", self.line("对账恢复入口"))         # only on a branch named main

    def test_project_without_remote_shows_first_two_states_only(self):
        self.assertIn("★ 笔记工具（无远端）", self.body)
        self.assertIn("🟠 仅本机", self.line("待办列表"))
        section = self.body.split("★ 笔记工具", 1)[1].split("\n\n", 1)[0]
        self.assertNotIn("已推送", section)
        self.assertNotIn("已合并", section)

    def test_quiet_projects_and_next_steps(self):
        self.assertIn("今天没动：旷野之心", self.body)
        # Only baselines and collection intervals here: nothing failed, no issue line.
        self.assertNotIn("采集问题", self.body)
        self.assertIn("首次观察只建立基线", self.evidence)
        steps = self.body.split("明天从这里继续\n", 1)[1].split("\n\n", 1)[0].splitlines()
        self.assertTrue(2 <= len(steps) <= 3)
        self.assertIn("推送本地的 1 个提交", steps[0])

    def test_menu_uses_the_same_plain_wording(self):
        from xiaomao.menu_briefing import parse_menu_briefing
        menu = (Path(self.cfg.home) / "reports/briefing/menu-2026-10-02.txt").read_text()
        today, idle, _model_used = parse_menu_briefing(menu)
        self.assertEqual(today[0], self.body.splitlines()[1])
        self.assertEqual(today[1], "xiuqiu-site：提交说明写着「空结果提示」  🟠 仅本机（另有 2 项）")
        self.assertIn("笔记工具（无远端）：提交说明写着「待办列表」  🟠 仅本机", today)
        self.assertEqual(today[-1], "明天先：xiuqiu-site：推送本地的 1 个提交")
        self.assertLessEqual(len(today), 5)
        for term in (*BANNED_TERMS, "待确认", "部分覆盖", "未观察到新增变化", "历史活跃度"):
            self.assertNotIn(term, menu)
        self.assertNotIn("旷野之心", "".join(today))

    def test_evidence_keeps_full_detail(self):
        self.assertIn("功能日报（完整版）", self.evidence)
        self.assertIn("代码位置（生成时）", self.evidence)
        self.assertIn("依据：origin/HEAD", self.evidence)
        self.assertIn("refs/remotes/origin/trunk", self.evidence)

    def test_busy_day_like_10_13_stays_within_limits(self):
        """7 projects, dozens of commits and 72 dirty files, many gaps (10-13 shape)."""
        def project(i, commits, dirty, has_remote=True):
            shas = [f"{i:02d}{n:038d}" for n in range(commits)]
            states = ["merged", "pushed", "local"]
            return {"project_id": f"p{i}", "display_name": f"项目{i}", "repo_id": f"r{i}",
                    "changed": bool(commits or dirty), "trees": [], "activity": [],
                    "commits": [{"sha": s, "subject": f"功能变化 {n}：" + "很长的说明" * 20,
                                 "evidence_id": f"commit:r{i}:{s}", "files": []} for n, s in enumerate(shas)],
                    "ongoing": [{"tree_id": "t", "files": [{"path": f"f{n}.py"} for n in range(dirty)],
                                 "observation_id": f"o{i}"}] if dirty else [],
                    # Routine gaps (not counted) plus one real scan failure per project.
                    "gaps": ["首次接入或缺少窗口起点基线；此前未提交修改不可恢复",
                             "采集缺口：2026-10-13T01:00:00+00:00 → 2026-10-13T03:00:00+00:00",
                             f"t{i}: 采集 error"],
                    "limitations": ["a.py: diff_truncated", "b.py: metadata_only", "c.py: unreadable"],
                    "delivery_state": {"has_remote": has_remote, "default_ref": "refs/remotes/origin/main",
                                       "default_basis": "remote_head", "errors": [],
                                       "commits": {s: states[n % 3] if has_remote else "local"
                                                   for n, s in enumerate(shas)},
                                       "unpushed": shas[2::3], "dirty_files": dirty, "dirty_trees": 1 if dirty else 0}}
        bundle = {"window": {"date": "2026-10-13"}, "preview": False,
                  "inventory_errors": ["/x: inventory_depth_limit", "p1: /y: worktree_metadata_unavailable"],
                  "candidates": [{"path": "/x"}],
                  "projects": [project(1, 12, 72), project(2, 9, 3), project(3, 4, 0, has_remote=False),
                               project(4, 2, 1), project(5, 0, 0), project(6, 0, 0), project(7, 0, 0)]}
        text = render_plain_summary(bundle, {})
        lines = text.splitlines()
        self.assertLessEqual(len(lines), PLAIN_MAX_LINES)
        self.assertLessEqual(sum(l.startswith("★ ") for l in lines), 3)
        for term in BANNED_TERMS:
            self.assertNotIn(term, text)
        self.assertIn("今天没动：项目5、项目6、项目7", text)
        # 7 scan errors + 7 unreadable files + 1 inventory read failure = 15;
        # baselines, intervals, truncation, depth limit and candidates are not counted.
        self.assertIn("15 处采集问题，详见依据 → 菜单「查看依据」", lines)
        self.assertEqual(sum("采集问题" in l for l in lines), 1)
        self.assertIn("· 项目4：", text)                 # 4th active project folded to one line
        self.assertIn("72 处未提交改动，建议分批提交", text)
        self.assertTrue(all(len(l) <= 90 for l in lines), max(lines, key=len))

    def test_squash_merged_copy_shows_once_and_no_false_merge_step(self):
        from tests.helpers import git
        from tests.plain_scenario import _commit, _with_remote
        from xiaomao.delivery_state import annotate_project
        from xiaomao.inventory import metadata

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = _with_remote(root, "notes", "main")
        git(repo, "switch", "-c", "display")
        _commit(repo, "title.py", 'TITLE = "笔记"\n', "调整显示", "2026-10-02T02:00:00+00:00")
        title = git(repo, "rev-parse", "HEAD").stdout.strip()
        _commit(repo, "color.py", 'COLOR = "blue"\n', "调整显示", "2026-10-02T03:00:00+00:00")
        color = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "switch", "-c", "old-main", "main")
        _commit(repo, "title.py", 'TITLE = "笔记"\n', "先前合并的标题改动", "2026-10-01T04:00:00+00:00")
        old_landed = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "switch", "main")
        git(repo, "merge", "--squash", title)
        git(repo, "commit", "-m", "调整显示 (#129)")
        landed = git(repo, "rev-parse", "HEAD").stdout.strip()
        _commit(repo, "font.py", 'FONT = "serif"\n', "调整显示", "2026-10-02T05:00:00+00:00")
        same_name = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "push", "origin", "main")
        git(repo, "switch", "display")
        fixture_remote = "https://github.com/xoqiu09/fixture.git"
        git(repo, "remote", "set-url", "origin", fixture_remote)

        fresh_tree = {"tree_id": "fresh", "path": str(repo), "head": color}
        stale_trees = []
        for name in ("a-stale", "z-stale"):
            stale = root / name
            git(root, "clone", str(root / "notes.git"), str(stale))
            git(stale, "fetch", str(repo), "old-main", "display")
            git(stale, "update-ref", "refs/remotes/origin/main", old_landed)
            git(stale, "switch", "--detach", old_landed)
            git(stale, "remote", "set-url", "origin", fixture_remote)
            stale_trees.append({"tree_id": name, "path": str(stale), "head": old_landed})

        for scenario, extra_trees, shas, expected in (
            ("same name, local", [], [title, color], ["提交说明写着「调整显示」  🟢 已合并", "提交说明写着「调整显示」  🟠 仅本机"]),
            ("matching change", [], [title, landed], ["提交说明写着「调整显示 (#129)」  🟢 已合并"]),
            ("same name, different merged change", [], [title, same_name], ["提交说明写着「调整显示」  🟢 已合并"] * 2),
            ("stale copy first", stale_trees[:1], [title, landed], ["提交说明写着「调整显示 (#129)」  🟢 已合并"]),
            ("fresh copy first", stale_trees[1:], [title, landed], ["提交说明写着「调整显示 (#129)」  🟢 已合并"]),
        ):
            with self.subTest(scenario=scenario):
                project = {"project_id": "notes", "display_name": "笔记", "repo_id": metadata(str(repo))["repo_id"],
                           "changed": True, "activity": [], "ongoing": [], "gaps": [], "limitations": [],
                           "trees": [fresh_tree, *extra_trees],
                           "commits": [{"sha": sha, "subject": git(repo, "show", "-s", "--format=%s", sha).stdout.strip(),
                                        "evidence_id": f"commit:notes:{sha}", "files": []} for sha in shas]}
                info = annotate_project(project, NOW)
                self.assertEqual(info["commits"][title], "merged")
                self.assertIn(title, info["merged_by_content"])
                bundle = {"window": {"date": "2026-10-02"}, "inventory_errors": [], "projects": [project]}
                text = render_plain_summary(bundle, {})
                self.assertCountEqual([line.strip()[2:] for line in text.splitlines() if line.startswith("  · ")],
                                      expected)
                self.assertNotIn("还没合进", text)

    def test_validated_model_record_replaces_rule_line(self):
        from xiaomao.daily import build_bundle
        from xiaomao.delivery_state import annotate_bundle
        from xiaomao.feature_daily import project_units
        from xiaomao.store import open_db_readonly
        with open_db_readonly(Path(self.cfg.home) / "xiaomao.sqlite") as conn:
            bundle = build_bundle(self.cfg, conn, date="2026-10-02", now=NOW)
        annotate_bundle(bundle)
        site = next(p for p in bundle["projects"] if p["display_name"] == "xiuqiu-site")
        merged_sha = next(s for s, st in site["delivery_state"]["commits"].items() if st == "merged")
        units = [u for u in project_units(site) if u.get("sha") == merged_sha]
        record = {"record_id": "feature:x", "feature_name": "简报筛选", "after": "没有结果时可以一键清除筛选。",
                  "impact": "", "progress": "behavior", "today": True, "priority": 3, "variant": "",
                  "interpretation": "model_static", "unit_ids": [u["unit_id"] for u in units]}
        text = render_plain_summary(bundle, {site["repo_id"]: {"records": [record], "accepted": 1}},
                                    supplemented=True)
        self.assertIn("· 已补充解读", text.splitlines()[0])
        self.assertIn("没有结果时可以一键清除筛选  🟢 已合并", text)
        self.assertNotIn("筛选可一键清除", text)

    @staticmethod
    def _export_bundle():
        sha = "a" * 40
        project = {"project_id": "notes", "display_name": "读书笔记", "repo_id": "notes",
                   "changed": True, "activity": [], "gaps": [], "limitations": [],
                   "commits": [{"sha": sha, "subject": "导出时保留笔记标题", "evidence_id": "commit:notes",
                                "tree_id": "main", "context_version": "export",
                                "files": [{"path": "export.py", "units": [
                                    {"kind": "code", "after": "row.insert(0, note.title)", "basis": "diff"}]}]}],
                   "ongoing": [{"tree_id": "draft", "observation_id": "yesterday", "context_version": "export",
                                "files": [{"path": "draft_export.py", "units": [
                                    {"kind": "code", "after": "return csv.writer(output)", "basis": "diff"}]}]}],
                   "feature_contexts": {"export": {"features": [
                       {"id": "export", "name": "笔记导出", "priority": 3, "paths": ["*export.py"]}]}},
                   "delivery_state": {"has_remote": True, "commits": {sha: "merged"}, "dirty_files": 1}}
        return {"window": {"date": "2026-10-02"}, "scope": [], "inventory_errors": [], "projects": [project]}

    def test_yesterdays_model_note_does_not_hide_todays_merged_commit(self):
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records

        bundle = self._export_bundle()
        project, = bundle["projects"]
        old_explanation = "笔记可以导出为逗号分隔的文件。"
        merged_line = "提交说明写着「导出时保留笔记标题」  🟢 已合并"
        self.assertIn(merged_line, render_plain_summary(bundle, {}))
        packet = model_packet(bundle, project)
        old_units = [unit for unit in packet["units"] if unit["ongoing_only"]]
        payload = response(dict(packet, units=old_units), old_explanation)["json"]
        note = validate_records(project, packet, payload)
        self.assertEqual(note["accepted"], 1)
        text = render_plain_summary(bundle, {project["repo_id"]: note}, supplemented=True)
        self.assertIn(merged_line, text)
        self.assertNotIn(old_explanation.rstrip("。"), text)

    def test_model_cannot_use_old_draft_to_describe_todays_merged_commit(self):
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records

        bundle = self._export_bundle()
        project, = bundle["projects"]
        packet = model_packet(bundle, project)
        explanation = "导出的每行都会保留笔记标题。"
        note = validate_records(project, packet, response(packet, explanation)["json"])
        text = render_plain_summary(bundle, {"notes": note}, supplemented=bool(note["accepted"]))

        self.assertIn("提交说明写着「导出时保留笔记标题」  🟢 已合并", text)
        self.assertNotIn(explanation.rstrip("。"), text)
        self.assertEqual((note["accepted"], note["rejected"]), (0, 1))
        self.assertCountEqual([record["today"] for record in note["records"]], [True, False])

    def test_regenerating_a_day_ignores_old_interpretation_cache(self):
        import json
        from dataclasses import replace
        from unittest.mock import Mock

        from xiaomao.daily_jobs import _hash, summarize_projects
        from xiaomao.feature_daily import model_packet
        from xiaomao.store import open_db

        bundle = self._export_bundle()
        project, = bundle["projects"]
        packet = model_packet(bundle, project)
        stale = {"accepted": 1, "records": [{
            "record_id": "feature:old-export", "feature_name": "笔记导出",
            "after": "笔记可以导出为逗号分隔的文件。", "impact": "",
            "progress": "continuing", "today": True, "priority": 3, "variant": "",
            "interpretation": "model_static", "unit_ids": [unit["unit_id"] for unit in packet["units"]],
        }]}
        old_text = render_plain_summary(bundle, {"notes": stale}, supplemented=True)
        self.assertIn("笔记可以导出为逗号分隔的文件  🟡 未提交", old_text)

        for version in ("functional-daily-v8-reader-detail", "functional-daily-v9-removal-evidence"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as home:
                cfg = replace(self.cfg, home=home)
                model = cfg.depth_candidates[0] if cfg.depth_candidates else cfg.lite_model
                key = _hash([version, model, cfg.depth_candidates, bundle["scope"], packet])
                with open_db(Path(home) / "xiaomao.sqlite") as conn:
                    conn.execute("INSERT INTO daily_model_cache VALUES (?,?)", (key, json.dumps(stale)))
                client = Mock()
                client.generate_json.return_value = {"json": {"records": []}}

                notes = summarize_projects(cfg, bundle, client)
                text = render_plain_summary(bundle, notes)
                self.assertIn("提交说明写着「导出时保留笔记标题」  🟢 已合并", text)
                self.assertNotIn("笔记可以导出为逗号分隔的文件", text)
                client.generate_json.assert_called_once()


if __name__ == "__main__":
    unittest.main()
