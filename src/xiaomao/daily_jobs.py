"""Daily orchestration. Only collection holds the scan lock / write transaction."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaomao.daily import build_bundle, completed_date, render_bundle, report_window, window_key
from xiaomao.paths import ensure_layout, layout
from xiaomao.report_access import bind_report, read_bound_report, scope_set
from xiaomao.store import open_db, utc_now

from xiaomao.feature_daily import (PROMPT_VERSION, SYSTEM, model_packet, prepare_inference,
                                   inference_schema, expand_inference, validate_records)
MAX_CATCHUP = 7
# Longest observed full scan is ~3 minutes; the daily waits at most this long
# for the collection lock, then publishes from the latest stored collection.
LOCK_WAIT_S = 90
LOCK_BUSY_NOTE = "生成时另一次扫描仍在进行，本次使用最近一次采集结果"


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _scope_hash(cfg) -> str:
    return _hash(scope_set(cfg))


def _record_key(bundle) -> str:
    return bundle["window"]["key"] + ":" + _hash(bundle["scope"])


def _model_packet(bundle, project) -> dict:
    return model_packet(bundle, project)


def summarize_projects(cfg, bundle, client) -> dict:
    from xiaomao.ops import storage_over_budget
    notes = {}
    model = cfg.depth_candidates[0] if cfg.depth_candidates else cfg.lite_model
    for project in bundle["projects"]:
        if not project["changed"]:
            continue
        packet = _model_packet(bundle, project)
        request, bindings = prepare_inference(packet, max_chars=min(48000, cfg.context_length * 2))
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True)
        cache_key = _hash([PROMPT_VERSION, model, cfg.depth_candidates, bundle["scope"], packet])
        with open_db(layout(Path(cfg.home))["db"]) as conn:
            cached = conn.execute("SELECT note_json FROM daily_model_cache WHERE cache_key=?",
                                  (cache_key,)).fetchone()
        if cached:
            notes[project["repo_id"]] = json.loads(cached[0])
            continue
        error = None
        if client is None:
            error = "本地模型不可用或未启用"
        elif storage_over_budget(Path(cfg.home)):
            error = "达到存储预算，保留规则证据"
        elif not request["units"]:
            error = "没有可供模型解读的完整差异，保留全部原始依据"
        result = {}
        if error is None:
            try:
                started = time.monotonic()
                raw = client.generate_json(model=model, system=SYSTEM, user=encoded,
                                           schema=inference_schema(request), timeout=180)
                expanded = expand_inference(raw.get("json") or {}, bindings)
                result = validate_records(project, packet, expanded)
                initial_rejected = result["rejected"]
                if initial_rejected and result["accepted"] < 5:
                    from xiaomao.feature_daily import _checked_record
                    index = {u["unit_id"]: u for u in packet["units"]}
                    used, accepted_items = set(), []
                    for item in expanded["records"]:
                        try:
                            checked = _checked_record(item, index, used)
                        except (ValueError, TypeError, KeyError):
                            continue
                        accepted_items.append(item)
                        used.update(checked["unit_ids"])
                    repair = dict(request, units=[u for u in request["units"]
                        if bindings["units"][u["unit_id"]] not in used])
                    aliases = {u["unit_id"] for u in repair["units"]}
                    repair["quote_catalog"] = [q for q in request["quote_catalog"] if q["unit_id"] in aliases]
                    remaining_s = int(180 - (time.monotonic() - started))
                    if repair["units"] and remaining_s >= 15:
                        result["repair_attempted"] = True
                        repair_model = next((m for m in cfg.depth_candidates if m != model), model)
                        schema = inference_schema(repair)
                        schema["properties"]["records"]["maxItems"] = 5 - len(accepted_items)
                        try:
                            corrected = client.generate_json(model=repair_model,
                                system=SYSTEM + "\n这是唯一一次重写。先前有解释未通过校验。只解释剩余单元，写具体行为，避免泛化效果保证、排除方向颠倒、混合不同功能或编造引用。",
                                user=json.dumps(repair, ensure_ascii=False, sort_keys=True),
                                schema=schema, timeout=remaining_s)
                            more = expand_inference(corrected.get("json") or {}, bindings)
                            revised = validate_records(project, packet,
                                {"records": accepted_items + more["records"][:5 - len(accepted_items)]})
                            revised["repair_attempted"] = True
                            revised["repair_model"] = repair_model
                            result = revised
                        except Exception:
                            pass  # retain the first validated explanations and rule evidence
                result["initial_rejected"] = initial_rejected
                result.update(model=model, prompt_version=PROMPT_VERSION,
                              input_units=len(request["units"]),
                              omitted_input_units=len(packet["units"]) - len(request["units"]))
                if not result["accepted"]:
                    result["error"] = "输出未通过证据校验"
                elif result["rejected"] or result["uninterpreted_units"]:
                    result["error"] = "部分功能影响待确认，已保留可用解读"
            except Exception as exc:
                # Never persist raw model output or exception bodies.
                error = "输出未通过证据校验" if isinstance(exc, (ValueError, TypeError, AttributeError)) else "模型调用失败"
        if error:
            result = {"error": error}
        elif result.get("accepted"):
            with open_db(layout(Path(cfg.home))["db"]) as conn:
                conn.execute("INSERT OR REPLACE INTO daily_model_cache VALUES (?,?)",
                             (cache_key, json.dumps(result, ensure_ascii=False)))
        notes[project["repo_id"]] = result
    return notes


def due_dates(cfg, conn, now: datetime) -> list[str]:
    """Catch up chronologically, at most seven windows per invocation."""
    from xiaomao.inventory import effective_config, scope_key
    from xiaomao.scope import project_exclusion_reason
    effective = effective_config(cfg)
    keys = [scope_key(p) for p in effective.projects if not project_exclusion_reason(p)]
    starts = [r[0] for key in keys for r in conn.execute(
        "SELECT MIN(first_seen) FROM daily_trees WHERE scope_key=?", (key,)) if r[0]]
    if not starts:
        return [completed_date(cfg, now)]
    first_seen = datetime.fromisoformat(min(starts))
    # First baseline belongs to the next cutoff, including when taken at cutoff.
    first = Date.fromisoformat(completed_date(cfg, first_seen)) + timedelta(days=1)
    last = Date.fromisoformat(completed_date(cfg, now))
    completed = {r["date"]: r for r in conn.execute(
        "SELECT date, completed_at, CASE WHEN json_valid(bundle_json) "
        "THEN json_extract(bundle_json, '$.commit_links_through') END AS commit_links_through "
        "FROM daily_windows WHERE scope_hash=? AND date BETWEEN ? AND ?",
        (_scope_hash(cfg), first.isoformat(), last.isoformat()))}
    dates = []
    day = first
    while day <= last and len(dates) < MAX_CATCHUP:
        name = day.isoformat()
        previous = completed.get(name)
        if previous is None:
            dates.append(name)
        else:
            # Commits learned after a sleep can repair a previously published window.
            start, end = report_window(cfg, name)
            through = previous["commit_links_through"]
            if through is None:  # Reports saved before the collection position was recorded.
                column, boundary = "first_seen", previous["completed_at"]
            else:
                column, boundary = "rowid", through
            late = any(conn.execute(
                "SELECT 1 FROM daily_commit_links WHERE scope_key=? AND effective_at>=? "
                f"AND effective_at<? AND {column}>? LIMIT 1",
                (key, start.isoformat(), end.isoformat(), boundary)).fetchone()
                for key in keys)
            if late:
                dates.append(name)
        day += timedelta(days=1)
    return dates


def persist_window(conn, bundle) -> None:
    if bundle["preview"]:
        return
    conn.execute("INSERT OR REPLACE INTO daily_windows VALUES (?,?,?,?,?,?)", (
        _record_key(bundle), bundle["window"]["date"], _hash(bundle["scope"]),
        bundle["evidence_hash"], json.dumps(bundle, ensure_ascii=False), utc_now(),
    ))


def notification_text(bundle) -> tuple[str, str]:
    """Headline and body: the report's first line and the first next step."""
    from xiaomao.feature_render import plain_next_steps, plain_summary_line
    steps = plain_next_steps(bundle)
    body = f"明天先：{steps[0]}" if steps else "点开菜单查看晚报。"
    return plain_summary_line(bundle), body


