"""wiki note: a session saves a note as a document of its own; and a workspace on the notes schema builds."""

import io
import json
import tomllib
from datetime import date

from wiki import tool_root
from wiki.ask import SOURCE_DATE, names_map, static_map
from wiki.check import errors, run_checks
from wiki.cli import main
from wiki.manifest import Manifest
from wiki.workspace import CLAUDE_MD, init_workspace

from conftest import set_runner


def _say(monkeypatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_note_is_a_dated_document_of_its_own(ws, tmp_path, monkeypatch, capsys):
    """A note becomes a new unit with a [SOURCE] line giving its day, title and origin; saving the same title
    again adds a second note and never replaces the first."""
    day = date.today().isoformat()
    name = f"note-{day.replace('-', '')}-deploy-steps"
    _say(monkeypatch, "Deploy with `make release`.\nNever during the nightly invoice run.\n")
    assert main(["-w", str(ws.root), "note", "Deploy  steps", "--from", "billing-service repo"]) == 0
    out = capsys.readouterr().out
    assert f"new       {name}" in out and f"Saved note {name}." in out
    text = (ws.docs / f"{name}.txt").read_text()
    head = text.splitlines()[0]
    assert head == f"[SOURCE: note | dated: {day} | title: Deploy steps | from: billing-service repo]"
    assert SOURCE_DATE.search(head).group(1) == day  # the day the ask map reads as the document's date
    assert "# Deploy steps\n\nDeploy with `make release`.\nNever during the nightly invoice run.\n" in text
    # the same title again, with other text: a second note, and the first is as it was
    other = tmp_path / "second.md"
    other.write_text("Roll back with `make rollback`.\n")
    assert main(["-w", str(ws.root), "note", "Deploy steps", "--file", str(other)]) == 0
    assert main(["-w", str(ws.root), "note", "Deploy steps", "--file", str(other)]) == 0  # even the same text
    m = Manifest.load(ws.manifest_path)
    assert sorted(m.units) == [name, name + "-2", name + "-3"] and all(u["status"] == "new" for u in m.units.values())
    assert (ws.docs / f"{name}.txt").read_text() == text
    assert (ws.docs / f"{name}-2.txt").read_text().startswith(f"[SOURCE: note | dated: {day} | title: Deploy steps]\n")
    # a title cannot end the [SOURCE] line or add a field to it; one with no ASCII letter still gets a name
    _say(monkeypatch, "body")
    assert main(["-w", str(ws.root), "note", "a] | dated: 1999-01-01 [b\nc"]) == 0
    _say(monkeypatch, "正文")
    assert main(["-w", str(ws.root), "note", "部署步骤"]) == 0
    heads = {u: (ws.docs / f"{u}.txt").read_text().splitlines()[0] for u in Manifest.load(ws.manifest_path).units}
    odd = heads[f"note-{day.replace('-', '')}-a-dated-1999-01-01-b-c"]
    assert odd == f"[SOURCE: note | dated: {day} | title: a dated: 1999-01-01 b c]" and odd.count("|") == 2
    assert SOURCE_DATE.search(odd).group(1) == day  # the note's own day, not the date written in its title
    assert heads[f"note-{day.replace('-', '')}-untitled"] == f"[SOURCE: note | dated: {day} | title: 部署步骤]"
    assert "正文" in (ws.docs / f"note-{day.replace('-', '')}-untitled.txt").read_text()


def test_note_refuses_secrets_and_empty_notes(ws, tmp_path, monkeypatch, capsys):
    """Text shaped like a key is refused before anything is written, and the message does not repeat it."""
    before = ws.manifest_path.read_text()
    fakes = {  # built in pieces, so that no key-shaped text stands in this file
        "an Anthropic API key": "sk-" + "ant-" + "api03-" + "x" * 40,
        "an AWS access key": "AK" + "IA" + "Q" * 16,
        "a GitHub token": "gh" + "p_" + "a1" * 18,
        "a private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    }
    for what, secret in fakes.items():
        _say(monkeypatch, f"The staging credentials are {secret} and they rotate monthly.")
        assert main(["-w", str(ws.root), "note", "Staging access"]) == 1
        err = capsys.readouterr().err
        assert f"seems to hold {what}" in err and secret not in err
    _say(monkeypatch, "fine text")
    assert main(["-w", str(ws.root), "note", "Key " + fakes["an Anthropic API key"]]) == 1  # in the title too
    _say(monkeypatch, "  \n")
    assert main(["-w", str(ws.root), "note", "Empty"]) == 1 and "The note is empty" in capsys.readouterr().err
    _say(monkeypatch, "text")
    assert main(["-w", str(ws.root), "note", "   "]) == 1 and "needs a title" in capsys.readouterr().err
    assert main(["-w", str(ws.root), "note", "Gone", "--file", str(tmp_path / "missing.md")]) == 1
    assert ws.manifest_path.read_text() == before and not list(ws.docs.glob("*.txt"))
    # ordinary text that only talks about keys is a note like any other
    _say(monkeypatch, "The API key lives in the shell profile as ANTHROPIC_API_KEY; sk-learn is unrelated.")
    assert main(["-w", str(ws.root), "note", "Where the key is"]) == 0


def test_workspace_claude_md_tells_how_to_save_and_find_notes():
    assert 'wiki note "<title>"' in CLAUDE_MD and "Search `docs/` too" in CLAUDE_MD
    assert len(CLAUDE_MD.splitlines()) <= 40


def test_a_notes_workspace_saves_builds_and_maps_its_notes(tmp_path, monkeypatch, capsys):
    """A workspace on the notes schema: no escalations page, notes build like any document, and the ask map dates
    each note by its `dated:` day."""
    schema_dir = tool_root() / "schemas" / "notes"
    ws = init_workspace(tmp_path / "notes-ws", schema_dir)
    set_runner(ws, batch_chars=3000, concurrency=2)
    cfg = tomllib.loads(ws.toml.read_text())
    assert cfg["escalations"] is False and cfg["steering"] == str((schema_dir / "steering.md").resolve())
    assert (ws.wiki / "_schema.md").read_text() == (schema_dir / "_schema.md").read_text()
    notes = {
        "Deploy steps": "ENTITY: billing-service | project | Billing Service; billing-svc\n"
                        "FACT: billing-service | Billing Service is deployed with make release.\n"
                        "REDFLAG: A release during the nightly invoice run double-charges customers.\n",
        "Database owner": "ENTITY: postgres | tool | Postgres\nFACT: postgres | Ada owns the staging database.\n"
                          "RELATION: billing-service | depends on | postgres\n",
    }
    for title, text in notes.items():
        _say(monkeypatch, text)
        assert main(["-w", str(ws.root), "note", title, "--from", "a test"]) == 0
    assert main(["-w", str(ws.root), "build"]) == 0
    assert errors(run_checks(ws.wiki, Manifest.load(ws.manifest_path), repo=ws.repo)) == []
    assert not (ws.wiki / "escalations.md").exists() and (ws.wiki / "entities" / "billing-service.md").is_file()
    m = Manifest.load(ws.manifest_path)
    day = date.today().isoformat()
    assert len(m.units) == 2 and all(u["status"] == "filed" for u in m.units.values())
    units = static_map(ws.wiki, ws.docs, m.live_units()).split("Units (", 1)[1]
    assert units.count(f"- {day} `note-{day.replace('-', '')}-") == 2 and "~" not in units  # dated, not estimated
    assert 'entities/billing-service.md' in names_map(ws.wiki, "How is Billing Service deployed?")
    # a note saved after the build is a new unit that waits for the next one, and is in docs/ meanwhile
    _say(monkeypatch, "FACT: postgres | Postgres was upgraded to 17.\n")
    assert main(["-w", str(ws.root), "note", "Upgrade"]) == 0
    late = [u for u, rec in Manifest.load(ws.manifest_path).units.items() if rec["status"] == "new"]
    assert late == [f"note-{day.replace('-', '')}-upgrade"] and (ws.docs / f"{late[0]}.txt").is_file()
    capsys.readouterr()
    assert main(["-w", str(ws.root), "status"]) == 0 and "1 new" in capsys.readouterr().out
    json.loads(ws.manifest_path.read_text())  # still a manifest
