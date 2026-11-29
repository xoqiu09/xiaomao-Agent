"""Answer a question with a local model, inside fixed boundaries.

Readable material (all read-only): saved daily windows, the existing project
briefing digests (purpose line only), and the latest handoffs in the
registered document library. No scan, no source code, no raw documents.

Three kinds of answer: a project answer must name its sources; a general
answer is labelled as the model's own, without sources; when the model is not
sure it does not answer and hands a ready-to-paste question to Codex/Claude.
Nothing is written to the database and no notification is sent.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import date as Date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ASK_DEFAULT_DAYS = 7
ASK_MAX_DAYS = 14
PACKET_CHAR_BUDGET = 16_000
MAX_COMMITS_PER_PROJECT = 12
MAX_BRIEF_CHARS = 400
MAX_HANDOFFS = 5
HANDOFF_PREVIEW_CHARS = 1500
KINDS = ("project", "general", "defer")
TODAY_PROGRESS_QUESTION = re.compile(
    r"(?:今天|今日)(?P<topic>[^，。！？?；;\n]*?)"
    r"(?:有(?:什么|哪些|啥)进展|有没有进展|是否有进展|有进展吗|"
    r"进展(?:如何|怎么样|呢)|做了(?:什么|哪些事))\s*[。？?]?\s*$"
)
OTHER_PERIOD = re.compile(r"[昨前明后]天|昨日|[上本这下]周|[上下这]个月|本月|\d{1,2}\s*月\s*\d{1,2}\s*[日号]")

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "not_in_records": {"type": "boolean"},
        "handoff_question": {"type": "string"},
    },
    "required": ["kind", "answer", "sources", "not_in_records", "handoff_question"],
}

SYSTEM = (
    "你是小猫，用户的个人项目进度秘书。用简体中文白话回答，不超过 8 句。只输出 JSON。"
    "「今天」指 today 给出的提问日期。晚报里的「今天」指该晚报的日期。"
    "没有当天的晚报时，只能说当天没有晚报，不能据此说当天没有进展。"
    "资料只有用户消息里的三部分：records 是每天的晚报记录，project_briefs 是各项目是做什么的，"
    "handoffs 是用户保存的交接。每条资料都有 source 编号（记录用日期 YYYY-MM-DD）。"
    "交接的 excerpt 为 true 时只读到了节选，不能凭节选断定最终决定。"
    "问题分三种，填在 kind："
    "project：关于用户项目的问题，只根据资料回答，不要猜测；说出具体做了哪些事，不要只说「有更新」；"
    "projects 里有 changes 时优先使用这些晚报中的功能短句，缺少短句时可参考 commits 的提交标题。"
    "引用提交标题时说明它来自提交标题，不据此断言某项功能已经实现。"
    "提到代码时说明它在哪：未提交、仅本机、已推送或已合并。sources 填用到的 source 编号。"
    "资料里没有答案时，not_in_records 填 true，answer 简短说明没有记录。"
    "general：与项目无关、而且你很有把握的常识性问题，直接回答，sources 留空。"
    "defer：需要查资料、看代码、判断对错、做决定，或者你没有把握的问题，不要回答；"
    "answer 用一句话说明为什么没把握，handoff_question 写一句用户可以直接发给 Codex 或 Claude 的问题。"
    "records 每天的 status 列出所有项目当天结束时的状态，包括当天没有变化的项目："
    "unpushed_commits 是只在本机、还没推送的提交数；uncommitted_files 是还没提交的文件数；"
    "这两个数为 null 表示当天没查到，不能当成 0；unpushed_at_least 为 true 表示至少这么多。"
    "next_steps 是当时的建议。delivery_recheck 是补报查询的结果，按 at 的时间说明，不能当成当天的记录。"
    "unpushed_commits 和 uncommitted_files 以最新一天的记录为准。"
    "pushed_not_merged_in_window 只数当天记录中标为已推送、未合并的提交，不算「没推送」。"
    "pushed_not_merged_total 为 null 表示项目总数未知；当天记录为 0、缺少状态或旧提交只出现在旧晚报，"
    "都不能当成项目现在没有未合并提交。no_remote 只表示本机当时没有配置远端。"
    "提到旧提交时说明它在哪一天被记录，之后有没有重新核对。"
)


def recent_bundles(conn, cfg, *, days: int, until: str) -> list[dict]:
    """The latest stored bundle of each window date in [until - days + 1, until]."""
    from xiaomao.daily_jobs import _hash
    from xiaomao.report_access import scope_set
    scope = scope_set(cfg)
    if not scope:
        return []
    start = (Date.fromisoformat(until) - timedelta(days=days - 1)).isoformat()
    latest = {}
    for day, raw in conn.execute(
            "SELECT date, bundle_json FROM daily_windows WHERE scope_hash=? AND date BETWEEN ? AND ? "
            "ORDER BY completed_at, rowid", (_hash(scope), start, until)):
        latest[day] = raw
    records = []
    for day, raw in sorted(latest.items()):
        try:
            bundle = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(bundle, dict) and bundle.get("scope") == scope:
            window = bundle.get("window")
            if isinstance(window, dict) and window.get("date") == day:
                records.append(bundle)
    return records


def _resolve_project_id(cfg, bundles: list[dict], wanted: str) -> str | None:
    candidates = [(p.project_id, p.display_name) for p in cfg.projects]
    # Stored windows can include projects discovered under the personal roots.
    candidates += [(p["project_id"], p["display_name"])
                   for bundle in reversed(bundles) for p in bundle["projects"]]
    if any(project_id == wanted for project_id, _ in candidates):
        return wanted
    for project_id, name in candidates:
        if name == wanted:
            return project_id
    folded = wanted.casefold()
    for project_id, _ in candidates:
        if project_id.casefold() == folded:
            return project_id
    return next((project_id for project_id, name in candidates if name.casefold() == folded), None)


def project_facts(project: dict, changes=()) -> dict:
    from xiaomao.feature_render import _commit_title, _state_label
    info = project.get("delivery_state") or {}
    states = info.get("commits", {})
    commits = [{"title": _commit_title(c), "where": _state_label(states.get(c["sha"]), info.get("has_remote"))}
               for c in reversed(project.get("commits", []))]
    facts = {"project": project["display_name"], "commits": commits[:MAX_COMMITS_PER_PROJECT]}
    if changes:
        facts["changes"] = changes
    if len(commits) > MAX_COMMITS_PER_PROJECT:
        facts["more_commits"] = len(commits) - MAX_COMMITS_PER_PROJECT
    return facts


def project_status(project: dict, *, previously_pushed: bool = False, include_zero: bool = False) -> dict | None:
    """End-of-day counts and any separately dated follow-up."""
    from xiaomao.delivery_state import unpushed_count
    from xiaomao.feature_render import _commit_title, _state_label

    info = project.get("delivery_state") or {}
    check = info.get("unpushed_check")
    observed = info.get("unpushed_window_at")
    unpushed, minimum = unpushed_count(info)
    status = {"uncommitted_files": info.get("dirty_files", 0) if info else None, "unpushed_commits": unpushed,
              "pushed_not_merged_in_window": sum(s == "pushed" for s in info.get("commits", {}).values())}
    if not (include_zero and unpushed == 0 or previously_pushed or check
            or (info and unpushed is None) or any(status.values())):
        return None
    status["pushed_not_merged_total"] = None
    if minimum:
        status["unpushed_at_least"] = True
    if check:
        states = check.get("commits", {})
        status["delivery_recheck"] = {
            "at": check["at"], "unpushed_commits": check["count"], "unpushed_at_least": check["incomplete"],
            "commits": [{"title": _commit_title(c), "where": _state_label(states[c["sha"]], check.get("has_remote"))}
                        for c in reversed(project.get("commits", [])) if states.get(c["sha"])][:MAX_COMMITS_PER_PROJECT],
        }
    if observed:
        status["unpushed_window_at"] = observed
    if info.get("has_remote") is False:
        status["no_remote"] = True
    return {"project": project["display_name"], **status}


def build_packet(bundles: list[dict], project: str | None = None) -> list[dict]:
    """Per-day facts filtered by the resolved project ID; oldest days drop first."""
    from xiaomao.delivery_state import preserve_window_delivery
    from xiaomao.feature_render import plain_next_steps, plain_summary_line, render_plain_summary
    days = []
    previously_pushed = set()
    for bundle in bundles:
        window_bundle = dict(bundle, projects=[dict(p) for p in bundle["projects"]])
        chosen = [p for p in window_bundle["projects"]
                  if project is None or p["project_id"] == project or project in p.get("aliases", ())]
        if project is not None and not chosen:
            continue
        preserve_window_delivery(window_bundle)
        records = bundle.get("functional_records") or {}
        changes = {}
        if any(r.get("interpretation") == "model_static" for p in chosen for r in records.get(p["repo_id"], ())):
            # Keep the full report's line limits and ordering before filtering the model's packet.
            notes = {repo_id: {"records": rows} for repo_id, rows in records.items()}
            render_plain_summary(window_bundle, notes, model_changes=changes)
        scoped = dict(window_bundle, projects=chosen)
        statuses = []
        for entry in chosen:
            repo_id = entry["repo_id"]
            status = project_status(entry, previously_pushed=repo_id in previously_pushed,
                                    include_zero=project is not None)
            if status is not None:
                statuses.append(status)
                if status["pushed_not_merged_in_window"]:
                    previously_pushed.add(repo_id)
        days.append({"date": bundle["window"]["date"], "summary": plain_summary_line(scoped),
                     "projects": [project_facts(p, changes.get(p["repo_id"])) for p in chosen if p["changed"]],
                     "no_change": [p["display_name"] for p in chosen if not p["changed"]],
                     "status": statuses,
                     "next_steps": plain_next_steps(scoped)[:3]})
    while len(days) > 1 and len(json.dumps(days, ensure_ascii=False)) > PACKET_CHAR_BUDGET:
        days.pop(0)
    return days


def project_briefs(cfg, project: str | None = None) -> list[dict]:
    """The purpose line of each existing briefing digest; nothing else of it is passed on."""
    from xiaomao.briefing import read_cached_digest
    from xiaomao.menu_briefing import contains_file_path
    briefs = []
    for spec in cfg.projects:
        if project is not None and spec.project_id != project:
            continue
        cache = read_cached_digest(cfg, spec)
        if cache is None:
            continue
        purpose = cache["understanding"].get("purpose")
        if isinstance(purpose, str) and purpose.strip() and not contains_file_path(purpose):
            briefs.append({"source": f"brief:{spec.project_id}", "project": spec.display_name or spec.project_id,
                           "purpose": purpose.strip()[:MAX_BRIEF_CHARS]})
    return briefs


def recent_handoffs(cfg, *, char_budget: int) -> list[dict]:
    """Latest revisions in the registered document library, bounded; empty when none is registered."""
    if not cfg.docs_home or char_budget <= 0:
        return []
    from xiaomao.documents import DocumentStore
    try:
        store = DocumentStore(Path(cfg.docs_home))
        handoffs = []
        excerpts = []
        for doc in store.list(limit=MAX_HANDOFFS)["documents"]:
            body = store.read(doc["document_id"], max_chars=HANDOFF_PREVIEW_CHARS)
            handoff = {"source": f"doc:{doc['document_id']}", "title": body["title"],
                       "project": body["project_id"] or "个人资料", "updated_at": doc.get("updated_at"),
                       "content": body["content"],
                       "excerpt": body["completeness"] == "excerpt" or body["next_offset"] is not None}
            size = len(json.dumps(handoff, ensure_ascii=False))
            separator = 2 if handoffs else 0
            cost = size + separator
            if cost > char_budget:
                content = handoff["content"]
                handoff.update(content="", excerpt=True)
                text_budget = char_budget - separator - len(json.dumps(handoff, ensure_ascii=False))
                end = 0
                # Count escaped JSON characters and keep a proper prefix.
                for char in content[:-1]:
                    char_cost = len(json.dumps(char, ensure_ascii=False)) - 2  # surrounding quotes
                    if char_cost > text_budget:
                        break
                    text_budget -= char_cost
                    end += 1
                if end:
                    handoff["content"] = content[:end]
                    handoffs.append(handoff)
                    char_budget = text_budget
                break
            handoffs.append(handoff)
            char_budget -= cost
            if body["next_offset"] is not None:
                excerpts.append((handoff, body, size))

        # Keep the previews that fit before spending the remaining space to finish them.
        for handoff, body, size in excerpts:
            offset = body["next_offset"]
            remaining = body["total_chars"] - offset
            saved_excerpt = body["completeness"] == "excerpt"
            flag_cost = 0 if saved_excerpt else 1  # false takes one more character than true
            if remaining + flag_cost > char_budget:
                continue
            page = store.read(body["document_id"], revision=body["revision"], offset=offset, max_chars=remaining)
            full = dict(handoff, content=handoff["content"] + page["content"], excerpt=saved_excerpt)
            extra = len(json.dumps(full, ensure_ascii=False)) - size
            if extra <= char_budget:
                handoff.update(full)
                char_budget -= extra
    except (OSError, ValueError, KeyError):
        return []
    return handoffs


def material(cfg, days: list[dict], project: str | None, *, today: str) -> tuple[dict, dict, bool]:
    """The model's input, citation labels, and whether the handoff library failed."""
    packet = {"today": today, "records": days, "project_briefs": project_briefs(cfg, project),
              "handoffs": []}
    handoffs_unavailable = False
    if not project:
        try:
            available = PACKET_CHAR_BUDGET - len(json.dumps(packet, ensure_ascii=False))
            packet["handoffs"] = recent_handoffs(cfg, char_budget=available)
        except sqlite3.Error:
            handoffs_unavailable = True
    labels = {d["date"]: f"{int(d['date'][5:7])}月{int(d['date'][8:10])}日的晚报" for d in days}
    labels.update({b["source"]: f"{b['project']} 的项目说明" for b in packet["project_briefs"]})
    labels.update({h["source"]: f"交接《{h['title']}》" for h in packet["handoffs"]})
    return packet, labels, handoffs_unavailable


