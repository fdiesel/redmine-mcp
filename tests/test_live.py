"""Every offered tool against a real Redmine. Run through ``tests/run.sh``."""

import json
import os
import threading

import pytest
from fastmcp import Client

from redmine_mcp_compact import lookup
from redmine_mcp_compact.specs import SPECS

pytestmark = pytest.mark.skipif(
    "DEV_KEY" not in os.environ, reason="needs the Redmine from tests/run.sh"
)


class Redmine:
    def __init__(self, client):
        self.client = client

    async def raw(self, tool, **args):
        result = await self.client.call_tool(tool, args, raise_on_error=False)
        return result.is_error, json.loads(result.content[0].text)

    async def ok(self, tool, **args):
        failed, answer = await self.raw(tool, **args)
        assert not failed, answer
        return answer

    async def refused(self, tool, **args):
        failed, answer = await self.raw(tool, **args)
        assert failed, answer
        return answer["error"]


@pytest.fixture
async def redmine(monkeypatch):
    # Every test starts like a freshly started server.
    monkeypatch.setattr(lookup, "_vocab", {})
    from redmine_mcp_server import main  # noqa: F401
    from redmine_mcp_server.server import mcp

    async with Client(mcp) as client:
        yield Redmine(client)


def use_account(monkeypatch, key):
    from redmine_mcp_server import _client

    monkeypatch.setattr(_client, "REDMINE_API_KEY", os.environ[key])
    monkeypatch.setattr(_client, "_legacy_client", None)
    monkeypatch.setattr(_client, "_legacy_client_local", threading.local())


@pytest.fixture
def as_bot(monkeypatch):
    """The shared account: few permissions, acting for the person DEV_ID."""
    use_account(monkeypatch, "BOT_KEY")
    monkeypatch.setenv("REDMINE_ME_USER_ID", os.environ["DEV_ID"])


async def new_issue(redmine, **fields):
    created = await redmine.ok(
        "create_redmine_issue", project_id="demo", subject="Fresh issue", **fields
    )
    return created["created"]["id"]


async def test_tool_list_is_small_and_names_the_vocabulary(redmine):
    tools = {t.name: t for t in await redmine.client.list_tools()}
    assert set(tools) == set(SPECS)
    size = sum(
        len(json.dumps([t.name, t.description, t.input_schema])) for t in tools.values()
    )
    assert size < 14000
    update = tools["update_redmine_issue"].description
    assert "open: New, In Progress, In Review; closed: Complete, Confirmed" in update
    assert "Development, Consulting" in tools["manage_time_entry"].description


async def test_default_list_says_closed_issues_are_hidden(redmine):
    answer = await redmine.ok("list_redmine_issues", project_id="demo")
    assert answer["showing"] == "open issues only"
    assert answer["closed_not_shown"] >= 20
    assert all(i["is_closed"] is False for i in answer["issues"])
    assert "description" not in answer["issues"][0]


@pytest.mark.parametrize(
    "args",
    [
        {"status": "Complete"},
        {"status": "complete"},
        {"status_id": 3},
        {"status_name": "Complete"},
        {"filters": {"status": "Complete"}},
        {"filters": {"filters": {"status_id": "3"}}},
        {"filters": '{"status": "Complete"}'},
    ],
)
async def test_every_spelling_of_a_status_filter_filters(redmine, args):
    answer = await redmine.ok("list_redmine_issues", **args)
    assert answer["issues"]
    assert {i["status"] for i in answer["issues"]} == {"Complete"}
    assert all(i["is_closed"] for i in answer["issues"])


async def test_filters_that_mean_nothing_are_refused(redmine):
    assert "Valid: New" in await redmine.refused("list_redmine_issues", status="Done")
    assert "foo" in await redmine.refused("list_redmine_issues", foo=1)
    assert "demo" in await redmine.refused("list_redmine_issues", project_id="x")


