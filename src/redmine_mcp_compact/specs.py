"""The tool descriptions and input schemas a model sees.

``{statuses}``, ``{trackers}``, ``{priorities}``, ``{activities}`` and
``{time_fields}`` are filled with this Redmine's own names, so a model never has to look them up.
"""

from typing import Any, Dict, Optional


def _s(desc: str = "", **extra: Any) -> Dict[str, Any]:
    return {"type": "string", **({"description": desc} if desc else {}), **extra}


def _i(desc: str = "", **extra: Any) -> Dict[str, Any]:
    return {"type": "integer", **({"description": desc} if desc else {}), **extra}


def _schema(props: Dict[str, Any], required: Optional[list] = None) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


PROJECT = _s("Project identifier, name or id")
STATUS = _s("Status name")
FIELDS = {
    "status": STATUS,
    "tracker": _s("Tracker name"),
    "priority": _s("Priority name"),
    "assigned_to": _s('Full name, user id or "me"'),
    "parent_issue_id": _i(),
    "start_date": _s("YYYY-MM-DD"),
    "due_date": _s("YYYY-MM-DD"),
    "done_ratio": _i("Percent done"),
    "estimated_hours": {"type": "number"},
    "custom_fields": {
        "type": "object",
        "description": 'By name, e.g. {"Reported date": "2026-01-31"}',
    },
}
EDITS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"find": _s(), "replace": _s()},
        "required": ["find", "replace"],
    },
}