def macos_notification(date: str, path: str, message: tuple[str, str] | None = None) -> bool:
    headline, body = message or (f"{date} 工作总结已生成", "可从菜单打开。")
    # Arguments are data, never interpolated AppleScript or shell.
    script = ('on run argv\n display notification (item 2 of argv) '
              'with title "小猫晚报" subtitle (item 1 of argv)\nend run')
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script, headline[:120], body[:200]],
            capture_output=True, timeout=15, check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def notify_once(conn, cfg, bundle, sender=macos_notification) -> None:
    if bundle["preview"] or not cfg.daily_notify:
        return
    # Claim before sending: a crash or OS refusal never produces duplicate alerts.
    key = bundle["window"]["key"]
    row = conn.execute("INSERT OR IGNORE INTO daily_notifications VALUES (?,?,?)",
                       (key, "attempted", utc_now()))
    conn.commit()
    if not row.rowcount:
        return
    from xiaomao.reports import daily_path
    try:
        ok = sender(bundle["window"]["date"], str(daily_path(cfg, bundle["window"]["date"])),
                    notification_text(bundle))
    except Exception:
        ok = False
    conn.execute("UPDATE daily_notifications SET state=? WHERE window_key=?",
                 ("sent" if ok else "failed", key))
    conn.commit()