async def test_paging_and_other_filters(redmine):
    first = await redmine.ok("list_redmine_issues", status="all", limit=10)
    second = await redmine.ok(
        "list_redmine_issues", status="all", limit=10, offset=first["next_offset"]
    )
    assert not {i["id"] for i in first["issues"]} & {i["id"] for i in second["issues"]}
    tasks = await redmine.ok("list_redmine_issues", tracker="Task", assigned_to="me")
    assert {i["tracker"] for i in tasks["issues"]} == {"Task"}
    nobody = await redmine.ok("list_redmine_issues", assigned_to="none", status="all")
    assert all("assigned_to" not in i for i in nobody["issues"])


async def test_summary_counts_closed_issues(redmine):
    answer = await redmine.ok("summarize_project_status", project_id="demo")
    assert answer["closed"] >= 20
    assert answer["total"] == answer["open"] + answer["closed"]
    everything = await redmine.ok(
        "list_redmine_issues", project_id="demo", status="all"
    )
    assert answer["total"] == everything["total"]


async def test_create_update_and_history(redmine):
    issue = await new_issue(
        redmine,
        description="- [ ] one\n- [ ] two",
        tracker="Task",
        priority="High",
        assigned_to="Test Dev",
        custom_fields={"Reported date": "2026-01-02"},
    )
    await redmine.ok(
        "update_redmine_issue",
        issue_id=issue,
        fields={"status_name": "in progress", "notes": "started"},
    )
    answer = await redmine.ok(
        "update_redmine_issue",
        issue_id=issue,
        status="Complete",
        notes="finished",
        description_edits=[{"find": "[ ] one", "replace": "[x] one"}],
    )
    assert answer["updated"]["is_closed"] is True
    assert "not_applied" not in answer

    read = await redmine.ok("get_redmine_issue", issue_id=issue, comment_limit=1)
    assert (read["status"], read["is_closed"]) == ("Complete", True)
    assert (read["tracker"], read["priority"]) == ("Task", "High")
    assert "[x] one" in read["description"] and "[ ] two" in read["description"]
    assert read["custom_fields"] == {"Reported date": "2026-01-02"}
    assert [(h["from"], h["to"]) for h in read["status_history"]] == [
        ("New", "In Progress"),
        ("In Progress", "Complete"),
    ]
    assert read["comments_total"] == 2
    assert len(read["comments"]) == 1 and "finished" in read["comments"][0]["text"]
    none = await redmine.ok("get_redmine_issue", issue_id=issue, comment_limit=0)
    assert "comments" not in none


async def test_refused_transition_is_reported_and_the_comment_kept(redmine):
    issue = await new_issue(redmine)
    answer = await redmine.ok(
        "update_redmine_issue", issue_id=issue, status="Confirmed", notes="kept"
    )
    assert answer["not_applied"] == ["status"]
    assert "Confirmed" not in answer["allowed_statuses"]
    assert "Complete" in answer["allowed_statuses"]
    read = await redmine.ok("get_redmine_issue", issue_id=issue)
    assert read["status"] == "New" and read["comments_total"] == 1


async def test_bad_updates_change_nothing(redmine):
    issue = await new_issue(redmine)
    for fields in (
        {"status": "Done"},
        {"assigned_to": "Nobody"},
        {"status": "Complete", "status_id": 1},
        {"custom_fields": {"Reported dat": "2026-01-01"}},
        {},
    ):
        await redmine.refused("update_redmine_issue", issue_id=issue, **fields)
    read = await redmine.ok("get_redmine_issue", issue_id=issue)
    assert read["status"] == "New" and read["comments_total"] == 0