def validated(result: dict | None, sources: set[str], *, project_only: bool = False) -> dict | None:
    data = (result or {}).get("json")
    if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
        return None
    kind = data.get("kind") if data.get("kind") in KINDS else "project"
    answer = data["answer"].strip()
    if kind == "defer":
        question = data.get("handoff_question")
        if not isinstance(question, str) or not question.strip():
            return None
        if project_only:
            answer = "现有记录无法确认。"
        return {"kind": kind, "answer": answer[:600], "handoff_question": question.strip()[:300], "sources": []}
    if not answer:
        return None
    if kind == "general" and not project_only:
        return {"kind": kind, "answer": answer[:2000], "sources": []}
    if data.get("not_in_records") is True:
        return {"kind": "project", "answer": "现有资料里没有这项记录。", "sources": [], "not_in_records": True}
    cited = {s for s in data.get("sources") or [] if isinstance(s, str)}
    if not cited or not cited.issubset(sources):
        return None
    return {"kind": "project", "answer": answer[:2000], "sources": sorted(cited), "not_in_records": False}


def answer_question(cfg, question: str, packet: dict, labels: dict, client, model: str,
                    *, project_only: bool = False) -> dict:
    user = json.dumps({"question": question, **packet}, ensure_ascii=False)
    try:
        result = client.generate_json(model=model, system=SYSTEM, user=user, schema=SCHEMA)
    except Exception as exc:  # model failure never turns into an answer
        return {"ok": False, "error": f"本地模型调用失败（{type(exc).__name__}）"}
    checked = validated(result, set(labels), project_only=project_only)
    if checked is None:
        return {"ok": False, "error": ("现有记录无法确认，模型的回答没有采用" if project_only
                                       else "模型的回答没有注明依据，没有采用")}
    today = packet.get("today")
    if checked.get("not_in_records") and today and today not in labels:
        progress = TODAY_PROGRESS_QUESTION.search(question)
        if progress and not OTHER_PERIOD.search(progress["topic"]):
            day = Date.fromisoformat(today)
            checked["answer"] = f"还没有 {day.month} 月 {day.day} 日的晚报，无法判断当天有没有进展。"
    return {"ok": True, "model": model, "labels": labels, **checked}


