from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from shlex import quote
from unittest.mock import patch

from xiaomao.cli import main
from xiaomao.config import load_config, save_config
from xiaomao.schedule import DAILY_LABEL, DAILY_PLIST_NAME, LABEL, PLIST_NAME
from xiaomao.store import get_meta, open_db_readonly
from tests.helpers import init_repo, website_fixture_config


class CliTests(unittest.TestCase):
    def test_init_starts_with_no_registered_projects(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "home"
        with (
            patch("xiaomao.config._WS", str(root / "workspace")),
            patch("xiaomao.config._HOME", str(root / "user")),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--home", str(home), "init"]), 0)

        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["projects"], [], "a fresh home should have no projects")

    def test_pause_and_resume_scan_with_xiaomao_home_skip_scheduler(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        user_home = root / "user"
        launch_agents = user_home / "Library" / "LaunchAgents"
        launch_agents.mkdir(parents=True)
        for name in (PLIST_NAME, DAILY_PLIST_NAME):
            (launch_agents / name).touch()
        trial_home = root / "trial"
        db = trial_home / "xiaomao.sqlite"
        output = io.StringIO()

        with (
            patch.dict(os.environ, {"HOME": str(user_home), "XIAOMAO_HOME": str(trial_home)}),
            patch("xiaomao.schedule.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as scheduler,
            redirect_stdout(output),
        ):
            self.assertEqual(main(["pause", "scan"]), 0)
            with open_db_readonly(db) as conn:
                self.assertEqual(get_meta(conn, "scan_paused"), "1")
            self.assertEqual(main(["resume", "scan"]), 0)
            with open_db_readonly(db) as conn:
                self.assertEqual(get_meta(conn, "scan_paused"), "0")

        self.assertEqual([call.args[0][1] for call in scheduler.call_args_list], [])
        self.assertEqual(output.getvalue().count("仅修改当前数据目录的扫描状态"), 2)

    def test_pause_and_resume_scan_with_case_alias_of_formal_home_use_scheduler(self) -> None:
        user_home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        installed_home = user_home / "Library" / "Application Support" / "Xiaomao"
        installed_home.mkdir(parents=True)
        alias = installed_home.with_name("xiaomao")
        if not alias.is_dir():
            self.skipTest("requires a case-insensitive filesystem")

        launch_agents = user_home / "Library" / "LaunchAgents"
        launch_agents.mkdir()
        for name in (PLIST_NAME, DAILY_PLIST_NAME):
            (launch_agents / name).touch()

        with (
            patch.dict(os.environ, {"HOME": str(user_home), "XIAOMAO_HOME": str(alias)}),
            patch("xiaomao.schedule.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as scheduler,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["pause", "scan"]), 0)
            self.assertEqual(main(["resume", "scan"]), 0)

        self.assertEqual(
            [(call.args[0][1], Path(call.args[0][-1]).name) for call in scheduler.call_args_list],
            [
                ("bootout", PLIST_NAME),
                ("bootout", DAILY_PLIST_NAME),
                ("bootstrap", PLIST_NAME),
                ("bootstrap", DAILY_PLIST_NAME),
                ("print", LABEL),
                ("print", DAILY_LABEL),
            ],
        )

    def test_resume_scan_checks_whether_both_jobs_are_loaded(self) -> None:
        user_home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = user_home / "Library" / "Application Support" / "Xiaomao"
        launch_agents = user_home / "Library" / "LaunchAgents"
        launch_agents.mkdir(parents=True)
        for name in (PLIST_NAME, DAILY_PLIST_NAME):
            (launch_agents / name).touch()

        for boot, status, code, message in (
            ((0, 5), (0, 113), 1, "扫描已恢复，晚报未恢复"),
            ((0, 0), (0, 113), 1, "扫描已恢复，晚报未恢复"),
            ((5, 0), (113, 0), 1, "扫描未恢复，晚报已恢复"),
            ((5, 5), (0, 0), 0, "扫描和晚报已恢复"),
            ((0, None), (0, 113), 1, "扫描已恢复，晚报未恢复"),
            ((None, 0), (113, 0), 1, "扫描未恢复，晚报已恢复"),
            ((0, None), (0, 0), 0, "扫描和晚报已恢复"),
            ((0, 0), (None, 0), 1, "扫描状态没查到，晚报已恢复"),
            ((0, 0), (0, None), 1, "扫描已恢复，晚报状态没查到"),
        ):
            with self.subTest(bootstrap=boot, print_status=status):
                returns = {"bootstrap": dict(zip((PLIST_NAME, DAILY_PLIST_NAME), boot)),
                           "print": dict(zip((LABEL, DAILY_LABEL), status))}
                calls = []

                def launchctl(argv, *, timeout, **_kwargs):
                    command, job = argv[1], Path(argv[-1]).name
                    calls.append((command, job))
                    returncode = returns[command][job]
                    if returncode is None:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    return subprocess.CompletedProcess(argv, returncode, "", "")

                output = io.StringIO()
                with (
                    patch.dict(os.environ, {"HOME": str(user_home)}),
                    patch("xiaomao.schedule.subprocess.run", side_effect=launchctl),
                    redirect_stdout(output), redirect_stderr(output),
                ):
                    result = main(["--home", str(home), "resume", "scan"])
                self.assertEqual(
                    calls, [("bootstrap", PLIST_NAME), ("bootstrap", DAILY_PLIST_NAME),
                            ("print", LABEL), ("print", DAILY_LABEL)], output.getvalue(),
                )
                self.assertEqual(result, code, output.getvalue())
                self.assertIn(message, output.getvalue())

    def test_cli_init_doctor_scan_status(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = init_repo(root / "repo")
        home = root / "home"
        cfg = website_fixture_config(home, repo, extra_root=root)
        home.mkdir(parents=True)
        save_config(cfg)

        buf = io.StringIO()
        # This is a CLI regression fixture, not acceptance of the installed
        # LaunchAgents, external disk, or running Ollama process.
        unavailable_job = subprocess.CompletedProcess([], 1, "", "NOT_RUN: isolated fixture")
        volume = {
            "mount": cfg.external.mount, "mounted": False, "status": "unknown",
            "expected_uuid": None, "actual_uuid": None, "note": "isolated fixture",
        }
        ollama = {
            "cli": None, "host": "isolated", "reachable": False,
            "models_dir": cfg.external.models_dir, "models_dir_exists": False,
        }
        with (
            redirect_stdout(buf),
            patch("xiaomao.doctor.volume_present", return_value=False),
            patch("xiaomao.doctor.volume_report", return_value=volume),
            patch("xiaomao.doctor._ollama_info", return_value=ollama),
            patch("xiaomao.ollama_runtime.ollama_bin", return_value=None),
            patch("xiaomao.schedule.print_job", return_value=unavailable_job),
            patch("xiaomao.schedule.print_daily_job", return_value=unavailable_job),
            patch("xiaomao.ollama_runtime.inspect_running", return_value={"reachable": False, "host": "isolated"}),
            patch("xiaomao.ollama_runtime.api_get", return_value=None),
            patch("xiaomao.ollama_runtime.OllamaClient") as model_client,
        ):
            self.assertEqual(main(["--home", str(home), "init"]), 0)
            self.assertEqual(main(["--home", str(home), "doctor"]), 0)
            self.assertEqual(main(["--home", str(home), "scan", "--project", "website"]), 0)
            self.assertEqual(main(["--home", str(home), "status", "--project", "website"]), 0)
            self.assertEqual(main(["--home", str(home), "daily", "--date", "2026-09-20"]), 0)
            self.assertEqual(main(["--home", str(home), "latest", "daily"]), 0)
            self.assertEqual(main(["--home", str(home), "pause", "infer"]), 0)
            self.assertEqual(main(["--home", str(home), "resume", "infer"]), 0)
            self.assertEqual(main(["--home", str(home), "health"]), 0)
            model_client.assert_not_called()
        out = buf.getvalue()
        self.assertIn("unknown", out)
        self.assertIn("website-main", out)
        self.assertIn("本报告由规则程序生成", out)
        self.assertIn("最近一次扫描成功", out)
        self.assertIn("推理已暂停", out)
        self.assertIn("推理已恢复", out)

    def test_trial_health_labels_status_sources_and_uses_its_own_config(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "trial home"
        home_args = ["--home", str(home)]
        resolved_home = home.resolve()
        command = f"xiaomao --home {quote(str(resolved_home))}"
        scan_job = subprocess.CompletedProcess([], 0, "state = running\n", "")
        daily_job = subprocess.CompletedProcess([], 0, "state = waiting\n", "")

        with (
            patch("xiaomao.schedule.print_job", return_value=scan_job),
            patch("xiaomao.schedule.print_daily_job", return_value=daily_job),
            patch("xiaomao.ollama_runtime.inspect_running", return_value={"reachable": False, "host": "isolated"}),
            patch("xiaomao.ollama_runtime.api_get", return_value=None),
        ):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([*home_args, "init"]), 0)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main([*home_args, "health"]), 0)
            empty = output.getvalue()

            cfg = website_fixture_config(home, init_repo(root / "repo"))
            cfg.projects[0].project_id = "tryout"
            save_config(cfg)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main([*home_args, "health"]), 0)
            registered = output.getvalue()

        with self.subTest("状态来源"):
            self.assertIn(f"当前数据目录：{resolved_home}\n最近一次扫描成功：尚无", empty)
            self.assertIn(
                "本机正式定时任务（按 macOS 任务名查询）\nLaunchAgent scan：rc=0\n  state = running", empty
            )
            self.assertIn("LaunchAgent daily：rc=0\n  state = waiting", empty)
            self.assertIn("Ollama 服务（按当前配置地址查询）\nOllama 可达：False host=isolated", empty)
        with self.subTest("空清单"):
            self.assertIn("当前配置没有可查询的已登记项目。", empty)
            self.assertNotIn("--project", empty)
            self.assertIn(f"暂停扫描：{command} pause scan", empty)
        with self.subTest("已登记项目"):
            self.assertIn(f"查看：{command} status --project=tryout", registered)
            self.assertIn(f"交接：{command} latest handoff --project=tryout", registered)

    def test_scan_preserves_notification_setting_saved_after_config_read(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = init_repo(root / "repo")
        home = root / "home"
        cfg = website_fixture_config(home, repo, extra_root=root)
        cfg.daily_notify = True
        save_config(cfg)
        home_args = ["--home", str(home)]

        def read_then_disable_notifications(scan_home: Path):
            scan_cfg = load_config(scan_home)
            self.assertTrue(scan_cfg.daily_notify)
            self.assertEqual(main([*home_args, "projects", "configure", "--notify", "off"]), 0)
            self.assertFalse(load_config(home).daily_notify)
            return scan_cfg

        with (
            redirect_stdout(io.StringIO()),
            patch("xiaomao.cli.load_config", side_effect=read_then_disable_notifications),
        ):
            self.assertEqual(main([*home_args, "scan"]), 0)

        self.assertFalse(load_config(home).daily_notify, "scan restored the old notification setting")