async def test_time_is_booked_corrected_and_summed(redmine):
    issue = await new_issue(redmine)
    booked = await redmine.ok(
        "manage_time_entry",
        issue_id=issue,
        hours="1:30",
        activity="development",
        comments="work",
        spent_on="2026-01-05",
    )
    entry = booked["booked"]
    assert (entry["hours"], entry["activity"]) == (1.5, "Development")
    assert (entry["issue"], entry["spent_on"]) == (issue, "2026-01-05")
    await redmine.ok(
        "manage_time_entry",
        action="update",
        time_entry_id=entry["id"],
        hours=2,
        activity="Consulting",
    )
    listed = await redmine.ok("list_time_entries", issue_id=issue, user="me")
    assert listed["hours_sum"] == 2 and listed["count"] == 1
    assert listed["entries"][0]["activity"] == "Consulting"


async def test_time_that_cannot_be_booked_says_why(redmine):
    issue = await new_issue(redmine)
    error = await redmine.refused("manage_time_entry", issue_id=issue, hours=1)
    assert "Development, Consulting" in error
    error = await redmine.refused(
        "manage_time_entry", project_id="bare", hours=1, activity="Consulting"
    )
    assert "Time tracking" in error
    assert (await redmine.ok("list_time_entries", issue_id=issue))["count"] == 0


async def test_shared_account_acts_for_the_person(redmine, as_bot):
    mine = await redmine.ok("list_redmine_issues", assigned_to="me", status="all")
    assert mine["total"] >= 30
    issue = mine["issues"][0]["id"]
    error = await redmine.refused(
        "manage_time_entry", issue_id=issue, hours=1, activity="Consulting"
    )
    assert "Log spent time for other users" in error
    error = await redmine.refused(
        "manage_redmine_wiki_page", action="list", project_id="demo"
    )
    assert "View wiki" in error


async def test_search(redmine):
    answer = await redmine.ok("search_redmine_issues", query="Seed", project_id="demo")
    assert answer["count"] == 25 and "more" in answer
    assert {"status", "is_closed"} <= set(answer["issues"][0])


async def test_wiki(redmine):
    page = {"project_id": "Demo Project", "wiki_page_title": "Guide"}
    wiki = "manage_redmine_wiki_page"
    await redmine.ok(wiki, action="create", text="# Hello", **page)
    edits = [{"find": "Hello", "replace": "Goodbye"}]
    await redmine.ok(wiki, action="update", text_edits=edits, **page)
    read = await redmine.ok(wiki, action="get", **page)
    assert "# Goodbye" in read["text"]
    listed = await redmine.ok(wiki, action="list", project_id="demo")
    assert [p["title"] for p in listed] == ["Guide"]
    await redmine.ok(wiki, action="delete", **page)


async def test_relations_and_notes(redmine):
    one, two = await new_issue(redmine), await new_issue(redmine)
    relation = await redmine.ok(
        "manage_issue_relation",
        action="create",
        issue_id=one,
        issue_to_id=two,
        relation_type="blocks",
    )
    read = await redmine.ok("get_redmine_issue", issue_id=one, include_relations=True)
    assert read["relations"][0]["relation_type"] == "blocks"
    await redmine.ok(
        "manage_issue_relation", action="delete", relation_id=relation["id"]
    )
    await redmine.ok("update_redmine_issue", issue_id=one, notes="tpyo")
    read = await redmine.ok("get_redmine_issue", issue_id=one)
    await redmine.ok(
        "manage_issue_note",
        action="edit",
        issue_id=one,
        journal_id=read["comments"][0]["id"],
        notes="typo",
    )
    read = await redmine.ok("get_redmine_issue", issue_id=one)
    assert "typo" in read["comments"][0]["text"]


async def test_attachment(redmine):
    issue = await new_issue(
        redmine, uploads=[{"filename": "a.txt", "content_base64": "aGFsbG8="}]
    )
    read = await redmine.ok("get_redmine_issue", issue_id=issue)
    assert read["attachments"][0]["filename"] == "a.txt"
    answer = await redmine.ok(
        "get_redmine_attachment", attachment_id=read["attachments"][0]["id"]
    )
    assert answer["filename"] == "a.txt"


