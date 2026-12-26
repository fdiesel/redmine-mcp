"""Rewrites tool listings, calls and results. See ``CompactMiddleware``."""

import json
import logging
import os
from datetime import date as date_type
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastmcp.server.middleware import Middleware
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from redmine_mcp_server.extensions import (
    READ_ONLY_ERROR,
    get_redmine_client,
    handle_redmine_error,
    in_thread,
    is_read_only_mode,
    wrap_insecure_content,
)

from . import lookup
from .lookup import Refusal
from .specs import SPECS

logger = logging.getLogger("redmine_mcp_compact")

Args = Dict[str, Any]
Call = Callable[[Args], Awaitable[Any]]

# What a model may write for a field, and the name Redmine knows it by.
_ALIASES = {
    "status_id": "status",
    "status_name": "status",
    "tracker_id": "tracker",
    "priority_id": "priority",
    "assigned_to_id": "assigned_to",
    "assignee": "assigned_to",
    "comment": "notes",
    "note": "notes",
    "parent_id": "parent_issue_id",
}
_LIST_FIELDS = [
    "id",
    "subject",
    "status",
    "tracker",
    "priority",
    "assigned_to",
    "project",
    "parent",
    "due_date",
    "updated_on",
]
_DETAIL_FIELDS = _LIST_FIELDS + [
    "description",
    "author",
    "category",
    "fixed_version",
    "start_date",
    "done_ratio",
    "estimated_hours",
    "spent_hours",
    "is_private",
    "closed_on",
    "created_on",
]


class Failed(Exception):
    """The server answered a forwarded call with an error envelope."""

    def __init__(self, envelope: Dict[str, Any]):
        super().__init__(envelope.get("error"))
        self.envelope = envelope


def _json_object(value: Any, name: str) -> Dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise Refusal(f"`{name}` must be an object. Nothing was changed.")
    if not isinstance(value, dict):
        raise Refusal(f"`{name}` must be an object. Nothing was changed.")
    return dict(value)


def _flatten(args: Args, wrapper: str) -> Args:
    """Undo ``{"filters": {...}}`` / ``{"fields": {...}}``, however often nested."""
    out = dict(args)
    while isinstance(out.get(wrapper), (dict, str)):
        out = {**_json_object(out.pop(wrapper), wrapper), **out}
    return out


def _canonical(args: Args) -> Args:
    out: Args = {}
    for key, value in args.items():
        name = _ALIASES.get(key, key)
        if value is None:
            continue
        if name in out and out[name] != value:
            raise Refusal(
                f"`{name}` was given twice with different values. Nothing was changed."
            )
        out[name] = value
    return out


def _known_only(args: Args, tool: str) -> None:
    known = SPECS[tool]["schema"]["properties"]
    unknown = sorted(set(args) - set(known))
    if unknown:
        raise Refusal(
            f"Unknown parameter {', '.join(unknown)}. Nothing was changed. "
            f"Valid: {', '.join(known)}."
        )


def _name(ref: Any) -> Any:
    return ref.get("name", ref.get("id")) if isinstance(ref, dict) else ref


def _trim(value: Any) -> Any:
    """Drop keys that carry nothing. ``False`` and ``0`` are answers and stay."""
    if isinstance(value, dict):
        trimmed = {k: _trim(v) for k, v in value.items()}
        return {k: v for k, v in trimmed.items() if v is not None and v != "" and v != []}
    if isinstance(value, list):
        return [_trim(v) for v in value]
    return value


