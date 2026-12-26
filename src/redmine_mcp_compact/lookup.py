"""Names to ids, and the vocabulary shown in tool descriptions.

Everything that asks Redmine blocks and is called through ``in_thread``. The
vocabulary is loaded once per call by the middleware and only read elsewhere.
"""

import os
import re
import time
from typing import Any, Dict, List, Optional

from redminelib.exceptions import ForbiddenError

from redmine_mcp_server.extensions import get_redmine_client

_TTL = 600
_HOURS = r"(?:h|std|hours?|stunden?)"
_MINUTES = r"(?:m|min|minutes?|minuten?)"
_vocab: Dict[str, Any] = {}
_vocab_at = 0.0


class Refusal(Exception):
    """A call that cannot be understood; the text tells the model what to send."""


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def _is_id(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit())


def refresh() -> None:
    """Load statuses, trackers, priorities and activities if older than _TTL.

    Only instance-wide names an administrator defined, so sharing them between
    users discloses nothing.
    """
    global _vocab, _vocab_at
    client = get_redmine_client()
    # Redmine answers a wrong key with what strangers may see, often nothing.
    # Only this address refuses it, so ask it before trusting any answer.
    client.user.get("current")
    if _vocab and time.monotonic() - _vocab_at < _TTL:
        return
    _vocab = {
        "status": [
            {"id": s.id, "name": s.name, "is_closed": bool(getattr(s, "is_closed", 0))}
            for s in client.issue_status.all()
        ],
        "tracker": [{"id": t.id, "name": t.name} for t in client.tracker.all()],
        "priority": _enumeration(client, "issue_priorities"),
        "activity": _enumeration(client, "time_entry_activities"),
    }
    _vocab_at = time.monotonic()


def vocabulary() -> Dict[str, List[Dict[str, Any]]]:
    """What :func:`refresh` loaded. Never does I/O, so it is safe anywhere."""
    return _vocab


def _enumeration(client: Any, resource: str) -> List[Dict[str, Any]]:
    return [
        {"id": e.id, "name": e.name, "is_default": bool(getattr(e, "is_default", 0))}
        for e in client.enumeration.filter(resource=resource)
        if getattr(e, "active", True)
    ]


def _pick(kind: str, value: Any, entries: List[Dict[str, Any]]) -> int:
    if isinstance(value, dict):
        value = value.get("id", value.get("name"))
    for entry in entries:
        if _norm(entry["name"]) == _norm(value):
            return entry["id"]
    if _is_id(value) and any(e["id"] == int(value) for e in entries):
        return int(value)
    names = ", ".join(e["name"] for e in entries)
    raise Refusal(f"Unknown {kind} {value!r}. Nothing was changed. Valid: {names}.")


def pick(kind: str, value: Any) -> int:
    return _pick(kind, value, vocabulary()[kind])


def is_closed(status_id: Any) -> Optional[bool]:
    for status in vocabulary()["status"]:
        if status["id"] == status_id:
            return status["is_closed"]
    return None


def name_of(kind: str, value: Any) -> Any:
    for entry in vocabulary().get(kind, []):
        if str(entry["id"]) == str(value):
            return entry["name"]
    return value


def project(value: Any) -> int:
    """A project's numeric id from its id, identifier or name."""
    if _is_id(value):
        return int(value)
    projects = list(get_redmine_client().project.all())
    for attr in ("identifier", "name"):
        for p in projects:
            if _norm(getattr(p, attr, "")) == _norm(value):
                return p.id
    names = ", ".join(f"{p.identifier} ({p.name})" for p in projects)
    raise Refusal(f"Unknown project {value!r}. Valid: {names}.")


def configured_me() -> Optional[int]:
    """The person behind a shared API account (``REDMINE_ME_USER_ID``)."""
    raw = os.environ.get("REDMINE_ME_USER_ID", "").strip()
    # In the per-user modes every caller has an account of their own.
    if os.environ.get("REDMINE_AUTH_MODE", "legacy").lower() != "legacy":
        return None
    return int(raw) if raw.isdigit() else None


def me() -> int:
    return configured_me() or get_redmine_client().user.get("current").id


def user(value: Any, project_id: Optional[int] = None) -> int:
    """A user's id from an id, ``me`` or a project member's name."""
    if isinstance(value, dict):
        value = value.get("id", value.get("name"))
    if _is_id(value):
        return int(value)
    if _norm(value) in ("me", "ich", "myself"):
        return me()
    client = get_redmine_client()
    project_ids = [project_id] if project_id else [p.id for p in client.project.all()]
    members: Dict[int, str] = {}
    for pid in project_ids:
        for membership in client.project_membership.filter(project_id=pid):
            member = getattr(membership, "user", None)
            if member is not None:
                members[member.id] = member.name
    exact = [i for i, n in members.items() if _norm(n) == _norm(value)]
    partial = [i for i, n in members.items() if _norm(value) in _norm(n)]
    for found in (exact, partial):
        if len(found) == 1:
            return found[0]
    names = ", ".join(sorted(members.values())) or "none visible"
    problem = "Ambiguous" if len(exact) > 1 or len(partial) > 1 else "Unknown"
    raise Refusal(
        f"{problem} user {value!r}. Nothing was changed. Project members: {names}."
    )