async def test_project_lookups(redmine):
    projects = await redmine.ok("list_redmine_projects")
    assert {p["identifier"] for p in projects} == {"demo", "bare"}
    members = await redmine.ok("list_project_members", project_id="demo")
    assert {m["user"]["name"] for m in members} == {
        "Test Dev",
        "Shared Bot",
        "Own Helper",
    }
    fields = await redmine.ok("list_project_issue_custom_fields", project_id="demo")
    assert [f["name"] for f in fields] == ["Reported date", "Internal"]
    assert await redmine.ok("list_redmine_versions", project_id="demo") == []


async def test_listing_tools_survives_an_unreachable_redmine(redmine, monkeypatch):
    def down():
        raise ConnectionError("down")

    monkeypatch.setattr(lookup, "refresh", down)
    assert len(await redmine.client.list_tools()) == len(SPECS)


async def test_account_that_may_only_edit_its_own_issues(redmine, monkeypatch):
    foreign = await new_issue(redmine)
    use_account(monkeypatch, "HELPER_KEY")
    answer = await redmine.ok(
        "update_redmine_issue", issue_id=foreign, status="Complete", notes="kept"
    )
    assert answer["not_applied"] == ["status"] and answer["comment_added"]
    # "Complete" is allowed by the workflow, so naming it would invite a retry.
    assert "allowed_statuses" not in answer and "Edit issues" in answer["hint"]

    own = await new_issue(redmine)
    answer = await redmine.ok("update_redmine_issue", issue_id=own, status="Complete")
    assert answer["updated"]["is_closed"] is True

    booked = await redmine.ok(
        "manage_time_entry",
        action="create",
        issue_id=foreign,
        hours="0,5",
        activity="Development",
    )
    assert booked["booked"]["user"] == "Own Helper"


async def test_a_key_redmine_rejects_is_named_and_not_an_empty_result(
    redmine, monkeypatch
):
    monkeypatch.setenv("WRONG_KEY", "0" * 40)
    use_account(monkeypatch, "WRONG_KEY")
    for tool, args in (
        ("list_redmine_issues", {"assigned_to": "me"}),
        ("list_redmine_issues", {"project_id": "demo"}),
        ("list_redmine_projects", {}),
    ):
        assert "REDMINE_API_KEY" in await redmine.refused(tool, **args)


async def test_fields_the_tracker_does_not_use_are_reported(redmine):
    sent = {"priority": "High", "description": "lost", "due_date": "2030-01-31"}
    created = await redmine.ok(
        "create_redmine_issue", project_id="demo", subject="b", tracker="Bug", **sent
    )
    assert set(created["not_applied"]) == set(sent)
    answer = await redmine.ok(
        "update_redmine_issue", issue_id=created["created"]["id"], **sent
    )
    assert set(answer["not_applied"]) == set(sent)
    assert "switched off" in answer["hint"]

    kept = await redmine.ok(
        "create_redmine_issue",
        project_id="demo",
        subject="t",
        tracker="Task",
        assigned_to="Test Dev",
        parent_issue_id=created["created"]["id"],
        estimated_hours=1.5,
        done_ratio=20,
        **sent,
    )
    assert "not_applied" not in kept, kept["not_applied"]


async def book(redmine, **args):
    issue = args.pop("issue", None) or await new_issue(redmine)
    return await redmine.ok(
        "manage_time_entry", issue_id=issue, hours=1, activity="Consulting", **args
    )


