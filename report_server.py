import json
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.prompts import base
from pydantic import Field

mcp = FastMCP("TeamReportMCP", log_level="ERROR")

DATA_FILE = Path(__file__).parent / "reports.json"
STATUSES = ["pending", "in_progress", "review", "done"]


# ---------- storage ----------

def _sample_data() -> list[dict]:
    """Sample reports for the last 3 days, so there is always data around 'today'."""
    d0 = date.today()
    d1, d2 = d0 - timedelta(days=1), d0 - timedelta(days=2)
    rows = [
        # (day, member, task, description, status, percent)
        (d2, "Rahim", "Login API", "JWT login endpoint", "in_progress", 50),
        (d1, "Karim", "Dashboard UI", "Charts connected to API", "review", 90),
        (d0, "Nadia", "Release notes", "Notes for v1.4", "done", 100),
    ]
    return [
        {
            "id": i + 1,
            "date": day.isoformat(),
            "member": member,
            "task_name": task,
            "description": desc,
            "status": status,
            "percent": pct,
        }
        for i, (day, member, task, desc, status, pct) in enumerate(rows)
    ]


def _load() -> list[dict]:
    if not DATA_FILE.exists():
        _save(_sample_data())
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def _save(reports: list[dict]) -> None:
    DATA_FILE.write_text(json.dumps(reports, indent=2), encoding="utf-8")


def _parse_date(value: Optional[str], name: str) -> Optional[str]:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{name} must be a date like 2026-12-18, got '{value}'")


def _filter(
    reports: list[dict],
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    member: Optional[str] = None,
    status: Optional[str] = None,
) -> list[dict]:
    out = []
    for r in reports:
        if date_from and r["date"] < date_from:
            continue
        if date_to and r["date"] > date_to:
            continue
        if member and r["member"].lower() != member.lower():
            continue
        if status and r["status"] != status:
            continue
        out.append(r)
    return out


def _latest_per_task(reports: list[dict]) -> list[dict]:
    """A task is reported every day; keep only its latest entry (per member + task)."""
    latest: dict[tuple, dict] = {}
    for r in sorted(reports, key=lambda r: (r["date"], r["id"])):
        latest[(r["member"].lower(), r["task_name"].lower())] = r
    return list(latest.values())


# ---------- tools ----------

@mcp.tool(
    name="submit_report",
    description=(
        "Submit one task entry for a team member's end-of-day report. "
        "Call once per task. Status 'done' always means 100 percent."
    ),
)
def submit_report(
    member: str = Field(description="Name of the team member"),
    task_name: str = Field(description="Short task name, e.g. 'Login API'"),
    description: str = Field(description="Very short description of the work done"),
    status: str = Field(description="One of: pending, in_progress, review, done"),
    percent: int = Field(description="Completion percent, 0 to 100"),
    report_date: Optional[str] = Field(
        default=None, description="Date as YYYY-MM-DD. Defaults to today"
    ),
):
    member, task_name = member.strip(), task_name.strip()
    if not member or not task_name:
        raise ValueError("member and task_name cannot be empty")
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got '{status}'")
    if not 0 <= percent <= 100:
        raise ValueError(f"percent must be between 0 and 100, got {percent}")
    if status == "done":
        percent = 100

    reports = _load()
    entry = {
        "id": max((r["id"] for r in reports), default=0) + 1,
        "date": _parse_date(report_date, "report_date") or date.today().isoformat(),
        "member": member,
        "task_name": task_name,
        "description": description.strip(),
        "status": status,
        "percent": percent,
    }
    reports.append(entry)
    _save(reports)
    return entry


@mcp.tool(
    name="list_reports",
    description=(
        "List report entries. All filters are optional: date range, member, status. "
        "Set latest_only=true to see only the latest entry of each task."
    ),
)
def list_reports(
    date_from: Optional[str] = Field(default=None, description="Start date YYYY-MM-DD (inclusive)"),
    date_to: Optional[str] = Field(default=None, description="End date YYYY-MM-DD (inclusive)"),
    member: Optional[str] = Field(default=None, description="Team member name"),
    status: Optional[str] = Field(default=None, description="pending, in_progress, review or done"),
    latest_only: bool = Field(default=False, description="Only the latest entry per task"),
) -> list[dict]:
    if status and status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got '{status}'")
    rows = _filter(
        _load(),
        _parse_date(date_from, "date_from"),
        _parse_date(date_to, "date_to"),
        member,
    )
    if latest_only:
        rows = _latest_per_task(rows)
    if status:
        rows = [r for r in rows if r["status"] == status]
    return rows