def _issue(raw: Dict[str, Any], fields: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in fields:
        if key not in raw:
            continue
        out[key] = raw[key]["id"] if key == "parent" and raw[key] else _name(raw[key])
        if key == "status" and isinstance(raw[key], dict):
            out["is_closed"] = lookup.is_closed(raw[key].get("id"))
    if out.get("is_private") is False:
        del out["is_private"]
    return _trim(out)


def _issue_url(issue_id: Any) -> str:
    base = os.environ.get("REDMINE_PUBLIC_URL") or os.environ.get("REDMINE_URL", "")
    return f"{base.rstrip('/')}/issues/{issue_id}"


def _bounded(args: Args, key: str, default: int, top: int) -> int:
    value = args.pop(key, default)
    if not lookup._is_id(value) or int(value) < 1:
        raise Refusal(f"`{key}` must be a number from 1 to {top}.")
    return min(int(value), top)


# --- issues -----------------------------------------------------------------


def _status_filter(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return "|".join(str(lookup.pick("status", v)) for v in value)
    text = lookup._norm(value)
    if text in ("*", "all", "any", "alle"):
        return "*"
    if text in ("open", "o", "offen"):
        return "open"
    if text in ("closed", "c", "geschlossen"):
        return "closed"
    if "|" in text:
        return "|".join(str(lookup.pick("status", v)) for v in text.split("|"))
    return lookup.pick("status", value)


def _count(filters: Args) -> int:
    found = get_redmine_client().issue.filter(limit=1, **filters)
    list(found)
    return found.total_count


async def _list_issues(args: Args, call: Call) -> Any:
    args = _canonical(_flatten(args, "filters"))
    # Answers are always compact and paginated; these only shaped the old ones.
    for ignored in ("fields", "include_pagination_info"):
        args.pop(ignored, None)
    limit = _bounded(args, "limit", 50, 100)
    offset = args.pop("offset", 0)
    sort = args.pop("sort", None)
    # A parent filter is spelled like the field in a create call.
    if "parent_issue_id" in args:
        args["parent_id"] = args.pop("parent_issue_id")

    def resolve() -> Args:
        filters: Args = {}
        project = args.pop("project_id", None)
        if project is not None:
            filters["project_id"] = lookup.project(project)
        if "status" in args:
            filters["status_id"] = _status_filter(args.pop("status"))
        for kind in ("tracker", "priority"):
            if kind in args:
                filters[f"{kind}_id"] = lookup.pick(kind, args.pop(kind))
        if "assigned_to" in args:
            who = args.pop("assigned_to")
            if lookup._norm(who) in ("none", "unassigned", "!*"):
                filters["assigned_to_id"] = "!*"
            elif lookup._norm(who) == "*":
                filters["assigned_to_id"] = "*"
            else:
                filters["assigned_to_id"] = lookup.user(who, filters.get("project_id"))
        if "subject_contains" in args:
            filters["subject"] = f"~{args.pop('subject_contains')}"
        if "updated_since" in args:
            filters["updated_on"] = f">={lookup.date(args.pop('updated_since'))}"
        return {**args, **filters}

    filters = await in_thread(resolve)
    request: Args = {
        "limit": limit,
        "offset": offset,
        "include_pagination_info": True,
        "fields": _LIST_FIELDS,
        "filters": filters,
    }
    if sort:
        request["sort"] = sort
    raw = await call(request)
    issues = [_issue(i, _LIST_FIELDS) for i in raw["issues"]]
    page = raw["pagination"]
    out: Dict[str, Any] = {"total": page["total"], "issues": issues}
    if page["has_next"] and page["next_offset"] < (page["total"] or 0):
        out["next_offset"] = page["next_offset"]
    if "status_id" not in filters:
        out["showing"] = "open issues only"
        # The server vetted these filters in the call above, so Redmine
        # applies them here too.
        out["closed_not_shown"] = await in_thread(
            _count, {**filters, "status_id": "closed"}
        )
    return out


_HISTORY = {"status_id": "status", "tracker_id": "tracker", "priority_id": "priority"}


def _history(journals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for journal in journals:
        for detail in journal.get("details", []):
            kind = _HISTORY.get(detail.get("name"))
            if detail.get("property") != "attr" or kind != "status":
                continue
            out.append(
                {
                    "on": journal["created_on"],
                    "by": _name(journal["user"]),
                    "from": lookup.name_of(kind, detail.get("old_value")),
                    "to": lookup.name_of(kind, detail.get("new_value")),
                }
            )
    return out


async def _get_issue(args: Args, call: Call) -> Any:
    args = dict(args)
    wanted = args.pop("comment_limit", args.pop("journal_limit", None))
    show_comments = args.pop("include_journals", True)
    if wanted is not None and not lookup._is_id(wanted):
        raise Refusal("`comment_limit` must be a number.")
    comment_limit = 10 if wanted is None else int(wanted)
    request = {
        "issue_id": args.pop("issue_id", None),
        "include_children": args.pop("include_children", False),
        "include_relations": args.pop("include_relations", False),
    }
    raw = await call(request)
    out = _issue(raw, _DETAIL_FIELDS)
    out["url"] = _issue_url(raw["id"])
    out["custom_fields"] = {
        f["name"]: f["value"] for f in raw.get("custom_fields") or []
    }
    for key in ("children", "relations", "unmapped_fields"):
        out[key] = raw.get(key)
    out["attachments"] = [
        {k: a.get(k) for k in ("id", "filename", "filesize", "description")}
        for a in raw.get("attachments") or []
    ]
    journals = raw.get("journals") or []
    out["status_history"] = _history(journals)
    comments = [j for j in journals if j.get("notes")]
    out["comments_total"] = len(comments)
    if show_comments and comment_limit:
        out["comments"] = [
            {
                "id": j["id"],
                "on": j["created_on"],
                "by": _name(j["user"]),
                "private": j.get("private_notes") or None,
                "text": j["notes"],
            }
            for j in comments[-comment_limit:]
        ]
    return _trim(out)


async def _search(args: Args, call: Call) -> Any:
    args = _flatten(args, "options")
    limit = _bounded(args, "limit", 25, 100)
    project = args.pop("project_id", None)
    open_only = args.pop("open_only", args.pop("open_issues", False))
    query = args.pop("query", None)
    if not query:
        raise Refusal("`query` is required.")
    for ignored in ("fields", "include_pagination_info", "scope", "offset"):
        args.pop(ignored, None)
    _known_only(args, "search_redmine_issues")
    project_id = await in_thread(lookup.project, project) if project else None
    raw = await call(
        {
            "query": query,
            "limit": 100 if project_id else limit,
            "open_issues": bool(open_only),
            "fields": _LIST_FIELDS,
            "include_pagination_info": True,
        }
    )
    hits = raw["issues"]
    capped = raw["pagination"]["has_next"]
    if project_id:
        # Redmine's search has no project parameter outside a project's own URL.
        hits = [i for i in hits if (i.get("project") or {}).get("id") == project_id]
        capped = capped or len(hits) > limit
        hits = hits[:limit]
    out = {"count": len(hits), "issues": [_issue(i, _LIST_FIELDS) for i in hits]}
    if capped:
        out["more"] = "There may be more hits; use a narrower query."
    return out


def _resolve_fields(fields: Args, project_id: Optional[int]) -> Args:
    out = dict(fields)
    for kind in ("status", "tracker", "priority"):
        if kind in out:
            out[f"{kind}_id"] = lookup.pick(kind, out.pop(kind))
    if "assigned_to" in out:
        who = out.pop("assigned_to")
        nobody = lookup._norm(who) in ("", "none", "unassigned")
        out["assigned_to_id"] = "" if nobody else lookup.user(who, project_id)
    for key in ("start_date", "due_date"):
        if out.get(key):
            out[key] = lookup.date(out[key])
    # The server takes custom fields by name, checks them, and also accepts
    # Redmine's own list of {id, value}.
    custom = out.get("custom_fields")
    if isinstance(custom, (dict, str)):
        out.pop("custom_fields")
        for name, value in _json_object(custom, "custom_fields").items():
            out[name] = lookup.flag(value)
    return out


def _custom_pairs(custom: Any) -> List[Any]:
    """``(name or id, value)`` for both ways to write custom fields."""
    if isinstance(custom, dict):
        return list(custom.items())
    return [(f.get("id"), f.get("value")) for f in custom or [] if isinstance(f, dict)]


def _lost_custom(custom: Any, saved: Any) -> List[str]:
    """Custom fields that are not in the answer as they were sent.

    Redmine drops a field without a word when the account may not see it.
    """

    def label(value: Any) -> str:
        return "".join(c for c in str(value).casefold() if c.isalnum())

    def plain(value: Any) -> Any:
        if isinstance(value, list):
            return sorted(str(v) for v in value)
        return "" if value is None else str(value)

    found: Dict[str, Dict[str, Any]] = {}
    for field in saved or []:
        found[str(field["id"])] = found[f"cf{field['id']}"] = field
        found[label(field["name"])] = field
    missed = []
    for key, value in _custom_pairs(custom):
        field = found.get(label(key))
        if field is None or plain(field.get("value")) != plain(value):
            missed.append(str(field["name"] if field else key))
    return missed


def _lost(issue_id: int, sent: Args, custom: Any) -> List[str]:
    """What was sent but is not in the created issue.

    Redmine drops a field without a word when the tracker does not use it.
    """
    saved = get_redmine_client().issue.get(issue_id).raw()
    missed = []
    for key, wanted in sent.items():
        if wanted in (None, "", [], {}) or key not in _CHECKED:
            continue
        name = _CHECKED[key]
        found = saved.get(name)
        if isinstance(found, dict):
            found = found.get("id")
        if key == "description":
            same = bool(found)
        elif key in ("done_ratio", "estimated_hours"):
            same = found is not None and float(found) == float(wanted)
        else:
            same = str(found) == str(wanted)
        if not same:
            missed.append(name)
    return missed + _lost_custom(custom, saved.get("custom_fields"))


_CHECKED = {
    "status_id": "status",
    "tracker_id": "tracker",
    "priority_id": "priority",
    "assigned_to_id": "assigned_to",
    "parent_issue_id": "parent",
    **{
        k: k
        for k in (
            "description",
            "start_date",
            "due_date",
            "done_ratio",
            "estimated_hours",
        )
    },
}


async def _create_issue(args: Args, call: Call) -> Any:
    args = _canonical(_flatten(_flatten(args, "extra_fields"), "fields"))
    project = args.pop("project_id", None)
    if project is None or not args.get("subject"):
        raise Refusal("`project_id` and `subject` are required. Nothing was created.")
    subject = args.pop("subject")
    description = args.pop("description", "")
    passthrough = {k: args.pop(k) for k in ("uploads",) if k in args}
    custom = args.get("custom_fields")
    if isinstance(custom, str):
        custom = args["custom_fields"] = _json_object(custom, "custom_fields")
    if isinstance(custom, dict):
        custom = {name: lookup.flag(value) for name, value in custom.items()}

    def resolve() -> Any:
        project_id = lookup.project(project)
        return project_id, _resolve_fields(args, project_id)

    project_id, fields = await in_thread(resolve)
    raw = await call(
        {
            "project_id": project_id,
            "subject": subject,
            "description": description,
            "fields": fields,
            **passthrough,
        }
    )
    out = {"created": _issue(raw, _LIST_FIELDS), "url": _issue_url(raw["id"])}
    sent = {**fields, "description": description}
    missed = await in_thread(_lost, raw["id"], sent, custom)
    if missed:
        out["not_applied"] = missed
        out["hint"] = (
            "The issue exists, do not create it again. Redmine dropped these: either "
            "the tracker has the field switched off, or the Redmine account of this "
            "server may not see or set it. "
            "Try at most one update, then tell the user."
        )
    for key in ("unverified_fields", "upload_warnings"):
        if raw.get(key):
            out[key] = raw[key]
    return out


_REFUSED = "Redmine refused these; everything else was saved, do not resend it. "
_MAY_NOT_EDIT = (
    'Either the Redmine account of this server lacks the role permission "Edit '
    'issues" (with "Edit own issues" it can only change issues it created), or the '
    "tracker has the field switched off, or its role may not see the custom field. "
    "Retrying does not help, tell the user."
)
_UPDATE_PARAMS = (
    "uploads",
    "description_edits",
    "description_expected_sha256",
    "description_upload_id",
    "last_seen_journal_id",
)


async def _update_issue(args: Args, call: Call) -> Any:
    args = _canonical(_flatten(args, "fields"))
    issue_id = args.pop("issue_id", None)
    if not lookup._is_id(issue_id):
        raise Refusal("`issue_id` must be a number. Nothing was changed.")
    passthrough = {k: args.pop(k) for k in _UPDATE_PARAMS if k in args}
    if not args and not passthrough:
        raise Refusal("No change was given. Nothing was changed.")

    def resolve() -> Args:
        project_id = None
        if "assigned_to" in args and not lookup._is_id(args["assigned_to"]):
            project_id = get_redmine_client().issue.get(int(issue_id)).project.id
        return _resolve_fields(args, project_id)

    fields = await in_thread(resolve)
    raw = await call({"issue_id": int(issue_id), "fields": fields, **passthrough})
    out: Dict[str, Any] = {
        "updated": _issue(raw, _LIST_FIELDS),
        "url": _issue_url(raw["id"]),
    }
    if fields.get("notes"):
        out["comment_added"] = True
    missed = [f.removesuffix("_id") for f in raw.get("unapplied_fields") or []]
    if any(name.startswith("cf_") for name in missed):
        names = await in_thread(_issue_field_names, raw["project"]["id"])
        missed = [names.get(name, name) for name in missed]
    if missed:
        out["not_applied"] = missed
        out["hint"] = _REFUSED + _MAY_NOT_EDIT
        if {"status", "status_name"} & set(missed):
            allowed = await in_thread(_allowed_statuses, int(issue_id))
            # Redmine lists what the workflow allows even to an account that
            # may not edit the issue at all.
            if allowed and fields.get("status_id") not in [s["id"] for s in allowed]:
                out["hint"] = _REFUSED + "The workflow does not allow this status now."
                out["allowed_statuses"] = [s["name"] for s in allowed]
    if raw.get("unverified_fields"):
        out["unverified_fields"] = raw["unverified_fields"]
    return out


def _issue_field_names(project_id: int) -> Dict[str, str]:
    try:
        project = get_redmine_client().project.get(
            project_id, include="issue_custom_fields"
        )
        fields = project.raw().get("issue_custom_fields") or []
        return {f"cf_{f['id']}": f["name"] for f in fields}
    except Exception as exc:
        logger.warning("custom field names not readable: %s", exc)
        return {}


def _allowed_statuses(issue_id: int) -> Optional[List[Dict[str, Any]]]:
    """What the workflow lets this user set. Redmine 5.0 or later."""
    try:
        issue = get_redmine_client().issue.get(issue_id, include="allowed_statuses")
        return issue.raw().get("allowed_statuses")
    except Exception as exc:
        logger.warning("allowed statuses of #%s not readable: %s", issue_id, exc)
        return None


# --- time -------------------------------------------------------------------


def _entry(raw: Dict[str, Any]) -> Dict[str, Any]:
    return _trim(
        {
            "id": raw["id"],
            "hours": raw["hours"],
            "spent_on": str(raw["spent_on"]),
            "activity": _name(raw["activity"]),
            "user": _name(raw["user"]),
            "project": _name(raw["project"]),
            "issue": (raw.get("issue") or {}).get("id"),
            # Free text written by people, marked as the server marks it.
            "comments": wrap_insecure_content(raw.get("comments") or ""),
            "custom_fields": {
                f["name"]: f.get("value") for f in raw.get("custom_fields") or []
            },
        }
    )


def _record(entry: Any) -> Dict[str, Any]:
    return {"user": None, "project": None, "activity": None, **entry.raw()}


def _save_time(request: Args) -> Dict[str, Any]:
    """Create or update. The wrapped tool knows no custom fields and drops them."""
    if is_read_only_mode():
        raise Failed(dict(READ_ONLY_ERROR))
    entries = get_redmine_client().time_entry
    entry_id = request.get("time_entry_id")
    fields = {k: v for k, v in request.items() if k != "time_entry_id"}
    try:
        if entry_id is None:
            return _record(entries.create(**fields))
        entries.update(entry_id, **fields)
        return _record(entries.get(entry_id))
    except Exception as exc:
        kind = "time entry" if entry_id else "issue" if "issue_id" in fields else "project"
        ref = entry_id or fields.get("issue_id") or fields.get("project_id")
        context = {"resource_type": kind, "resource_id": ref}
        raise Failed(handle_redmine_error(exc, "saving a time entry", context))


async def _time_entry(args: Args, call: Call) -> Any:
    args = {k: v for k, v in _flatten(args, "fields").items() if v is not None}
    action = args.pop("action", "create")
    if "activity_id" in args:
        args["activity"] = args.pop("activity_id")
    if "user_id" in args:
        args["user"] = args.pop("user_id")
    _known_only(args, "manage_time_entry")
    if action not in ("create", "update"):
        raise Refusal('`action` must be "create" or "update".')
    if action == "create" and "hours" not in args:
        raise Refusal("`hours` is required. No time was booked.")
    if action == "create" and not ({"issue_id", "project_id"} & set(args)):
        raise Refusal("`issue_id` or `project_id` is required. No time was booked.")
    if action == "update" and "time_entry_id" not in args:
        raise Refusal("`time_entry_id` is required for update. Nothing was changed.")

    custom = _json_object(args.pop("custom_fields", None), "custom_fields")

    def resolve() -> Args:
        client = get_redmine_client()
        out: Args = {}
        if "hours" in args:
            out["hours"] = lookup.hours(args["hours"])
        if "spent_on" in args:
            out["spent_on"] = lookup.date(args["spent_on"])
        if "comments" in args:
            out["comments"] = args["comments"]
        if action == "update":
            out["time_entry_id"] = int(args["time_entry_id"])
            moved = sorted({"issue_id", "project_id", "user"} & set(args))
            if moved:
                raise Refusal(
                    f"{', '.join(moved)} cannot be changed on an existing entry. "
                    "Nothing was changed."
                )
            if "activity" in args or custom:
                project_id = client.time_entry.get(out["time_entry_id"]).project.id
            if "activity" in args:
                out["activity_id"] = lookup.activity(args["activity"], project_id)
            if custom:
                out["custom_fields"] = lookup.time_field_values(custom, project_id)
            if len(out) == 1:
                raise Refusal("No change was given. Nothing was changed.")
            return out
        if "issue_id" in args:
            out["issue_id"] = int(args["issue_id"])
            project_id = client.issue.get(out["issue_id"]).project.id
        else:
            project_id = out["project_id"] = lookup.project(args["project_id"])
        out["activity_id"] = lookup.activity(args.get("activity"), project_id)
        if "user" in args:
            out["user_id"] = lookup.user(args["user"], project_id)
        elif lookup.configured_me():
            out["user_id"] = lookup.configured_me()
        if custom:
            out["custom_fields"] = lookup.time_field_values(custom, project_id)
        return out

    request = await in_thread(resolve)
    raw = await in_thread(_save_time, request)
    out: Dict[str, Any] = {
        "booked" if action == "create" else "updated": _entry(raw)
    }
    wanted = request.get("user_id")
    actual = (raw.get("user") or {}).get("id")
    if wanted and actual != wanted:
        out["warning"] = (
            f"Booked for {_name(raw['user'])} instead of the requested user: this "
            "account may not log time for others. Do not book it again."
        )
    missed = _lost_custom(request.get("custom_fields"), raw.get("custom_fields"))
    if missed:
        out["not_applied"] = missed
        out["hint"] = (
            "Everything else was saved, do not book it again. The Redmine account "
            "of this server may not see these fields in this project: an "
            "administrator has to make them visible to its role under "
            "Administration, Custom fields, Spent time. Tell the user."
        )
    return out


async def _time_entries(args: Args, call: Call) -> Any:
    args = {k: v for k, v in _flatten(args, "filters").items() if v is not None}
    if "user_id" in args:
        args["user"] = args.pop("user_id")
    limit = _bounded(args, "limit", 100, 100)
    offset = args.pop("offset", 0)
    _known_only(args, "list_time_entries")

    def resolve() -> Args:
        out: Args = {"limit": limit, "offset": offset}
        if "issue_id" in args:
            out["issue_id"] = int(args["issue_id"])
        if "project_id" in args:
            out["project_id"] = lookup.project(args["project_id"])
        if "user" in args:
            out["user_id"] = lookup.user(args["user"], out.get("project_id"))
        for key in ("from_date", "to_date"):
            if key in args:
                out[key] = lookup.date(args[key])
        return out

    def load() -> List[Dict[str, Any]]:
        filters = resolve()
        try:
            return [_record(e) for e in get_redmine_client().time_entry.filter(**filters)]
        except Exception as exc:
            raise Failed(handle_redmine_error(exc, "listing time entries"))

    raw = await in_thread(load)
    out: Dict[str, Any] = {
        "count": len(raw),
        "hours_sum": round(sum(e["hours"] for e in raw), 2),
        "entries": [_entry(e) for e in raw],
    }
    if len(raw) == limit:
        out["next_offset"] = offset + limit
        out["note"] = "There may be more entries; hours_sum covers only these."
    return out


# --- projects and the rest --------------------------------------------------


async def _summary(args: Args, call: Call) -> Any:
    days = _bounded(args := dict(args), "days", 30, 3650)
    if args.get("project_id") is None:
        raise Refusal("`project_id` is required.")

    def summarize() -> Any:
        project_id = lookup.project(args["project_id"])
        project = get_redmine_client().project.get(project_id)
        base = {"project_id": project_id}
        by_status = {
            s["name"]: {
                "count": _count({**base, "status_id": s["id"]}),
                "is_closed": s["is_closed"],
            }
            for s in lookup.vocabulary()["status"]
        }
        by_status = {name: v for name, v in by_status.items() if v["count"]}
        since = (date_type.today() - timedelta(days=days)).isoformat()
        recent = {**base, "status_id": "*"}
        closed = sum(v["count"] for v in by_status.values() if v["is_closed"])
        total = sum(v["count"] for v in by_status.values())
        updated = get_redmine_client().issue.filter(
            **recent, updated_on=f">={since}", sort="updated_on:desc", limit=25
        )
        rows = [
            {
                "id": i.id,
                "subject": i.subject,
                "status": i.status.name,
                "is_closed": lookup.is_closed(i.status.id),
                "updated_on": str(i.updated_on),
            }
            for i in updated
        ]
        return {
            "project": project.name,
            "total": total,
            "open": total - closed,
            "closed": closed,
            "by_status": by_status,
            "since": since,
            "created": _count({**recent, "created_on": f">={since}"}),
            "updated": updated.total_count,
            "recently_updated": rows,
        }

    return await in_thread(summarize)


async def _projects(args: Args, call: Call) -> Any:
    raw = await call({})
    return [
        _trim({k: p.get(k) for k in ("id", "identifier", "name", "description")})
        for p in raw
    ]


async def _by_project(args: Args, call: Call) -> Any:
    """Tools that only need ``project_id`` resolved and their answer trimmed."""
    args = {k: v for k, v in args.items() if v is not None}
    if "project_id" in args:
        args["project_id"] = await in_thread(lookup.project, args["project_id"])
    return _trim(await call(args))


async def _attachment(args: Args, call: Call) -> Any:
    return _trim(await call(args))


HANDLERS: Dict[str, Callable[[Args, Call], Awaitable[Any]]] = {
    "list_redmine_issues": _list_issues,
    "get_redmine_issue": _get_issue,
    "search_redmine_issues": _search,
    "create_redmine_issue": _create_issue,
    "update_redmine_issue": _update_issue,
    "manage_time_entry": _time_entry,
    "list_time_entries": _time_entries,
    "list_redmine_projects": _projects,
    "summarize_project_status": _summary,
    "list_project_members": _by_project,
    "list_redmine_versions": _by_project,
    "list_project_issue_custom_fields": _by_project,
    "manage_issue_relation": _by_project,
    "manage_issue_note": _by_project,
    "manage_redmine_wiki_page": _by_project,
    "get_redmine_attachment": _attachment,
}


# Redmine answers 403 without a reason, and models then guess at one.
_NEEDS = {
    "manage_time_entry": (
        'module "Time tracking" enabled in the project, and role permission "Log '
        'spent time"; for another user also "Log spent time for other users"; to '
        'correct an entry "Edit time logs"'
    ),
    "list_time_entries": 'role permission "View spent time"',
    "manage_redmine_wiki_page": (
        'module "Wiki" enabled in the project, and role permission "View wiki", '
        '"Edit wiki pages", "Rename wiki pages" or "Delete wiki pages"'
    ),
    "create_redmine_issue": 'role permission "Add issues"',
    "update_redmine_issue": 'role permission "Edit issues" or "Add notes"',
    "manage_issue_relation": 'role permission "Manage issue relations"',
    "manage_issue_note": 'role permission "Edit notes" or "Edit own notes"',
}


def _explain(tool: str, envelope: Dict[str, Any]) -> Dict[str, Any]:
    if envelope.get("code") == "FORBIDDEN" and tool in _NEEDS:
        return {
            **envelope,
            "error": f"Redmine refused this (403). Nothing was changed. "
            f"The Redmine account of this server needs: {_NEEDS[tool]}.",
        }
    if tool == "manage_time_entry" and "User is invalid" in str(envelope["error"]):
        return {
            **envelope,
            "error": "No time was booked. The Redmine account of this server may "
            'not log time for this user. It needs the role permission "Log spent '
            'time for other users", and the user must be a project member who may '
            "log time.",
        }
    return envelope


def _payload(result: Any) -> Any:
    """What a tool returned, or ``Failed`` if that was an error envelope."""
    structured = result.structured_content
    if structured is None:
        structured = json.loads(result.content[0].text) if result.content else {}
    if isinstance(structured, dict) and set(structured) == {"result"}:
        structured = structured["result"]
    envelope = structured
    if isinstance(structured, list) and len(structured) == 1:
        envelope = structured[0]
    if isinstance(envelope, dict) and envelope.get("error") is not None:
        raise Failed(envelope)
    return structured


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _error(envelope: Dict[str, Any]) -> ToolResult:
    # The server's outer middleware reads the structured envelope and marks
    # the result as failed.
    return ToolResult(
        content=[TextContent(type="text", text=_text(envelope))],
        structured_content=envelope,
    )


def _names(entries: List[Dict[str, Any]]) -> str:
    # Administrator-defined, but still kept to one short line each.
    return ", ".join(" ".join(str(e["name"]).split())[:40] for e in entries[:40])


def _time_field_line() -> str:
    fields = lookup.time_fields()
    if not fields:
        return ""
    return f"Custom fields: {_names([{'name': n} for n in fields.values()])}."


def _vocabulary_lines() -> Dict[str, str]:
    words = lookup.vocabulary()
    names = _names

    status = words["status"]
    return {
        "statuses": (
            f"Statuses, open: {names([s for s in status if not s['is_closed']])}; "
            f"closed: {names([s for s in status if s['is_closed']])}."
        ),
        "trackers": f"Trackers: {names(words['tracker'])}.",
        "priorities": f"Priorities: {names(words['priority'])}.",
        "activities": f"Activities: {names(words['activity'])}.",
    }


class CompactMiddleware(Middleware):
    """Short tool descriptions in, tolerant calls through, short answers out.

    The wrapped tools keep doing the work and the permission checks. This only
    translates, and a call it cannot translate with certainty is refused with
    the valid values instead of being passed on as a guess.
    """

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        try:
            await in_thread(lookup.refresh)
            lines = _vocabulary_lines()
            lines["time_fields"] = await in_thread(_time_field_line)
        except Exception as exc:  # listing tools must not fail over this
            logger.warning("vocabulary not readable: %s", exc)
            lines = dict.fromkeys(
                ("statuses", "trackers", "priorities", "activities", "time_fields"), ""
            )
        out = []
        for tool in tools:
            spec = SPECS.get(tool.name)
            if spec is not None:
                description = spec["description"].format(**lines).strip()
                tool = tool.model_copy(
                    update={
                        "description": description,
                        "parameters": spec["schema"],
                        "output_schema": None,
                    }
                )
            out.append(tool)
        return out

    async def on_call_tool(self, context, call_next):
        message = context.message
        handler = HANDLERS.get(message.name)
        if handler is None:
            return await call_next(context)

        async def call(arguments: Args) -> Any:
            forwarded = message.model_copy(update={"arguments": arguments})
            return _payload(await call_next(context.copy(message=forwarded)))

        try:
            await in_thread(lookup.refresh)
            answer = await handler(dict(message.arguments or {}), call)
        except Refusal as exc:
            return _error({"error": str(exc), "code": "INVALID_ARGUMENTS"})
        except Failed as exc:
            return _error(_explain(message.name, exc.envelope))
        except (ValueError, TypeError, KeyError) as exc:
            logger.exception("compact layer failed on %s", message.name)
            return _error(
                {
                    "error": f"Cannot process this {message.name} call: {exc!r}. "
                    "Check in Redmine whether anything changed before retrying.",
                    "code": "COMPACT_LAYER",
                }
            )
        except Exception as exc:
            if type(exc).__module__.startswith(("redminelib", "requests")):
                envelope = handle_redmine_error(exc, f"calling {message.name}")
                return _error(_explain(message.name, envelope))
            raise
        return ToolResult(content=[TextContent(type="text", text=_text(answer))])