SPECS: Dict[str, Dict[str, Any]] = {
    "list_redmine_issues": {
        "description": (
            "List issues. Without `status` only OPEN issues are returned, and "
            "`closed_not_shown` counts the rest. Each issue has `status` and "
            "`is_closed`. Descriptions are left out; use get_redmine_issue.\n"
            "{statuses}\n{trackers}\n{priorities}"
        ),
        "schema": _schema(
            {
                "project_id": PROJECT,
                "status": _s('"open" (default), "closed", "all" or a status name'),
                "tracker": _s("Tracker name"),
                "priority": _s("Priority name"),
                "assigned_to": _s('Full name, user id, "me" or "none"'),
                "subject_contains": _s("Words of two or more letters"),
                "updated_since": _s("YYYY-MM-DD"),
                "sort": _s("e.g. updated_on:desc"),
                "limit": _i("Default 50, max 100"),
                "offset": _i(),
                "filters": {
                    "type": "object",
                    "description": (
                        "Other Redmine filters, e.g. parent_id, due_date, cf_<id>"
                    ),
                },
            }
        ),
    },
    "get_redmine_issue": {
        "description": (
            "Read one issue: current status, description, attachments, status "
            "history and the newest comments (`comments_total` says how many "
            "exist)."
        ),
        "schema": _schema(
            {
                "issue_id": _i(),
                "comment_limit": _i("Newest comments to return, default 10, 0 for none"),
                "include_children": {"type": "boolean"},
                "include_relations": {"type": "boolean"},
            },
            ["issue_id"],
        ),
    },
    "search_redmine_issues": {
        "description": (
            "Full-text search over subject, description and comments of open "
            "and closed issues."
        ),
        "schema": _schema(
            {
                "query": _s(),
                "project_id": PROJECT,
                "open_only": {"type": "boolean"},
                "limit": _i("Default 25, max 100"),
            },
            ["query"],
        ),
    },
    "create_redmine_issue": {
        "description": "Create an issue.\n{statuses}\n{trackers}\n{priorities}",
        "schema": _schema(
            {"project_id": PROJECT, "subject": _s(), "description": _s(), **FIELDS},
            ["project_id", "subject"],
        ),
    },
    "update_redmine_issue": {
        "description": (
            "Change an issue and/or add a comment (`notes`). Send only what "
            "changes. The reply lists `not_applied` when Redmine refused part "
            "of it.\n{statuses}\n{trackers}\n{priorities}"
        ),
        "schema": _schema(
            {
                "issue_id": _i(),
                "notes": _s("Comment to add"),
                "subject": _s(),
                **FIELDS,
                "description": _s("Replaces the whole text"),
                "description_edits": {
                    **EDITS,
                    "description": (
                        "Preferred for small changes such as ticking a "
                        "checkbox; `find` must occur exactly once"
                    ),
                },
            },
            ["issue_id"],
        ),
    },
    "manage_time_entry": {
        "description": (
            "Book time on an issue or project, or correct an existing entry.\n"
            "{activities}\n{time_fields}"
        ),
        "schema": _schema(
            {
                "action": _s(enum=["create", "update"], default="create"),
                "issue_id": _i("Or project_id"),
                "project_id": PROJECT,
                "hours": {
                    "type": ["number", "string"],
                    "description": 'Decimal hours, "1:30" or "90m"',
                },
                "activity": _s("Activity name"),
                "comments": _s(),
                "spent_on": _s("YYYY-MM-DD, default today"),
                "user": _s("Only to book for someone else"),
                "custom_fields": {
                    "type": "object",
                    "description": 'By name, e.g. {"Start Time": "09:00"}',
                },
                "time_entry_id": _i("For update"),
            }
        ),
    },
    "list_time_entries": {
        "description": "List booked time with the sum of the hours returned.",
        "schema": _schema(
            {
                "project_id": PROJECT,
                "issue_id": _i(),
                "user": _s('Full name, user id or "me"'),
                "from_date": _s("YYYY-MM-DD"),
                "to_date": _s("YYYY-MM-DD"),
                "limit": _i("Default and max 100"),
                "offset": _i(),
            }
        ),
    },
    "list_redmine_projects": {
        "description": "List active projects.",
        "schema": _schema({}),
    },
    "summarize_project_status": {
        "description": (
            "Exact issue counts of a project per status, open and closed, and "
            "the issues updated in the last `days`."
        ),
        "schema": _schema(
            {"project_id": PROJECT, "days": _i("Default 30")}, ["project_id"]
        ),
    },
    "list_project_members": {
        "description": "List a project's members and roles.",
        "schema": _schema({"project_id": PROJECT}, ["project_id"]),
    },
    "list_redmine_versions": {
        "description": "List a project's versions (milestones).",
        "schema": _schema({"project_id": PROJECT}, ["project_id"]),
    },
    "list_project_issue_custom_fields": {
        "description": "List a project's issue custom fields.",
        "schema": _schema({"project_id": PROJECT}, ["project_id"]),
    },
    "manage_issue_relation": {
        "description": "List, create or delete relations between issues.",
        "schema": _schema(
            {
                "action": _s(enum=["list", "create", "delete"]),
                "issue_id": _i(),
                "issue_to_id": _i("For create"),
                "relation_type": _s(
                    "For create",
                    enum=[
                        "relates",
                        "duplicates",
                        "duplicated",
                        "blocks",
                        "blocked",
                        "precedes",
                        "follows",
                        "copied_to",
                        "copied_from",
                    ],
                ),
                "relation_id": _i("For delete"),
            },
            ["action"],
        ),
    },
    "manage_issue_note": {
        "description": (
            "Edit an existing comment or make it private. To add a comment use "
            "update_redmine_issue."
        ),
        "schema": _schema(
            {
                "action": _s(enum=["edit", "set_private"]),
                "issue_id": _i(),
                "journal_id": _i("The comment's id"),
                "notes": _s("New full text"),
                "is_private": {"type": "boolean"},
            },
            ["action", "journal_id"],
        ),
    },
    "manage_redmine_wiki_page": {
        "description": "List, read, create, update, rename or delete wiki pages.",
        "schema": _schema(
            {
                "action": _s(
                    enum=["list", "get", "create", "update", "rename", "delete"]
                ),
                "project_id": PROJECT,
                "wiki_page_title": _s(),
                "text": _s("Full page text"),
                "text_edits": {
                    **EDITS,
                    "description": "For update: change parts of the page",
                },
                "comments": _s("Edit comment"),
                "parent_title": _s(),
                "new_title": _s("For rename"),
            },
            ["action", "project_id"],
        ),
    },
    "get_redmine_attachment": {
        "description": "Get a download link for an attachment.",
        "schema": _schema({"attachment_id": _i()}, ["attachment_id"]),
    },
}