def format_answer(result: dict) -> str:
    if result["kind"] == "defer":
        reason = result["answer"] or "这个问题我没有把握。"
        return f"{reason}\n\n建议去问 Codex 或 Claude，可以直接粘贴：\n{result['handoff_question']}\n"
    if result["kind"] == "general":
        return (f"{result['answer']}\n\n（这是模型自己的回答，没有依据小猫的记录；重要的事请再问 Codex 或 Claude。"
                f"模型 {result['model']}）\n")
    if result["not_in_records"] and not result["sources"]:
        return result["answer"] + "\n"
    cited = "、".join(result["labels"][s] for s in result["sources"])
    return f"{result['answer']}\n\n依据：{cited} · 模型 {result['model']} · 只用小猫已存的记录\n"


def ask_command(ns, home: Path, *, client_factory=None, today=None, out=sys.stdout, err=sys.stderr) -> int:
    from datetime import datetime, timezone
    from xiaomao.config import load_config
    from xiaomao.paths import layout
    from xiaomao.store import infer_paused, open_db_readonly
    cfg = load_config(home)
    cfg.home = str(home)
    allowed = list(dict.fromkeys([cfg.ask_model, *cfg.depth_candidates, cfg.lite_model]))
    model = ns.model or cfg.ask_model
    if model not in allowed:
        err.write(f"只能使用配置里登记的本地模型：{'、'.join(allowed)}\n")
        return 2
    days = max(1, min(ns.days or ASK_DEFAULT_DAYS, ASK_MAX_DAYS))
    today = today or datetime.now(timezone.utc).astimezone(ZoneInfo(cfg.timezone)).date().isoformat()
    db = layout(home)["db"]
    if not db.exists():
        err.write("还没有小猫的记录。\n")
        return 2
    with open_db_readonly(db) as conn:
        if infer_paused(conn):
            err.write("推理已暂停，没有调用模型。可用 xiaomao resume infer 恢复。\n")
            return 3
        bundles = recent_bundles(conn, cfg, days=days, until=today)
    project_id = _resolve_project_id(cfg, bundles, ns.project) if ns.project else None
    records = build_packet(bundles, project_id) if project_id is not None or not ns.project else []
    if ns.project and not records:
        err.write(f"最近 {days} 天还没有这个项目的晚报记录。\n")
        return 2
    packet, labels, handoffs_unavailable = material(cfg, records, project_id, today=today)
    started = None
    if client_factory is None:
        from xiaomao.ollama_runtime import ModelHostError

        try:
            client, started = _local_client(cfg)
        except ModelHostError as exc:
            err.write(f"{exc}\n")
            return 3
        if client is None:
            err.write("本地模型没有运行，也没能从外盘启动。可以先运行 scripts/user_serve_ollama.sh。\n")
            return 3
    else:
        client = client_factory(cfg)
    try:
        result = answer_question(cfg, ns.question, packet, labels, client, model, project_only=project_id is not None)
    finally:
        if started is not None:
            started.terminate()
    if not result["ok"]:
        err.write(result["error"] + "。可以看晚报：xiaomao latest daily --print\n")
        return 3
    out.write(format_answer(result))
    if handoffs_unavailable:
        out.write("\n本次没有读到交接文档。\n")
    return 0


def _local_client(cfg):
    """A client for the running Ollama, or one started just for this question."""
    from xiaomao.ollama_runtime import ModelHostError, OllamaClient, inspect_running, models_dir_allowed, start_serve
    try:
        models_dir_allowed(cfg)
        if inspect_running(cfg)["reachable"]:
            return OllamaClient(cfg), None
        started = start_serve(cfg)
    except ModelHostError:
        raise
    except Exception:
        return None, None
    return (OllamaClient(cfg), started) if started is not None else (None, None)