def preserve_report(path: Path, text: str) -> None:
    """Keep previous bytes before any regeneration; history is never pruned."""
    if not path.exists():
        return
    from xiaomao.handoff_view import _read_file
    from xiaomao.menu_briefing import _atomic_write
    old = _read_file(path, path.parent, 2 * 1024 * 1024)
    if old == text.encode():
        return
    meta_path = path.with_suffix(".json")
    meta = _read_file(meta_path, path.parent, 128 * 1024) if meta_path.exists() else None
    signature = hashlib.sha256(old + (meta or b"")).hexdigest()
    archive = path.parent / "history" / path.stem
    if archive.resolve() != path.parent.resolve() / "history" / path.stem:
        raise ValueError("历史报告目录越出范围")
    archive.mkdir(parents=True, exist_ok=True)
    _atomic_write(archive / (signature + ".txt"), old.decode("utf-8"))
    if meta is not None:
        _atomic_write(archive / (signature + ".json"), meta.decode("utf-8"))


def run_daily(cfg, *, date=None, scheduled=False, with_model=False, now=None,
              client_factory=None, notifier=macos_notification,
              lock_wait_s=LOCK_WAIT_S) -> list[Path]:
    from xiaomao.collect import scan_authorized
    from xiaomao.delivery_state import annotate_bundle
    from xiaomao.inventory import effective_config
    from xiaomao.lock import ScanLock
    from xiaomao.reports import daily_path
    from xiaomao.store import infer_paused
    fixed_now = now
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(cfg.timezone)).date().isoformat()
    paths = ensure_layout(Path(cfg.home))
    written = []
    with ScanLock(Path(cfg.home) / "daily.lock"):
        rebuild_today = False
        with open_db(paths["db"]) as conn:
            dates = due_dates(cfg, conn, now) if scheduled and not date else [date or today]
            # Manual generation can finish today's report without claiming its notification.
            if (scheduled and not date and cfg.daily_notify
                    and today == completed_date(cfg, now) and today not in dates):
                key = window_key(cfg, today)
                saved = conn.execute(
                    "SELECT bundle_json FROM daily_windows WHERE window_key=? AND json_valid(bundle_json) "
                    "AND NOT EXISTS (SELECT 1 FROM daily_notifications WHERE window_key=?)",
                    (f"{key}:{_scope_hash(cfg)}", key),
                ).fetchone()
                if saved is not None:
                    bundle = json.loads(saved["bundle_json"])
                    try:
                        read_bound_report(daily_path(cfg, today), Path(cfg.home), cfg, "daily",
                                          daily_bundle=bundle)
                    except (OSError, ValueError):
                        rebuild_today = True
                    else:
                        notify_once(conn, cfg, bundle, notifier)
        if not dates and not rebuild_today:
            return []
        effective = effective_config(cfg)
        try:
            with ScanLock(paths["lock"], retries=lock_wait_s, retry_s=1), open_db(paths["db"]) as conn:
                scan_authorized(conn, effective)  # final collection; contains no model calls
        except RuntimeError as exc:
            if "another xiaomao scan holds" not in str(exc):
                raise
            # Bounded wait: publish from the latest stored collection instead
            # of failing; late commits later repair the window (due_dates).
            # Surfaced as a collection gap: coverage becomes partial.
            effective._inventory_errors = [*getattr(effective, "_inventory_errors", []), LOCK_BUSY_NOTE]
        collected_at = fixed_now or datetime.now(timezone.utc)
        with open_db(paths["db"]) as conn:
            # Read the append-only commit links and the bundles from one SQLite snapshot.
            # A later change to the wording must keep this collection position.
            conn.execute("BEGIN")
            commit_links_through = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM daily_commit_links").fetchone()[0]
            if scheduled and not date:
                dates = due_dates(effective, conn, now)
                if rebuild_today and today not in dates:
                    dates.append(today)
            bundles = [build_bundle(effective, conn, date=d, now=collected_at) for d in dates]
            saved_windows = {}
            for bundle in bundles:
                if bundle["preview"]:
                    continue
                key = _record_key(bundle)
                row = conn.execute("SELECT bundle_json FROM daily_windows WHERE window_key=? "
                                   "AND json_valid(bundle_json)", (key,)).fetchone()
                if row:
                    saved = json.loads(row["bundle_json"])
                    if isinstance(saved, dict):
                        saved_windows[key] = saved
            paused = infer_paused(conn)
        # Read-only Git ref queries, outside any database transaction.
        for bundle in bundles:
            bundle["commit_links_through"] = commit_links_through
            checked_at = (fixed_now or datetime.now(timezone.utc)).isoformat()
            annotate_bundle(bundle, saved=saved_windows.get(_record_key(bundle)), checked_at=checked_at)
        # Pass 1: the rule version is published and notified before any model
        # work, so a slow or missing model never delays the evening report.
        wants_model = (scheduled or with_model) and not paused
        for bundle in bundles:
            rule_notes = ({p["repo_id"]: {"error": "推理已暂停"} for p in bundle["projects"] if p["changed"]}
                          if paused else {})
            written.append(publish(cfg, bundle, rule_notes))
            if scheduled:
                with open_db(paths["db"]) as conn:
                    notify_once(conn, cfg, bundle, notifier)
        # Pass 2: model interpretation, outside SQLite and the collection lock.
        # The same report is updated in place; no second notification.
        client = None
        if wants_model and any(p["changed"] for b in bundles for p in b["projects"]):
            if client_factory is None:
                from xiaomao.cli import _briefing_client
                client_factory = _briefing_client
            client = client_factory(cfg)
        if wants_model:
            for bundle in bundles:
                notes = summarize_projects(cfg, bundle, client)
                if notes:
                    publish(cfg, bundle, notes,
                            supplemented=any(n.get("accepted") for n in notes.values()))
    return written


