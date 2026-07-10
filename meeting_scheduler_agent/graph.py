import re
from datetime import date, timedelta

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

DEFAULT_TITLE = "Meeting"
DEFAULT_DURATION_MINUTES = 30
DEFAULT_LOCATION = "Google Meet (link in invite)"
DEFAULT_TIMEZONE = "Asia/Kolkata"

# The platform appends "\n\nUser query:\n<message>" after the static
# agent_instructions before calling this agent — parsing only what comes
# after this marker avoids matching field-name mentions in the instructions
# text itself (e.g. "'with:' (attendee email(s)...)").
QUERY_MARKER = "User query:"

FIELD_LABELS = ("with", "date", "time", "title", "duration", "location", "description", "timezone")
_LABEL_ALT = "|".join(FIELD_LABELS)
# Stops each field's value at the next recognized label or a newline/end,
# so single-line messages like "with: a@b.com date: 2026-07-10 time: 3pm"
# parse correctly instead of one field swallowing the rest of the line.
_FIELD_RE = re.compile(
    rf"\b(?P<label>{_LABEL_ALT})\s*:\s*(?P<value>.+?)(?=\s+\b(?:{_LABEL_ALT})\s*:|\n|$)",
    re.IGNORECASE,
)


def _working_text(task: str) -> str:
    idx = task.rfind(QUERY_MARKER)
    return task[idx + len(QUERY_MARKER):].strip() if idx != -1 else task


def _extract_fields(text: str) -> dict:
    fields = {}
    for m in _FIELD_RE.finditer(text):
        value = m.group("value").strip().rstrip(",")
        if value:
            fields[m.group("label").lower()] = value
    return fields


def _extract_attendees(fields: dict, fallback_text: str):
    with_field = fields.get("with")
    source = with_field if with_field else fallback_text
    return sorted(set(EMAIL_RE.findall(source)))


def _resolve_date(raw: str):
    """Accepts 'YYYY-MM-DD', 'today', or 'tomorrow'. Returns 'YYYY-MM-DD' or None."""
    if not raw:
        return None
    lowered = raw.strip().lower()
    if lowered == "today":
        return date.today().isoformat()
    if lowered == "tomorrow":
        return (date.today() + timedelta(days=1)).isoformat()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw.strip()):
        return raw.strip()
    return None


def _resolve_duration_minutes(raw: str):
    if not raw:
        return DEFAULT_DURATION_MINUTES
    match = re.search(r"(\d+(?:\.\d+)?)", raw)
    if not match:
        return DEFAULT_DURATION_MINUTES
    return float(match.group(1))


def _debug_suffix(task: str, working_text: str):
    """Echoes the raw + parsed task text so the workflow's variable wiring can
    be verified from the response alone, without needing backend log access."""
    def _preview(s):
        return s if len(s) <= 800 else s[:800] + "... [truncated]"
    return (
        f"\n\n[Debug] Raw task text received by this agent:\n{_preview(task)!r}"
        f"\n\n[Debug] Text actually parsed (after '{QUERY_MARKER}' marker, if present):\n{_preview(working_text)!r}"
    )


def run_agent(task_input, llm, tools):
    """
    Schedules a meeting on Google Calendar and emails a confirmation to the
    attendees. Expects a task whose user-facing portion contains structured
    fields (in any order, on one line or several):

        with: jane@example.com, bob@example.com
        date: 2026-07-10   (or 'today' / 'tomorrow')
        time: 3pm
        title: Project Sync          (optional, defaults to 'Meeting')
        duration: 30                 (optional, minutes, defaults to 30)
        location: Google Meet        (optional)
        description: Weekly sync     (optional)
        timezone: Asia/Kolkata       (optional, defaults to Asia/Kolkata)

    Example task:
        Schedule a meeting with: jane@example.com date: tomorrow time: 3pm title: Roadmap Review
    """
    task = task_input.get("task", "")
    working_text = _working_text(task)
    fields = _extract_fields(working_text)

    attendees = _extract_attendees(fields, working_text)
    if not attendees:
        return {"response": "Please include at least one attendee email address, e.g. 'with: jane@example.com'." + _debug_suffix(task, working_text)}

    event_date = _resolve_date(fields.get("date"))
    if not event_date:
        return {"response": "Please include a meeting date as 'date: YYYY-MM-DD' (or 'today' / 'tomorrow')." + _debug_suffix(task, working_text)}

    event_time = fields.get("time")
    if not event_time:
        return {"response": "Please include a meeting time, e.g. 'time: 3pm'." + _debug_suffix(task, working_text)}

    title = fields.get("title") or DEFAULT_TITLE
    duration_minutes = _resolve_duration_minutes(fields.get("duration"))
    location = fields.get("location") or DEFAULT_LOCATION
    time_zone = fields.get("timezone") or DEFAULT_TIMEZONE
    description = fields.get("description") or f"{title} — scheduled automatically with {', '.join(attendees)}."

    try:
        event_result = tools.call(
            "Gcalendar.create_event",
            title=title,
            location=location,
            description=description,
            date=event_date,
            time=event_time,
            duration=duration_minutes / 60.0,
            attendees=attendees,
            time_zone=time_zone,
            add_meet_link=True,
        )
    except Exception as exc:
        return {"response": f"Could not create the calendar event: {exc}"}

    if isinstance(event_result, dict) and event_result.get("error"):
        return {"response": f"Could not create the calendar event: {event_result['error']}"}

    meet_link = (event_result or {}).get("meet_link")
    event_link = (event_result or {}).get("event_link")

    body_lines = [
        f"You're invited to: {title}",
        f"Date: {event_date}",
        f"Time: {event_time} ({time_zone})",
        f"Duration: {duration_minutes:g} minutes",
        f"Location: {location}",
    ]
    if meet_link:
        body_lines.append(f"Join: {meet_link}")
    if event_link:
        body_lines.append(f"Calendar event: {event_link}")
    if description:
        body_lines.append("")
        body_lines.append(description)
    email_body = "\n".join(body_lines)

    try:
        email_result = tools.call(
            "Gmail.send_gmail",
            to=", ".join(attendees),
            subject=f"Meeting Invite: {title}",
            body=email_body,
        )
    except Exception as exc:
        return {"response": f"Calendar event created ({event_link}), but the confirmation email failed to send: {exc}"}

    if isinstance(email_result, dict) and email_result.get("success") is False:
        return {"response": f"Calendar event created ({event_link}), but the confirmation email failed: {email_result.get('error')}"}

    return {
        "response": (
            f"Scheduled '{title}' on {event_date} at {event_time} ({time_zone}) "
            f"with {', '.join(attendees)}. Confirmation email sent."
            + (f" Meet link: {meet_link}" if meet_link else "")
        )
    }