def activity(value: Any, project_id: Optional[int]) -> int:
    """An activity id that is valid in the project, or the default one."""
    entries = vocabulary()["activity"]
    if project_id:
        found = get_redmine_client().project.get(
            project_id, include="time_entry_activities"
        )
        own = [
            {
                "id": a["id"] if isinstance(a, dict) else a.id,
                "name": a["name"] if isinstance(a, dict) else a.name,
                "is_default": bool(
                    a.get("is_default")
                    if isinstance(a, dict)
                    else getattr(a, "is_default", False)
                ),
            }
            for a in (getattr(found, "time_entry_activities", None) or [])
        ]
        entries = own or entries
    if value is not None:
        return _pick("activity", value, entries)
    default = [e for e in entries if e.get("is_default")] or entries
    if len(default) == 1:
        return default[0]["id"]
    names = ", ".join(e["name"] for e in entries) or "none defined in Redmine"
    raise Refusal(f"No time was booked: `activity` is required. Valid: {names}.")


def hours(value: Any) -> float:
    """Decimal hours from 1.5, "1,5", "1:30", "1h 30m" or "90m"."""
    text = _norm(value).replace(",", ".")
    clock = re.fullmatch(r"(\d+):([0-5]\d)", text)
    minutes = re.fullmatch(rf"(\d+)\s*{_MINUTES}", text)
    decimal = re.fullmatch(
        rf"(\d+(?:\.\d+)?)\s*(?:{_HOURS}\s*(?:(\d+)\s*{_MINUTES})?)?", text
    )
    if clock:
        result = int(clock[1]) + int(clock[2]) / 60
    elif minutes:
        result = int(minutes[1]) / 60
    elif decimal:
        result = float(decimal[1]) + int(decimal[2] or 0) / 60
    else:
        raise Refusal(f'Cannot read hours {value!r}. Use 1.5, "1:30" or "90m".')
    if not 0 < result <= 24:
        raise Refusal(f"hours must be above 0 and at most 24, got {value!r}.")
    return round(result, 4)


def date(value: Any) -> str:
    text = str(value).strip()
    german = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    if german:
        text = f"{german[3]}-{int(german[2]):02d}-{int(german[1]):02d}"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise Refusal(f"Cannot read date {value!r}. Use YYYY-MM-DD.")
    return text


def flag(value: Any) -> Any:
    """Redmine writes a yes/no custom field as "1" or "0"."""
    return ("1" if value else "0") if isinstance(value, bool) else value


def time_fields(project_id: Optional[int] = None) -> Optional[Dict[int, str]]:
    """The time entry custom fields this account may see, ``{id: name}``.

    Redmine lists them only to administrators, but shows every one the account
    may see, filled or not, on each time entry. ``None`` if there is no entry to
    learn from. Not cached: what is visible depends on the account.
    """
    scopes: List[Dict[str, Any]] = [{"project_id": project_id}] if project_id else []
    for scope in [*scopes, {}]:
        try:
            entries = list(get_redmine_client().time_entry.filter(limit=1, **scope))
        except ForbiddenError:
            continue
        if entries:
            fields = entries[0].raw().get("custom_fields") or []
            return {f["id"]: f["name"] for f in fields}
    return None


_FIELDS_HELP = (
    "A field that is missing here is hidden from the Redmine account of this "
    "server: an administrator has to make it visible to its role under "
    "Administration, Custom fields, Spent time. Do not retry, tell the user."
)


def time_field_values(
    wanted: Dict[str, Any], project_id: Optional[int]
) -> List[Dict[str, Any]]:
    """``{"Start Time": "09:00"}`` as the ``{id, value}`` list Redmine takes."""
    known = time_fields(project_id)
    out = []
    for key, value in wanted.items():
        by_id = re.fullmatch(r"(?:cf_)?(\d+)", str(key).strip())
        matches = [i for i, name in (known or {}).items() if _norm(name) == _norm(key)]
        if not matches and by_id and (known is None or int(by_id[1]) in known):
            matches = [int(by_id[1])]
        if len(matches) != 1:
            if known is None:
                raise Refusal(
                    f"Cannot look up custom field {key!r}: this account sees no time "
                    "entry yet that would show the names. Nothing was changed. Use "
                    'the field\'s id, e.g. {"cf_8": "09:00"}, or leave it out.'
                )
            names = ", ".join(f"{n} (cf_{i})" for i, n in known.items()) or "none"
            problem = "Ambiguous" if matches else "Unknown"
            raise Refusal(
                f"{problem} time entry custom field {key!r}. Nothing was changed. "
                f"Valid: {names}. {_FIELDS_HELP}"
            )
        value = "" if value is None else flag(value)
        out.append({"id": matches[0], "value": value})
    return out