async def test_time_custom_fields_are_written_read_and_kept(redmine):
    tools = {t.name: t for t in await redmine.client.list_tools()}
    line = tools["manage_time_entry"].description.splitlines()[-1]
    assert "Start Time" in line and "Kind" in line and "Billable" in line

    booked = await book(
        redmine, custom_fields={"start time": "09:00", "Kind": "Remote", "Billable": False}
    )
    assert "not_applied" not in booked, booked
    entry = booked["booked"]
    want = {"Start Time": "09:00", "Kind": "Remote", "Billable": "0", "Invoiced": "0"}
    assert entry["custom_fields"] == want

    changed = await redmine.ok(
        "manage_time_entry",
        action="update",
        time_entry_id=entry["id"],
        custom_fields={"Start Time": "10:30"},
    )
    assert changed["updated"]["custom_fields"] == {**want, "Start Time": "10:30"}
    await redmine.ok(
        "manage_time_entry", action="update", time_entry_id=entry["id"], comments="c"
    )
    listed = await redmine.ok("list_time_entries", issue_id=entry["issue"])
    assert listed["entries"][0]["custom_fields"] == {**want, "Start Time": "10:30"}


async def test_wrong_time_custom_fields_book_nothing(redmine):
    issue = await new_issue(redmine)
    call = {"issue_id": issue, "hours": 1, "activity": "Consulting"}
    for custom, said in (
        ({"Startzeit": "09:00"}, "Start Time (cf_"),
        ({"cf_999": "x"}, "Start Time (cf_"),
        ({"Kind": "Elsewhere"}, "Kind is not included in the list"),
    ):
        error = await redmine.refused("manage_time_entry", **call, custom_fields=custom)
        assert said in error, error
    error = await redmine.refused("manage_time_entry", **call, custom_fields="nonsense")
    assert "custom_fields" in error
    assert (await redmine.ok("list_time_entries", issue_id=issue))["count"] == 0


async def test_hidden_time_custom_fields_are_named_not_dropped(redmine, monkeypatch):
    use_account(monkeypatch, "HELPER_KEY")
    issue = (await redmine.ok("list_redmine_issues", limit=1))["issues"][0]["id"]
    call = {"issue_id": issue, "hours": 1, "activity": "Consulting"}
    error = await redmine.refused(
        "manage_time_entry", **call, custom_fields={"Billable": "0"}
    )
    assert "Valid: Start Time" in error and "Administration" in error
    booked = await redmine.ok(
        "manage_time_entry", **call, custom_fields={"Start Time": "08:00"}
    )
    assert booked["booked"]["custom_fields"] == {"Start Time": "08:00"}

    # Names that cannot be checked beforehand are checked in the answer.
    monkeypatch.setattr(lookup, "time_fields", lambda project_id=None: None)
    error = await redmine.refused("manage_time_entry", **call, custom_fields={"X": "1"})
    assert "cf_8" in error
    booked = await redmine.ok(
        "manage_time_entry", **call, custom_fields={"cf_2": "0", "cf_4": "08:00"}
    )
    assert booked["not_applied"] == ["2"], booked
    assert "do not book it again" in booked["hint"]


async def test_read_only_mode_books_nothing(redmine, monkeypatch):
    issue = await new_issue(redmine)
    monkeypatch.setenv("REDMINE_MCP_READ_ONLY", "true")
    await redmine.refused(
        "manage_time_entry", issue_id=issue, hours=1, activity="Consulting"
    )
    monkeypatch.delenv("REDMINE_MCP_READ_ONLY")
    assert (await redmine.ok("list_time_entries", issue_id=issue))["count"] == 0


async def test_issue_custom_fields_are_written_or_named(redmine, monkeypatch):
    sent = {"Internal": "x", "Reported date": "2026-01-31"}
    created = await redmine.ok(
        "create_redmine_issue", project_id="demo", subject="cf", custom_fields=sent
    )
    issue = created["created"]["id"]
    assert (await redmine.ok("get_redmine_issue", issue_id=issue))["custom_fields"] == sent

    use_account(monkeypatch, "HELPER_KEY")
    for tool, args in (
        ("create_redmine_issue", {"project_id": "demo", "subject": "cf"}),
        ("update_redmine_issue", {"issue_id": issue}),
    ):
        answer = await redmine.ok(tool, **args, custom_fields=sent)
        assert "Internal" in answer["not_applied"]