def publish(cfg, bundle, notes, *, supplemented=False) -> Path:
    """Write the plain report, evidence and menu for one window and persist it."""
    from xiaomao.config import load_config
    from xiaomao.feature_daily import feature_records
    from xiaomao.feature_render import render_plain_summary, write_details
    from xiaomao.menu_briefing import _atomic_write, write_daily_briefing
    from xiaomao.reports import daily_path
    # A concurrent settings edit invalidates the pending publication.
    if scope_set(load_config(Path(cfg.home))) != bundle["scope"]:
        raise RuntimeError("观察范围已改变，请重新生成日报")
    bundle["functional_records"] = {p["repo_id"]: feature_records(p, notes.get(p["repo_id"]))
                                    for p in bundle["projects"]}
    bundle["interpretation_hash"] = _hash(bundle["functional_records"])
    dest = daily_path(cfg, bundle["window"]["date"])
    if dest.parent.resolve() != Path(cfg.home).resolve() / "reports" / "daily":
        raise ValueError("日报目录越出数据 home")
    text = render_plain_summary(bundle, notes, supplemented=supplemented)
    write_details(cfg, bundle, notes)
    preserve_report(dest, text)
    _atomic_write(dest, text)
    bind_report(dest, text, cfg, "daily", daily_bundle=bundle)
    write_daily_briefing(cfg, bundle, notes)
    with open_db(layout(Path(cfg.home))["db"]) as conn:
        persist_window(conn, bundle)
    return dest
