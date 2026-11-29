"""Annotated product-level regressions; models are always local test doubles."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tests.helpers import git, init_repo, website_fixture_config
from xiaomao.collect import scan_authorized
from xiaomao.config import save_config
from xiaomao.daily import build_bundle, render_bundle
from xiaomao.store import open_db


class FeatureDailyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = init_repo(self.root / "repo")
        self.cfg = website_fixture_config(self.root / "home", self.repo)
        save_config(self.cfg)
        self.conn = self.enterContext(open_db(self.root / "home/xiaomao.sqlite"))

    def scan(self, at):
        with patch("xiaomao.collect.utc_now", return_value=at):
            scan_authorized(self.conn, self.cfg)

    def bundle(self):
        return build_bundle(self.cfg, self.conn, date="2026-10-02",
                            now=datetime(2026, 10, 2, 14, tzinfo=timezone.utc))

    def catalog(self):
        from xiaomao.feature_context import save_catalog
        save_catalog(self.conn, self.cfg, "website", {
            "purpose": "汇总每天的开发进展", "features": [
                {"id": "daily", "name": "每日工作总结", "paths": ["daily*.py"],
                 "symbols": ["report"], "priority": 3},
                {"id": "recovery", "name": "任务恢复", "paths": ["recover*.py"],
                 "symbols": ["recover"], "priority": 2},
            ]}, at="2026-10-01T12:00:00+00:00")

    def test_ten_files_one_capability_and_one_commit_two_capabilities(self):
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        for i in range(10):
            (self.repo / f"daily{i}.py").write_text("def report():\n    return 'all day'\n")
        (self.repo / "recover.py").write_text("def recover():\n    return 'retry'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "Two features across eleven files")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual({r["feature_name"] for r in records}, {"每日工作总结", "任务恢复"})
        self.assertEqual(len(records), 2)
        self.assertTrue(all(r["delivery"] == "committed" for r in records))
        body = render_bundle(self.bundle())
        self.assertIn("每日工作总结", body)
        self.assertNotIn("daily0.py", body)
        self.assertNotIn("Two features across eleven files", body)

    def test_project_background_and_code_context_are_frozen_at_observation(self):
        self.catalog()
        (self.repo / "README.md").write_text("# 每日工作总结\n汇总每天的开发进展。\n")
        (self.repo / "daily.py").write_text("def report():\n    return 'dirty only'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "baseline")
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'all day'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        before = self.bundle()["projects"][0]
        (self.repo / "README.md").write_text("# Tomorrow's unrelated project\n")
        (self.repo / "daily.py").write_text("def unrelated():\n    return 'tomorrow'\n")
        after = self.bundle()["projects"][0]
        self.assertEqual(before["feature_contexts"], after["feature_contexts"])
        self.assertNotIn("tomorrow", json.dumps(after))
        self.assertIn("report", json.dumps(after["activity"]))

    def test_main_report_has_four_product_sections_and_no_file_inventory(self):
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "recover.py").write_text("def recover():\n    return True\n")
        self.scan("2026-10-02T03:00:00+00:00")
        body = render_bundle(self.bundle())
        for section in ("今日总览", "各项目功能变化", "仍在推进的功能", "待确认与采集缺口"):
            self.assertIn(section, body)
        self.assertNotIn("recover.py", body)
        self.assertIn("功能影响待确认", body)

    def test_many_unassigned_ongoing_units_have_one_project_summary(self):
        for i in range(20):
            (self.repo / f"pending{i}.py").write_text(f"def pending{i}():\n    return True\n")
        self.scan("2026-10-01T13:00:00+00:00")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        body = render_bundle(bundle)
        ongoing = body.split("仍在推进的功能\n--------", 1)[1].split("待确认与采集缺口", 1)[0]
        self.assertEqual(sum(line.startswith("- ") for line in ongoing.splitlines()), 1)
        self.assertIn("功能归属待确认", ongoing)
        self.assertIn("不计为今日成果", ongoing)
        from xiaomao.feature_daily import project_units
        self.assertGreaterEqual(len(project_units(bundle["projects"][0])), 20)

    def test_two_functions_in_one_new_file_split_by_catalog_symbols(self):
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "combined.py").write_text("def report():\n    return 'summary'\n\ndef recover():\n    return 'retry'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual({r["feature_name"] for r in records}, {"每日工作总结", "任务恢复"})

    def test_deleted_function_is_attributed_to_its_catalog_feature(self):
        from xiaomao.feature_context import save_catalog
        from xiaomao.feature_daily import feature_records

        save_catalog(self.conn, self.cfg, "website", {"purpose": "管理笔记", "features": [
            {"id": "export", "name": "导出笔记", "symbols": ["export_notes"]},
            {"id": "print", "name": "打印笔记", "symbols": ["print_notes"]},
        ]}, at="2026-10-01T12:00:00+00:00")
        notes_files = {
            self.repo / "notes.py": "",
            self.repo / "notes_with_import.py": "import json\n\n\n",
        }
        export_function = "def export_notes():\n    return 'exported'\n\n\n"
        print_function = "def print_notes():\n    return 'printed'\n"
        for notes, header in notes_files.items():
            notes.write_text(header + export_function + print_function)
        git(self.repo, "add", *(notes.name for notes in notes_files))
        git(self.repo, "commit", "-m", "Add export and print features")
        self.scan("2026-10-01T13:00:00+00:00")

        for notes, header in notes_files.items():
            notes.write_text(header + print_function)
        self.scan("2026-10-02T03:00:00+00:00")
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual({r["feature_name"] for r in records}, {"导出笔记"})

    def test_yesterday_dirty_today_only_reports_the_new_delta(self):
        self.catalog()
        (self.repo / "daily.py").write_text("def report():\n    return 'yesterday'\n")
        self.scan("2026-10-01T13:00:00+00:00")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records, project_units
        project = self.bundle()["projects"][0]
        self.assertFalse(any(r["today"] for r in feature_records(project)))
        (self.repo / "daily.py").write_text("def report():\n    return 'today'\n")
        self.scan("2026-10-02T04:00:00+00:00")
        units = [u for u in project_units(self.bundle()["projects"][0]) if not u["ongoing_only"]]
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["before"], "    return 'yesterday'")
        self.assertEqual(units[0]["after"], "    return 'today'")
        self.assertEqual(units[0]["basis"], "observation_delta")

    def test_docs_plan_and_python_formatting_do_not_become_new_capabilities(self):
        self.catalog()
        (self.repo / "daily.py").write_text("def report():\n    return 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "baseline")
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report( ):\n    return (1)\n")
        (self.repo / "README.md").write_text("# 计划\n计划支持自动发布，尚未实现。\n")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records, model_packet, validate_records
        from tests.feature_helpers import response
        project = self.bundle()["projects"][0]
        self.assertEqual({r["change_type"] for r in feature_records(project)}, {"maintenance", "design"})
        packet = model_packet(self.bundle(), project)
        for unit in packet["units"]:
            payload = {"records": [{"feature_name": "自动发布", "change_type": "addition", "before": "",
                "after": "现在支持自动发布。", "impact": "", "unit_ids": [unit["unit_id"]],
                "support": [{"unit_id": unit["unit_id"], "side": "after", "quote": unit["after"]}]}]}
            self.assertEqual(validate_records(project, packet, payload)["accepted"], 0)

    def test_comment_only_commit_cannot_support_a_feature_claim_in_the_evening_report(self):
        code = "export const notes: string[] = [];\n"
        comment = "// TODO: 增加笔记导出"
        claim = "现在可以导出笔记"
        report = self.report_for_source_change("src/notes.ts", code, code + comment + "\n", comment,
                                               name="笔记导出", after=claim)
        self.assertNotIn(claim, report)
        self.assertIn("提交说明写着「记录笔记导出的计划」  🟢 已合并", report)

    def test_inline_comment_commit_cannot_support_a_feature_claim_in_the_evening_report(self):
        code = "export const notes: string[] = [];"
        comment = "// TODO: 增加笔记导出"
        claim = "现在可以导出笔记"
        report = self.report_for_source_change("src/notes.ts", code + "\n", f"{code} {comment}\n", comment,
                                               name="笔记导出", after=claim)
        self.assertNotIn(claim, report)
        self.assertIn("提交说明写着「记录笔记导出的计划」  🟢 已合并", report)

    def test_block_comment_commit_cannot_support_a_feature_claim_in_the_evening_report(self):
        opening = "/*\n" + "  Notes planning.\n" * 300
        closing = "*/\nexport const notes: string[] = [];\n"
        comment = "  TODO: 增加笔记导出"
        claim = "现在可以导出笔记"
        report = self.report_for_source_change("src/notes.ts", opening + closing, opening + comment + "\n" + closing,
                                               comment, name="笔记导出", after=claim)
        self.assertNotIn(claim, report)
        self.assertIn("提交说明写着「记录笔记导出的计划」  🟢 已合并", report)

    def test_shell_comment_commit_cannot_support_a_feature_claim_in_the_evening_report(self):
        code = "#!/bin/sh\nprintf '%s\\n' notes\n"
        comment = "# TODO: 增加笔记导出"
        claim = "现在可以导出笔记"
        report = self.report_for_source_change("src/notes.sh", code, code + comment + "\n", comment,
                                               name="笔记导出", after=claim)
        self.assertNotIn(claim, report)
        self.assertIn("提交说明写着「记录笔记导出的计划」  🟢 已合并", report)

    def test_comment_like_template_text_can_support_a_feature_claim_in_the_evening_report(self):
        opening = "export const notesHelp = `\n" + "Notes help.\n" * 4
        closing = "`;\n"
        example = "// example: a note starts here"
        claim = "笔记帮助文字增加了书写示例"
        report = self.report_for_source_change("src/notes.ts", opening + closing, opening + example + "\n" + closing,
                                               example, name="笔记帮助", after=claim)
        self.assertIn(f"{claim}  🟢 已合并", report)

    def test_comment_only_maintenance_cannot_claim_a_feature_in_the_evening_report_title(self):
        code = "export const notes: string[] = [];\n"
        comment = "// TODO: 增加笔记导出"
        claim = "现在可以导出笔记"
        report = self.report_for_source_change("src/notes.ts", code, code + comment + "\n", comment,
                                               name=claim, after="补充了笔记导出的计划。", kind="maintenance")
        title = next(line for line in report.splitlines() if line.startswith("★ "))
        self.assertNotIn(claim, title)
        self.assertNotIn(claim, report)
        self.assertIn("🟢 已合并", report)

    def report_for_source_change(self, path, before_source, after_source, quote, *, name, after, kind="addition"):
        from xiaomao.delivery_state import annotate_bundle
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        notes = self.repo / path
        notes.parent.mkdir()
        notes.write_text(before_source, encoding="utf-8")
        git(self.repo, "add", path)
        git(self.repo, "commit", "-m", "Add notes list")
        git(self.repo, "remote", "add", "origin", str(self.root / "remote.git"))
        self.scan("2026-10-01T13:00:00+00:00")

        notes.write_text(after_source, encoding="utf-8")
        git(self.repo, "commit", "-am", "记录笔记导出的计划")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        annotate_bundle(bundle)
        project, = bundle["projects"]
        packet = model_packet(bundle, project)
        unit, = packet["units"]
        uid = unit["unit_id"]
        result = validate_records(project, packet, {"records": [{
            "feature_name": name, "change_type": kind, "before": "", "after": after,
            "impact": "", "unit_ids": [uid],
            "support": [{"unit_id": uid, "side": "after", "quote": quote}],
        }]})
        return render_plain_summary(bundle, {project["repo_id"]: result})

    def test_model_quotes_direction_partial_failure_and_status_guards(self):
        from copy import deepcopy
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'all day'\n")
        (self.repo / "recover.py").write_text("def recover():\n    return 'retry'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        project = self.bundle()["projects"][0]
        packet = model_packet(self.bundle(), project)
        daily = dict(packet, units=[u for u in packet["units"]
                                   if u["path"] == "daily.py" and not u["ongoing_only"]])
        good = response(daily, "汇总全天的工作变化。")["json"]
        result = validate_records(project, packet, good)
        self.assertEqual(result["accepted"], 1)
        self.assertGreater(result["uninterpreted_units"], 0)
        self.assertEqual({r["feature_name"] for r in result["records"]}, {"每日工作总结", "任务恢复"})
        mutations = [
            {"after": "已上线并提升性能 90%"}, {"change_type": "fix"},
            {"feature_name": "无关支付功能"}, {"unit_ids": ["yesterday-or-forged"]},
            {"support": [{"unit_id": daily["units"][0]["unit_id"], "side": "before", "quote": "invented"}]},
        ]
        for change in mutations:
            bad = deepcopy(good)
            bad["records"][0].update(change)
            with self.subTest(change=change):
                self.assertEqual(validate_records(project, packet, bad)["accepted"], 0)

    def test_tests_alone_cannot_support_a_feature_claim_in_the_evening_report(self):
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_export.py").write_text(
            "def test_export():\n    assert export_notes() == 'notes'\n")
        git(self.repo, "add", "tests/test_export.py")
        claim = "笔记现在可以导出为文本"
        git(self.repo, "commit", "-m", claim)
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        commit, = project["commits"]
        export_test, = commit["files"]
        for path in ("tests/test_export.py", "src/export.spec.ts", "src/__tests__/export.ts"):
            with self.subTest(path=path):
                export_test["path"] = path
                packet = model_packet(bundle, project)
                payload = response(packet, claim)["json"]
                payload["records"][0].update(feature_name="笔记导出", change_type="addition")
                result = validate_records(project, packet, payload)
                self.assertEqual(result["accepted"], 0)
                report = render_plain_summary(bundle, {project["repo_id"]: result})
                self.assertNotIn(claim, report)
                self.assertIn("★ fixture · 测试维护", report)
                self.assertIn("更新了测试或测试样例", report)

                payload["records"][0].update(change_type="maintenance")
                result = validate_records(project, packet, payload)
                report = render_plain_summary(bundle, {project["repo_id"]: result})
                self.assertEqual(result["accepted"], 1)
                self.assertNotIn(claim, report)
                self.assertIn("更新了测试或测试样例", report)

    def test_test_whitespace_uses_a_test_heading_in_the_evening_report(self):
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        path = self.repo / "tests/test_export.py"
        path.parent.mkdir()
        path.write_text("def test_export():\n    assert export_notes() == 'notes'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "Add export test")
        self.scan("2026-10-01T13:00:00+00:00")
        path.write_text("def test_export():\n    assert export_notes()  ==  'notes'\n")
        git(self.repo, "commit", "-am", "Adjust whitespace in export test")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        packet = model_packet(bundle, project)
        unit, = packet["units"]
        self.assertEqual(unit["kind"], "maintenance")
        claim = "笔记现在可以导出为文本"
        payload = {"records": [{"feature_name": claim, "change_type": "maintenance", "before": "",
                                "after": "调整了间距", "impact": "", "unit_ids": [unit["unit_id"]],
                                "support": [{"unit_id": unit["unit_id"], "side": "after", "quote": unit["after"]}]}]}
        result = validate_records(project, packet, payload)
        report = render_plain_summary(bundle, {project["repo_id"]: result})
        self.assertEqual(result["accepted"], 1)
        self.assertNotIn(claim, report)
        self.assertIn("★ fixture · 测试维护", report)
        self.assertIn("更新了测试或测试样例", report)

    def test_common_test_paths_use_test_wording_in_both_reports(self):
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        self.scan("2026-10-01T13:00:00+00:00")
        sources = {
            "reader/tests.py": "def test_export():\n    assert export_notes() == 'notes'\n",
            "spec/export_spec.rb": "it 'exports notes' do\n  expect(export_notes).to eq('notes')\nend\n",
            "Tests/ReaderTests/ExportTests.swift": "func testExport() {\n    XCTAssertEqual(exportNotes(), \"notes\")\n}\n",
        }
        claim = "现在可以导出笔记"
        for hour, (rel, content) in enumerate(sources.items(), start=3):
            with self.subTest(path=rel):
                path = self.repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
                git(self.repo, "add", rel)
                git(self.repo, "commit", "-m", claim)
                self.scan(f"2026-10-02T{hour:02}:00:00+00:00")
                bundle = self.bundle()
                project, = bundle["projects"]
                packet = model_packet(bundle, project)
                packet["units"] = [u for u in packet["units"] if u["path"] == rel]
                payload = response(packet, claim)["json"]
                payload["records"][0].update(change_type="addition")
                result = validate_records(project, packet, payload)
                self.assertEqual(result["accepted"], 0)
                for notes in ({}, {project["repo_id"]: result}):
                    report = render_plain_summary(bundle, notes)
                    self.assertIn("更新了测试或测试样例", report)
                    self.assertNotIn(claim, report)

    def test_test_summary_keeps_each_delivery_state_after_model(self):
        from tests.feature_helpers import response
        from xiaomao.delivery_state import annotate_bundle
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        git(self.repo, "remote", "add", "origin", str(self.root / "remote.git"))
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "tests").mkdir()
        for name in ("export", "import"):
            path = f"tests/test_{name}.py"
            (self.repo / path).write_text(f"def test_{name}_notes():\n    assert {name}_notes() == 'notes'\n")
            git(self.repo, "add", path)
            git(self.repo, "commit", "-m", f"Test {name}")
            if name == "export":
                git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = annotate_bundle(self.bundle())
        project, = bundle["projects"]
        packet = model_packet(bundle, project)
        combined, = response(packet, "补齐笔记测试")["json"]["records"]
        combined.update(change_type="maintenance")
        separate = [dict(combined, unit_ids=[quote["unit_id"]], support=[quote])
                    for quote in combined["support"]]
        for records in ([], [combined], separate):
            with self.subTest(record_count=len(records)):
                result = validate_records(project, packet, {"records": records})
                self.assertEqual(result["accepted"], len(records))
                report = render_plain_summary(bundle, {project["repo_id"]: result})
                self.assertIn("更新了测试或测试样例  🟢 已合并", report)
                self.assertIn("更新了测试或测试样例  🟠 仅本机", report)

    def test_feature_is_merged_only_when_both_commits_are_confirmed(self):
        from tests.feature_helpers import response
        from xiaomao.delivery_state import annotate_bundle, commit_state
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        git(self.repo, "remote", "add", "origin", str(self.root / "remote.git"))
        self.scan("2026-10-01T13:00:00+00:00")
        for path, code in (("selection.ts", "export const selectNotes = notes => notes.filter(n => n.selected);"),
                           ("export.ts", "export const exportNotes = notes => selectNotes(notes).join(' ');")):
            (self.repo / path).write_text(code + "\n", encoding="utf-8")
            git(self.repo, "add", path)
            git(self.repo, "commit", "-m", path)
        second = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "update-ref", "refs/remotes/origin/main", second)
        self.scan("2026-10-02T03:00:00+00:00")

        claim = "现在可以将选中的笔记写成文本"
        for unreadable, suffix in ((None, "  🟢 已合并"), (second, "")):
            with self.subTest(unreadable=bool(unreadable)):
                def read_state(path, oid, view):
                    return None if oid == unreadable else commit_state(path, oid, view)

                with patch("xiaomao.delivery_state.commit_state", side_effect=read_state):
                    bundle = annotate_bundle(self.bundle())
                project, = bundle["projects"]
                packet = model_packet(bundle, project)
                payload = response(packet, claim)["json"]
                self.assertEqual(len(payload["records"][0]["unit_ids"]), 2)
                result = validate_records(project, packet, payload)
                report = render_plain_summary(bundle, {project["repo_id"]: result})
                line = next(line.strip() for line in report.splitlines() if claim in line)
                self.assertEqual(line, f"· {claim}{suffix}")

    def test_product_removal_does_not_support_an_addition_only_seen_in_tests(self):
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        product = self.repo / "notice.py"
        product.write_text("def old_notice():\n    return 'older notice'\n")
        git(self.repo, "add", "notice.py")
        git(self.repo, "commit", "-m", "Add a notice")
        self.scan("2026-10-01T13:00:00+00:00")
        product.unlink()
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_export.py").write_text("def test_export():\n    assert export_notes() == 'notes'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "Remove old notice and add an export test")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project, = bundle["projects"]
        packet = model_packet(bundle, project)
        removed = next(u for u in packet["units"] if u["path"] == "notice.py")
        added = next(u for u in packet["units"] if u["path"] == "tests/test_export.py")
        for kind, after, impact in (
            ("removal", "移除了旧提示，现在可以导出笔记", ""),
            ("behavior", "移除了旧提示", "新增了导出笔记的功能"),
            ("addition", "移除了旧提示，并支持导出笔记", ""),
        ):
            with self.subTest(kind=kind):
                record = {"feature_name": "笔记", "change_type": kind, "before": "", "after": after,
                          "impact": impact, "unit_ids": [removed["unit_id"], added["unit_id"]],
                          "support": [{"unit_id": u["unit_id"], "side": side, "quote": u[side]}
                                      for u, side in ((removed, "before"), (added, "after"))]}
                result = validate_records(project, packet, {"records": [record]})
                self.assertEqual(result["accepted"], 0)
                self.assertNotIn("导出笔记", render_plain_summary(bundle, {project["repo_id"]: result}))

    def test_large_commit_uses_full_path_list_to_choose_rule_wording(self):
        from xiaomao.change_evidence import MAX_FILES, commit_evidence
        from xiaomao.feature_render import render_plain_summary

        (self.repo / "tests").mkdir()
        for n in range(MAX_FILES + 1):
            (self.repo / f"tests/test_{n:03}.py").write_text("def test_note():\n    assert 'note'\n")
        claim = "现在可以导出笔记"
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", claim)
        commit = commit_evidence(self.repo, "HEAD")
        self.assertEqual((len(commit["files"]), commit["path_count"]), (MAX_FILES, MAX_FILES + 1))

        bundle = self.bundle()
        project, = bundle["projects"]
        project.update(commits=[dict(commit, evidence_id=f"commit:{commit['sha']}")], changed=True)
        report = render_plain_summary(bundle, {})
        self.assertNotIn(claim, report)
        self.assertIn("更新了测试或测试样例", report)
        project["commits"][0].pop("tests_only")
        report = render_plain_summary(bundle, {})
        self.assertNotIn(claim, report)
        self.assertIn("这条看不出具体做了什么", report)
        self.assertNotIn("测试维护", report)

        (self.repo / "writer.py").write_text("def export_notes():\n    return 'notes'\n")
        git(self.repo, "add", "writer.py")
        git(self.repo, "commit", "--amend", "--no-edit")
        mixed = commit_evidence(self.repo, "HEAD")
        self.assertNotIn("writer.py", {f["path"] for f in mixed["files"]})
        project["commits"] = [dict(mixed, evidence_id=f"commit:{mixed['sha']}")]
        self.assertIn(claim, render_plain_summary(bundle, {}))

    def test_mixed_project_has_no_test_only_heading(self):
        from xiaomao.feature_render import render_plain_summary

        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "bookmark.py").write_text("def bookmark(note):\n    note.starred = True\n")
        git(self.repo, "add", "bookmark.py")
        git(self.repo, "commit", "-m", "给笔记添加书签")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_export.py").write_text("def test_export():\n    assert export_notes() == 'notes'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "测试笔记导出")
        self.scan("2026-10-02T03:00:00+00:00")
        report = render_plain_summary(self.bundle(), {})
        self.assertIn("给笔记添加书签", report)
        self.assertIn("更新了测试或测试样例", report)
        self.assertIn("★ fixture\n", report)

    def test_product_code_quote_must_match_the_direction_of_the_claim(self):
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        product = self.repo / "notes.py"
        test = self.repo / "tests/test_export.py"
        test.parent.mkdir()
        product.write_text("def legacy():\n    return True\n")
        test.write_text("def test_export():\n    assert export_notes() == ''\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "Baseline")
        self.scan("2026-10-01T13:00:00+00:00")
        product.write_text("def legacy():\n    return False\n")
        test.write_text("def test_export():\n    assert export_notes() == 'notes'\n")
        git(self.repo, "commit", "-am", "Update old logic and export tests")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        packet = model_packet(bundle, project)
        code = next(u for u in packet["units"] if u["path"] == "notes.py")
        test_code = next(u for u in packet["units"] if u["path"] == "tests/test_export.py")
        for kind, claim, code_side, test_side in (
            ("addition", "笔记现在可以导出为文本", "before", "after"),
            ("removal", "移除了笔记导出功能", "after", "before"),
        ):
            with self.subTest(kind=kind):
                record = {"feature_name": "笔记导出", "change_type": kind, "before": "", "after": claim,
                          "impact": "", "unit_ids": [code["unit_id"], test_code["unit_id"]],
                          "support": [{"unit_id": u["unit_id"], "side": side, "quote": u[side]}
                                      for u, side in ((code, code_side), (test_code, test_side))]}
                result = validate_records(project, packet, {"records": [record]})
                self.assertEqual(result["accepted"], 0)
                self.assertNotIn(claim, render_plain_summary(bundle, {project["repo_id"]: result}))

    def test_additions_cannot_support_a_removal_in_the_evening_report(self):
        from tests.feature_helpers import response
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "notes.py").write_text("def export_notes():\n    return 'notes'\n")
        git(self.repo, "add", "notes.py")
        git(self.repo, "commit", "-m", "Add note export")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        packet = model_packet(bundle, project)

        added = response(packet, "增加了笔记导出功能。")["json"]
        added["records"][0].update(feature_name="笔记导出", change_type="addition")
        accepted = validate_records(project, packet, added)
        self.assertIn("增加了笔记导出功能", render_plain_summary(bundle, {project["repo_id"]: accepted}))

        claim = "移除了笔记导出功能"
        for change_type, field in (("removal", "after"), ("behavior", "after"),
                                   ("addition", "after"), ("addition", "impact")):
            with self.subTest(change_type=change_type, field=field):
                added["records"][0].update(change_type=change_type, after="增加了笔记导出功能。", impact="")
                added["records"][0][field] = claim + "。"
                rejected = validate_records(project, packet, added)
                report = render_plain_summary(bundle, {project["repo_id"]: rejected})
                self.assertNotIn(claim, report)
                self.assertIn("Add note export", report)

    def test_removed_code_can_support_a_removal_in_the_evening_report(self):
        from xiaomao.feature_daily import model_packet, validate_records
        from xiaomao.feature_render import render_plain_summary

        path = self.repo / "notes.py"
        path.write_text("def export_notes():\n    return 'notes'\n")
        git(self.repo, "add", "notes.py")
        git(self.repo, "commit", "-m", "Add note export")
        self.scan("2026-10-01T13:00:00+00:00")
        git(self.repo, "rm", "notes.py")
        git(self.repo, "commit", "-m", "Remove note export")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        packet = model_packet(bundle, project)
        removed = next(u for u in packet["units"] if "def export_notes" in u["before"] and not u["after"])
        record = {"feature_name": "笔记导出", "change_type": "removal", "before": "", "impact": "",
                  "after": "移除了笔记导出功能。", "unit_ids": [removed["unit_id"]],
                  "support": [{"unit_id": removed["unit_id"], "side": "before", "quote": removed["before"]}]}
        for change_type in ("removal", "behavior"):
            with self.subTest(change_type=change_type):
                record["change_type"] = change_type
                accepted = validate_records(project, packet, {"records": [record]})
                self.assertIn("移除了笔记导出功能", render_plain_summary(bundle, {project["repo_id"]: accepted}))

    def test_conflicting_worktrees_remain_separate(self):
        self.cfg.projects[0].worktree_policy = "all"
        self.catalog()
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked))
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'version one'\n")
        (linked / "daily.py").write_text("def report():\n    return 'version two'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual(len(records), 2)
        self.assertEqual(len({r["variant"] for r in records}), 2)
        self.assertTrue(all(r["feature_name"] == "每日工作总结" for r in records))

    def test_committed_then_reverted_has_no_net_new_capability(self):
        self.catalog()
        (self.repo / "daily.py").write_text("def report():\n    return 'original'\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "baseline")
        self.scan("2026-10-01T13:00:00+00:00")
        for value in ("attempt", "original"):
            (self.repo / "daily.py").write_text(f"def report():\n    return '{value}'\n")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-m", value)
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["progress"], "restored")
        self.assertEqual(records[0]["delivery"], "committed")

    def test_future_catalog_correction_does_not_rewrite_history(self):
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'all day'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        before = self.bundle()
        from xiaomao.feature_context import save_catalog
        save_catalog(self.conn, self.cfg, "website", {"purpose": "次日修正", "features": [
            {"id": "other", "name": "次日名称", "paths": ["daily.py"]}]}, at="2026-10-03T03:00:00+00:00")
        self.scan("2026-10-03T04:00:00+00:00")
        after = self.bundle()
        self.assertEqual(before["evidence_hash"], after["evidence_hash"])

    def test_partial_workspace_restore_does_not_claim_new_functionality(self):
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'temporary'\n")
        (self.repo / "recover.py").write_text("def recover():\n    return 'pending'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        (self.repo / "daily.py").unlink()
        self.scan("2026-10-02T04:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        daily = [r for r in records if r["feature_name"] == "每日工作总结"]
        self.assertEqual(len(daily), 1)
        self.assertEqual(daily[0]["progress"], "restored")

    def test_superseded_version_cannot_support_final_behavior(self):
        from xiaomao.feature_daily import model_packet, validate_records
        from tests.feature_helpers import response
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'first'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'second'\n")
        self.scan("2026-10-02T04:00:00+00:00")
        project = self.bundle()["projects"][0]
        packet = model_packet(self.bundle(), project)
        old = [u for u in packet["units"] if u["superseded"]]
        self.assertTrue(old)
        bad = response(dict(packet, units=old))["json"]
        self.assertEqual(validate_records(project, packet, bad)["accepted"], 0)

    def test_return_to_yesterdays_dirty_content_is_a_restored_attempt(self):
        self.catalog()
        original = "def report():\n    return 'yesterday draft'\n"
        (self.repo / "daily.py").write_text(original)
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'today attempt'\n")
        self.scan("2026-10-02T03:00:00+00:00")
        (self.repo / "daily.py").write_text(original)
        self.scan("2026-10-02T04:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        records = feature_records(self.bundle()["projects"][0])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["progress"], "restored")
        self.assertTrue(records[0]["has_ongoing"])

    def test_same_second_observations_keep_version_order(self):
        self.catalog()
        self.scan("2026-10-01T13:00:00+00:00")
        for value in ("first", "second"):
            (self.repo / "daily.py").write_text(f"def report():\n    return '{value}'\n")
            self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import project_units
        units = project_units(self.bundle()["projects"][0])
        first = [u for u in units if "first" in u["after"]]
        self.assertTrue(first)
        self.assertTrue(all(u["superseded"] for u in first))

    def test_changed_staging_area_does_not_masquerade_as_content_restore(self):
        self.catalog()
        original = "def report():\n    return 'draft'\n"
        (self.repo / "daily.py").write_text(original)
        self.scan("2026-10-01T13:00:00+00:00")
        git(self.repo, "add", "daily.py")
        self.scan("2026-10-02T03:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 'staged alternative'\n")
        git(self.repo, "add", "daily.py")
        (self.repo / "daily.py").write_text(original)
        self.scan("2026-10-02T04:00:00+00:00")
        from xiaomao.feature_daily import project_units
        units = project_units(self.bundle()["projects"][0])
        self.assertFalse(any(u["net_restored"] for u in units))

    def test_context_redaction_and_budget_do_not_expose_secrets(self):
        (self.repo / "README.md").write_text('purpose\npassword = "never-persist-context"\n'
            'private_key = "never-persist-private"\nclientSecret = "never-persist-client"\n')
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text('def report():\n    password = "never-persist-code"\n    return 1\n')
        self.scan("2026-10-02T03:00:00+00:00")
        self.assertNotIn("never-persist", "\n".join(self.conn.iterdump()))
        with patch("xiaomao.ops.storage_over_budget", return_value=True):
            (self.repo / "daily.py").write_text("def report():\n    return 'budgeted-away'\n")
            self.scan("2026-10-02T04:00:00+00:00")
        self.assertNotIn("budgeted-away", "\n".join(self.conn.iterdump()))

    def test_briefing_cache_is_reused_as_static_background(self):
        from xiaomao.briefing import write_cache, load_source, empty_understanding
        docs = Path(self.cfg.briefing_docs_root) / "website"
        docs.mkdir(parents=True)
        (docs / "00-项目说明.md").write_text("# 小猫\n用途：每日开发总结\n")
        source, _ = load_source(self.cfg, "website")
        understanding = empty_understanding()
        understanding["purpose"] = "每日开发总结"
        with patch("xiaomao.briefing.utc_now", return_value="2026-10-01T12:00:00+00:00"):
            write_cache(self.cfg, source, understanding, model="fake", chunk_count=1)
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return 1\n")
        self.scan("2026-10-02T03:00:00+00:00")
        contexts = self.bundle()["projects"][0]["feature_contexts"].values()
        self.assertTrue(any(c["purpose"] == "每日开发总结" for c in contexts))
        self.assertTrue(all(c["usage"] == "static_background_only" for c in contexts))

    def test_small_behavior_change_ranks_above_large_maintenance(self):
        self.catalog()
        (self.repo / "daily.py").write_text("def report():\n    return False\n")
        for i in range(12):
            (self.repo / f"recover{i}.py").write_text("def recover():\n    return 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "baseline")
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return True\n")
        for i in range(12):
            (self.repo / f"recover{i}.py").write_text("def recover( ):\n    return (1)\n")
        self.scan("2026-10-02T03:00:00+00:00")
        from xiaomao.feature_daily import feature_records
        rows = feature_records(self.bundle()["projects"][0])
        self.assertEqual(rows[0]["feature_name"], "每日工作总结")
        self.assertEqual(rows[1]["change_type"], "maintenance")

    def test_catalog_command_read_only_show_and_append_only_corrections(self):
        import io
        from contextlib import redirect_stdout
        from xiaomao.cli import main
        self.catalog()
        self.conn.commit()
        output = io.StringIO()
        before = self.conn.total_changes
        with redirect_stdout(output), patch("xiaomao.ollama_runtime.OllamaClient", side_effect=AssertionError("model")):
            self.assertEqual(main(["--home", self.cfg.home, "features", "show", "--project", "website"]), 0)
        self.assertIn("每日工作总结", output.getvalue())
        self.assertEqual(before, self.conn.total_changes)
        source = self.root / "correction.json"
        source.write_text(json.dumps({"purpose": "修正描述", "features": [
            {"id": "daily", "name": "开发日报", "paths": ["daily*.py"]}]}))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--home", self.cfg.home, "features", "set", "--project", "website", "--file", str(source)]), 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM feature_catalogs").fetchone()[0], 2)

    def test_old_evidence_without_context_degrades_and_never_reads_live_code(self):
        self.scan("2026-10-01T13:00:00+00:00")
        (self.repo / "daily.py").write_text("def report():\n    return True\n")
        self.scan("2026-10-02T03:00:00+00:00")
        bundle = self.bundle()
        project = bundle["projects"][0]
        project["feature_contexts"] = {}
        for event in project["activity"] + project["ongoing"]:
            for file in event["files"]:
                file.pop("units", None)
                file.pop("snapshot", None)
        with patch("xiaomao.change_evidence.file_text", side_effect=AssertionError("live read")):
            body = render_bundle(bundle)
        self.assertIn("缺少当时的项目背景", body)
        self.assertIn("功能影响待确认", body)

    def test_context_cache_directory_cannot_escape_home(self):
        from xiaomao.briefing import write_cache, load_source, empty_understanding
        from xiaomao.feature_context import _briefing
        docs = Path(self.cfg.briefing_docs_root) / "website"
        docs.mkdir(parents=True)
        (docs / "00-项目说明.md").write_text("# 项目\n用途：测试背景\n")
        source, _ = load_source(self.cfg, "website")
        understanding = empty_understanding()
        understanding["purpose"] = "越出小猫目录的缓存"
        with patch("xiaomao.briefing.utc_now", return_value="2026-10-01T12:00:00+00:00"):
            cache = write_cache(self.cfg, source, understanding, model="fake", chunk_count=1)
        outside = self.root / "other-cache"
        cache.parent.rename(outside)
        cache.parent.symlink_to(outside, target_is_directory=True)
        self.assertIsNone(_briefing(self.cfg, "website", "2026-10-02T03:00:00+00:00"))

    def test_legacy_unbound_model_note_cannot_bypass_functional_validation(self):
        from xiaomao.reports import render_daily, write_daily
        self.scan("2026-10-01T13:00:00+00:00")
        body = render_daily(self.cfg, self.conn, date="2026-10-02", model_note="功能已经上线")
        self.assertNotIn("功能已经上线", body)
        path = write_daily(self.cfg, self.conn, date="2026-10-02", model_note="功能已经上线", model_ok=True)
        self.assertNotIn("功能已经上线", path.read_text())


if __name__ == "__main__":
    unittest.main()