@mcp.tool(
    name="status_counts",
    description=(
        "Count tasks by status (pending, in_progress, review, done) for a date range, "
        "using each task's latest entry. Also gives counts per member and average percent. "
        "With no dates it uses today."
    ),
)
def status_counts(
    date_from: Optional[str] = Field(default=None, description="Start date YYYY-MM-DD. Defaults to today"),
    date_to: Optional[str] = Field(default=None, description="End date YYYY-MM-DD. Defaults to date_from"),
) -> dict:
    start = _parse_date(date_from, "date_from") or date.today().isoformat()
    end = _parse_date(date_to, "date_to") or start
    tasks = _latest_per_task(_filter(_load(), start, end))

    totals = {s: 0 for s in STATUSES}
    by_member: dict[str, dict] = {}
    for t in tasks:
        totals[t["status"]] += 1
        m = by_member.setdefault(t["member"], {s: 0 for s in STATUSES})
        m[t["status"]] += 1

    avg = round(sum(t["percent"] for t in tasks) / len(tasks), 1) if tasks else 0
    return {
        "date_from": start,
        "date_to": end,
        "total_tasks": len(tasks),
        "by_status": totals,
        "by_member": by_member,
        "average_percent": avg,
    }


# ---------- resources ----------

@mcp.resource("reports://today", mime_type="application/json")
def today_reports() -> list[dict]:
    return _filter(_load(), date_from=date.today().isoformat(), date_to=date.today().isoformat())


@mcp.resource("reports://member/{name}", mime_type="application/json")
def member_reports(name: str) -> list[dict]:
    rows = _filter(_load(), member=name)
    if not rows:
        raise ValueError(f"No reports found for member '{name}'")
    return rows


# ---------- prompts ----------

@mcp.prompt(
    name="daily_summary",
    description="Summary of the team's day for the lead.",
)
def daily_summary(
    report_date: str = Field(default="", description="Date YYYY-MM-DD, empty for today"),
) -> list[base.Message]:
    day = _parse_date(report_date, "report_date") or date.today().isoformat()
    prompt = f"""
    You are helping a team lead review the team's end-of-day reports for {day}.

    Use the 'status_counts' tool (date_from={day}) and the 'list_reports' tool (date_from={day}, date_to={day})
    to get the data. Then write a short Markdown summary:

    1. One line with the counts: done / review / in progress / pending, and the average percent.
    2. Per team member: what they finished, what is in progress (with percent), what is pending.
    3. "Needs attention": tasks with no progress compared to an earlier report, tasks stuck in review,
       or pending tasks. Check earlier days with 'list_reports' if needed.

    Keep it short and factual. Don't explain your steps.
    """
    return [base.UserMessage(prompt)]


@mcp.prompt(
    name="progress_report",
    description="Progress report over the last N days, for a manager.",
)
def progress_report(
    days: str = Field(default="7", description="How many days back to cover, e.g. 7"),
) -> list[base.Message]:
    try:
        n = max(1, int(days or 7))
    except ValueError:
        raise ValueError(f"days must be a number, got '{days}'")
    end = date.today()
    start = end - timedelta(days=n - 1)
    prompt = f"""
    Write a progress report for a manager covering {start.isoformat()} to {end.isoformat()}.

    Use 'status_counts' (date_from={start.isoformat()}, date_to={end.isoformat()}) for the totals and
    'list_reports' for the same range to see how each task moved over the days.

    Format it in Markdown:
    - Overview: total tasks, counts per status, average percent complete.
    - Completed: tasks finished in this period, and who did them.
    - In progress: each task with its percent, and how much it moved in the period.
    - Risks: tasks whose percent did not change across days, tasks long in review, pending tasks.
    - Per member: one line each.

    Keep it short. Don't explain your steps.
    """
    return [base.UserMessage(prompt)]


if __name__ == "__main__":
    mcp.run(transport="stdio")
