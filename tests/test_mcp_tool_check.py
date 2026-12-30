"""The judge of scripts/check_mcp_tool.py, the server list and the synthetic task. Nothing is started."""
import json
import shutil
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from dirhash import dirhash

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "runtime/mcp_tool")]
import check_mcp_tool as checker  # noqa: E402
import make_mcp_tool_task as maker  # noqa: E402
import servers_config  # noqa: E402

HASHES = {"a": "1"}


def write(folder, rows, parts=("local",), **changes):
    folder.mkdir()
    task = maker.make_task(folder / "task", [x[:2] for x in checker.IMAGES])
    run = {"run_id": folder.name, "parts": list(parts), "sources": HASHES,
           "started": "2026-01-01T00:00:00Z", "finished": "2026-01-01T00:10:00Z",
           "task": checker.task_hashes(task), "client": checker.client_version(), "sdk": version("mcp"), **changes}
    run["local"] = make_local(folder)
    for row in rows:
        if row["check"].startswith("catalogue."):
            row["tools"] = sorted(checker.TOOLS.get(row["check"].split(".")[1], ["sample"]))
    (folder / "run.json").write_text(json.dumps(run))
    write_rows(folder / "evidence.jsonl", rows)
    return folder


def write_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def rows(run="r1", checks=None):
    return [{"run_id": run, "check": c, "passed": True, "files": {}} for c in (checks or checker.LOCAL)]


def make_local(folder):
    local = folder / "local"
    local.mkdir()
    tools = {"plant": ["list_sensors", "read_sensor", "export_sensor", "change_setpoint"],
             "records": ["add_note", "get_notes", "file_digest"], "fault": ["slow"]}
    more = {"plant": ["read_sensor", "export_sensor"], "records": ["file_digest"] * 2 + ["add_notes", "get_notes"],
            "fault": ["slow"] * 3 + ["write_and_stop"], "brand_new": ["get_notes"]}
    for name in [*tools, *checker.BUILT_IN, "brand_new"]:
        events = []
        for client in ("mcp", "mcp-tool"):
            actions = [] if name == "brand_new" else [None, *tools.get(name, [])]
            if client == "mcp-tool":
                actions.extend(more.get(name, []))
            for tool in actions:
                event = {"trial_id": folder.name, "server": "records" if name == "brand_new" else name,
                         "client": client, "client_version": checker.client_version(), "request_id": str(len(events)),
                         "started_ns": 1, "kind": "call" if tool else "discovery"}
                if tool:
                    event["tool"] = tool
                if tool == "write_and_stop":
                    event["arguments"] = {"note_id": "lost"}
                events.append(event)
        write_rows(local / f"{name}_started.jsonl", events)
        write_rows(local / f"{name}.jsonl", [{**e, "ended_ns": 2, "outcome": "returned"}
                                            for e in reversed(events) if e.get("tool") != "write_and_stop"])
    write_rows(local / "notes.jsonl", [{"id": "a", "text": "Grüße\n\"x\""}] * 2 +
               [{"id": "lost", "text": "written before the server stopped"}])
    return checker.file_hashes(folder, local.glob("*.jsonl"))


def make_trial(folder, agent):
    option, reward = checker.AGENTS[agent]
    trial = folder / "jobs" / agent / f"task__{agent.title()}"
    (trial / "verifier").mkdir(parents=True)
    (trial / "verifier/reward.txt").write_text(str(reward))
    result = {"trial_name": trial.name, "config": {"agent": {"name": option}}, "task_id": {"path": str(folder / "task")},
              "agent_info": {"name": "mcp-tool-terminal-check" if agent == "terminal" else agent},
              "task_name": "task", "task_checksum": dirhash(folder / "task", "sha256"),
              "started_at": "2026-01-01T00:01:00Z", "finished_at": "2026-01-01T00:02:00Z",
              "verifier_environment_mode": "separate",
              "exception_info": None, "verifier_result": {"rewards": {"reward": float(reward)}}}
    (trial / "result.json").write_text(json.dumps(result))
    manifest = []
    for name in ("app/output", "state", "audit/plant", "audit/records"):
        (trial / "artifacts" / name).mkdir(parents=True)
        manifest.append({"destination": f"artifacts/{name}", "status": "ok", "type": "directory"})
    (trial / "artifacts/manifest.json").write_text(json.dumps(manifest))
    if agent != "nop":
        (trial / "artifacts/app/output/answer.txt").write_text("P1-MOTOR-TEMP\n")
        (trial / "artifacts/state/notes.jsonl").write_text('{"id":"inspection","text":"P1-MOTOR-TEMP"}\n')
        for server, tools in {"plant": ["list_sensors"] + ["read_sensor"] * 5,
                              "records": ["no_such_tool", "add_note"] if agent == "terminal" else ["add_note"]}.items():
            directory = trial / "artifacts/audit" / server
            events = [{"server": server, "trial_id": f"task__{agent}__env", "kind": "call", "tool": tool,
                       "request_id": str(i), "started_ns": i, "seq": i,
                       "client": "mcp-tool", "client_version": checker.client_version()} for i, tool in enumerate(tools)]
            if server == "plant":
                for event, sensor in zip(events[1:], sorted(checker.EXPECTED_SENSORS, reverse=True), strict=True):
                    event["arguments"] = {"sensor": sensor}
            write_rows(directory / "requests_started.jsonl", events)
            write_rows(directory / "requests.jsonl", [{**e, "ended_ns": e["started_ns"] + 1, "outcome": "returned",
                                                      "is_error": e["tool"] == "no_such_tool"} for e in events])
    if agent == "terminal":
        (trial / "agent").mkdir()
        (trial / "agent/terminal.txt").write_text("1001\nexit 1\nfinished-42\n")
    return trial


@pytest.fixture
def full_run(tmp_path):
    images = {name: {"id": "sha256:" + str(i) * 64, "layers": ["sha256:" + "a" * 64]}
              for i, (_, name, _) in enumerate(checker.IMAGES)}
    evidence = rows(checks=checker.LOCAL + checker.HARBOR)
    folder = write(tmp_path / "r1", evidence, ("local", "harbor"), images=images)
    (folder / "build.log").write_text("built\n")
    controls = {r["check"]: r for r in evidence}
    controls["harbor.images"].update(images=images, files=checker.file_hashes(folder, [folder / "build.log"]))
    run = json.loads((folder / "run.json").read_text())
    for agent in checker.AGENTS:
        trial = make_trial(folder, agent)
        result = checker.trial_checks(trial, agent, run)
        result["files"] = checker.file_hashes(folder, result["files"])
        controls[f"harbor.{agent}"].update(result)
    write_rows(folder / "evidence.jsonl", evidence)
    return folder


def test_local_run_is_only_partial_and_full_run_passes(tmp_path, full_run):
    assert checker.judge(write(tmp_path / "local", rows("local")), HASHES) == ("PARTIAL", [])
    assert checker.judge(full_run, HASHES) == ("PASSED", [])


@pytest.mark.parametrize("key", ["client", "sdk", "images", "task", "local"])
def test_metadata_must_be_present(full_run, key):
    path = full_run / "run.json"
    info = json.loads(path.read_text())
    del info[key]
    path.write_text(json.dumps(info))
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


@pytest.mark.parametrize("key", ["id", "layers", "mismatch"])
def test_image_identities_must_be_complete_and_unchanged(full_run, key):
    path = full_run / "run.json"
    info = json.loads(path.read_text())
    image = next(iter(info["images"].values()))
    if key == "mismatch":
        image["id"] = "sha256:" + "c" * 64
    else:
        del image[key]
        evidence = checker.evidence_rows(full_run)
        next(r for r in evidence if r["check"] == "harbor.images")["images"] = info["images"]
        write_rows(full_run / "evidence.jsonl", evidence)
    path.write_text(json.dumps(info))
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


@pytest.mark.parametrize("path", [
    "local", "local/notes.jsonl", "local/fault_started.jsonl", "local/brand_new.jsonl", "local/wo.jsonl",
    "task", "task/environment/mcp/servers.json", "task/task.toml", "build.log",
    "jobs/oracle/task__Oracle/artifacts/audit", "jobs/nop/task__Nop/artifacts/audit/records",
    "jobs/nop/task__Nop/artifacts/manifest.json", "jobs/oracle/task__Oracle/artifacts/audit/plant/requests_started.jsonl",
    "jobs/terminal/task__Terminal/artifacts/audit/records/requests.jsonl", "jobs/terminal/task__Terminal/agent/terminal.txt",
])
def test_required_files_and_directories_cannot_disappear(full_run, path):
    (full_run / path).rename(full_run / "held-aside")
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


def test_empty_catalogue_fails(full_run):
    evidence = checker.evidence_rows(full_run)
    next(r for r in evidence if r["check"] == "catalogue.wo")["tools"] = []
    write_rows(full_run / "evidence.jsonl", evidence)
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


@pytest.mark.parametrize("case", ["missing pair", "wrong run", "duplicate call", "missing log", "extra completion",
                                  "missing write", "extra write", "different text", "altered bytes"])
def test_local_evidence_is_checked_independently(full_run, case):
    local = full_run / "local"
    starts, ends, notes = [local / f for f in ("fault_started.jsonl", "fault.jsonl", "notes.jsonl")]
    def read(file):
        return [json.loads(line) for line in file.read_text().splitlines()]
    if case == "missing pair":
        write_rows(starts, read(starts)[:-2] + read(starts)[-1:])
        write_rows(ends, read(ends)[1:])
    elif case == "wrong run":
        for path in (starts, ends):
            write_rows(path, [{**e, "trial_id": "other"} for e in read(path)])
    elif case == "duplicate call":
        write_rows(starts, read(starts) + [{**read(starts)[-1], "request_id": "extra"}])
    elif case == "missing log":
        ends.unlink()
    elif case == "extra completion":
        write_rows(ends, read(ends) + [{**read(starts)[-1], "ended_ns": 2, "outcome": "returned"}])
    elif case == "missing write":
        write_rows(notes, read(notes)[:-1])
    elif case == "extra write":
        write_rows(notes, read(notes) + read(notes)[-1:])
    elif case == "different text":
        write_rows(notes, read(notes)[:-1] + [{"id": "lost", "text": "wrong"}])
    elif case == "altered bytes":
        ends.write_text(" " + ends.read_text())
    if case != "altered bytes":
        path = full_run / "run.json"
        info = json.loads(path.read_text())
        info["local"] = checker.file_hashes(full_run, local.glob("*.jsonl"))
        path.write_text(json.dumps(info))
    verdict, problems = checker.judge(full_run, HASHES)
    assert verdict == "FAILED" and any("invalid local evidence" in p for p in problems)


@pytest.mark.parametrize("change", ["remove_manifest", "remove_manifest_and_reward", "calls", "reward", "mixed_id", "omit_audit_hash"])
def test_judge_derives_required_files_and_diagnostics(full_run, change):
    evidence = checker.evidence_rows(full_run)
    oracle = next(r for r in evidence if r["check"] == "harbor.oracle")
    if change.startswith("remove_manifest"):
        del oracle["files"]
        if change.endswith("and_reward"):
            (checker.find_trial(full_run, "oracle") / "verifier/reward.txt").unlink()
    elif change == "omit_audit_hash":
        del oracle["files"]["jobs/oracle/task__Oracle/artifacts/audit/plant/requests_started.jsonl"]
    elif change == "mixed_id":
        oracle["run_id"] = "other"
    elif change == "calls":
        oracle["calls"]["plant"] = 9
    else:
        oracle["reward"] = 0
    write_rows(full_run / "evidence.jsonl", evidence)
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


@pytest.mark.parametrize("agent,path,old,new", [
    ("oracle", "artifacts/app/output/answer.txt", "P1-MOTOR-TEMP", "wrong"),
    ("oracle", "artifacts/state/notes.jsonl", "P1-MOTOR-TEMP", "wrong"),
    ("oracle", "verifier/reward.txt", "1", "0"),
    ("oracle", "result.json", '"reward": 1.0', '"reward": 0.0'),
    ("oracle", "result.json", "r1/task", "other/task"),
    ("oracle", "artifacts/audit/records/requests_started.jsonl", "mcp-tool", "other"),
    ("oracle", "artifacts/audit/plant/requests.jsonl", "mcp-tool", "other"),
    ("terminal", "artifacts/audit/records/requests.jsonl", "no_such_tool", "add_note"),
    ("terminal", "agent/terminal.txt", "exit 1", "exit 0"),
    ("nop", "artifacts/manifest.json", '"ok"', '"failed"'),
])
def test_rehashing_bad_evidence_does_not_restore_a_pass(full_run, agent, path, old, new):
    file = checker.find_trial(full_run, agent) / path
    assert old in file.read_text()
    file.write_text(file.read_text().replace(old, new))
    rehash(full_run, agent, [file])
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


def rehash(full_run, agent, files):
    evidence = checker.evidence_rows(full_run)
    control = next(r for r in evidence if r["check"] == f"harbor.{agent}")
    control["files"].update(checker.file_hashes(full_run, files))
    write_rows(full_run / "evidence.jsonl", evidence)


@pytest.mark.parametrize("key,value", [
    ("task_checksum", "0" * 64), ("task_name", "other"), ("agent_info", {"name": "nop"}),
    ("verifier_environment_mode", "shared"), ("finished_at", None), ("finished_at", "invalid"),
    ("started_at", "2026-01-01T00:03:00Z"), ("finished_at", "2026-01-01T00:11:00Z"),
])
def test_rehashed_trial_must_match_the_run(full_run, key, value):
    path = checker.find_trial(full_run, "terminal") / "result.json"
    result = json.loads(path.read_text())
    result[key] = value
    path.write_text(json.dumps(result))
    rehash(full_run, "terminal", [path])
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


@pytest.mark.parametrize("server,change", [
    ("plant", "wrong trial"), ("records", "wrong trial"), ("plant", "missing trial"),
    ("plant", "duplicate sensor"), ("plant", "unknown sensor"), ("plant", "missing sensor"),
])
def test_paired_rehashed_audit_logs_must_match_trial_and_sensor_set(full_run, server, change):
    directory = checker.find_trial(full_run, "terminal") / "artifacts/audit" / server
    files = list(directory.glob("requests*.jsonl"))
    for path in files:
        events = [json.loads(line) for line in path.read_text().splitlines()]
        if change == "wrong trial":
            for event in events:
                event["trial_id"] = "task__oracle__env"
        elif change == "missing trial":
            del events[0]["trial_id"]
        elif change == "duplicate sensor":
            for event in events[1:]:
                event["arguments"]["sensor"] = "P1-FLOW"
        elif change == "unknown sensor":
            events[1]["arguments"]["sensor"] = "P2-FLOW"
        else:
            del events[1]["arguments"]
        write_rows(path, events)
    rehash(full_run, "terminal", files)
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


def test_noop_requires_successfully_collected_empty_directories(full_run):
    path = checker.find_trial(full_run, "nop") / "artifacts/audit/plant/requests_started.jsonl"
    path.write_text('{"kind":"call"}\n')
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


def test_audit_reconciles_by_id_and_start_time(full_run):
    directory = checker.find_trial(full_run, "terminal") / "artifacts/audit/records"
    path = directory / "requests_started.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    write_rows(path, reversed(rows))
    calls, _ = checker.audit_calls(directory, "records", checker.client_version(), "task__terminal__env")
    assert calls == [("no_such_tool", True), ("add_note", False)]
    write_rows(path, rows[:1])
    with pytest.raises(AssertionError, match="unmatched"):
        checker.audit_calls(directory, "records", checker.client_version(), "task__terminal__env")
    write_rows(path, [*rows, rows[0]])
    with pytest.raises(AssertionError, match="duplicate"):
        checker.audit_calls(directory, "records", checker.client_version(), "task__terminal__env")


def test_configuration_bound_to_generated_task_even_if_rehashed(full_run):
    (full_run / "task/environment/mcp/servers.json").write_text("{}")
    path = full_run / "run.json"
    info = json.loads(path.read_text())
    info["task"] = checker.task_hashes(full_run / "task")
    path.write_text(json.dumps(info))
    assert checker.judge(full_run, HASHES)[0] == "FAILED"


def test_changed_catalogue_invalidates_schema_evidence(tmp_path, monkeypatch):
    hashes = checker.source_hashes()
    assert {f"src/servers/{name}/main.py" for name in checker.BUILT_IN} <= hashes.keys()
    assert {"src/servers/wo/models.py", "src/servers/iot/models.py", "src/couchdb/collections.json",
            ".dockerignore", "runtime/base/requirements.lock", "uv.lock"} <= hashes.keys()
    path = Path("src/servers/wo/main.py")
    copy = tmp_path / path
    copy.parent.mkdir(parents=True)
    shutil.copy(ROOT / path, copy)
    with monkeypatch.context() as patch:
        patch.setattr(checker, "ROOT", tmp_path)
        before = checker.source_hashes()
        copy.write_text(copy.read_text().replace("async def list_workorders(\n    site_id: Optional[str] = None,",
                                                 "async def list_workorders(\n    site_id: str,"))
        after = checker.source_hashes()
    folder = write(tmp_path / "r1", rows(), sources=before)
    assert checker.judge(folder, before) == ("PARTIAL", [])
    assert checker.judge(folder, after)[0] == "FAILED"


@pytest.mark.parametrize("change,said", [
    (lambda r: r.pop(), "missing"), (lambda r: r.append(dict(r[0])), "recorded 2 times"), (lambda r: r[3].update(passed=False), "failed"),
    (lambda r: r[3].update(passed="yes"), "failed"), (lambda r: r[5].update(run_id="r0"), "another run"), (lambda r: r.append({**r[0], "check": "new"}), "not in the list"),
    (lambda r: r[2].update(files={"gone.txt": "0"}), "missing or changed")])
def test_incomplete_or_mixed_evidence_fails(tmp_path, change, said):
    evidence = rows()
    change(evidence)
    verdict, problems = checker.judge(write(tmp_path / "r1", evidence), HASHES)
    assert verdict == "FAILED" and any(said in p for p in problems)


@pytest.mark.parametrize("changes,said", [({"sources": {"a": "2"}}, "stale"), ({"finished": None}, "did not finish"),
                                         ({"run_id": "r0"}, "another run"), ({"parts": ["harbor"]}, "unknown parts"),
                                         ({"client": "outdated"}, "client version"), ({"sdk": "unknown"}, "SDK version")])
def test_stale_or_unfinished_run_fails(tmp_path, changes, said):
    verdict, problems = checker.judge(write(tmp_path / "r1", rows(), **changes), HASHES)
    assert verdict == "FAILED" and any(said in p for p in problems)


def test_no_evidence_fails(tmp_path):
    assert checker.judge(tmp_path, HASHES)[0] == "FAILED"


def test_harbor_part_cannot_be_left_out_silently(tmp_path):
    verdict, problems = checker.judge(write(tmp_path / "r1", rows(), ("local", "harbor")), HASHES)
    assert verdict == "FAILED" and sum("missing" in p for p in problems) == len(checker.HARBOR)


def test_coverage_says_what_was_not_done():
    text = checker.coverage([{"check": "catalogue.wo", "passed": True, "tools": ["list_workorders"]}, {"check": "catalogue.plant", "passed": True, "tools": ["change_setpoint", "read_sensor"]},
                             {"check": "call.plant.change_setpoint", "passed": True}])
    assert "| wo | list_workorders | live | untested | untested | untested | untested |" in text
    assert "| plant | change_setpoint | live | untested | restricted | live | live |" in text
    assert "| plant | read_sensor | live | untested | untested | untested | untested |" in text and "| tsfm | all | skipped" in text


def task(folder, *servers):
    folder.mkdir()
    (folder / "task.toml").write_text("[environment]\n" + "".join("[[environment.mcp_servers]]\n" + "".join(f"{k} = {json.dumps(v)}\n" if not isinstance(v, dict) else f"{k} = {{A = \"b\"}}\n" for k, v in s.items()) for s in servers))
    return folder


GOOD = {"name": "a", "transport": "streamable-http", "url": "http://a:8000/mcp"}


def test_oracle_can_traverse_its_uploaded_directory_under_restrictive_umask(tmp_path):
    import os
    old = os.umask(0o077)
    try:
        directory = maker.make_task(tmp_path / "fixture") / "solution"
    finally:
        os.umask(old)
    assert directory.stat().st_mode & 0o007 == 0o001
    assert (directory / "solve.sh").stat().st_mode & 0o005 == 0o005
    assert directory.parent.stat().st_mode & 0o077 == 0


def test_server_list_follows_the_task(tmp_path):
    t = task(tmp_path / "t", GOOD, {**GOOD, "name": "b"})
    servers_config.write(t)
    servers_config.check(t)
    assert json.loads((t / "environment/mcp/servers.json").read_text())["mcpServers"] == {n: {"type": "streamable-http", "url": "http://a:8000/mcp"} for n in "ab"}
    (t / "task.toml").write_text((t / "task.toml").read_text().replace("a:8000", "c:8000"))
    with pytest.raises(SystemExit, match="differs"):
        servers_config.check(t)


@pytest.mark.parametrize("server,said", [({**GOOD, "transport": "sse"}, "not sse"), ({"name": "a", "url": "x"}, "not sse"), ({"name": "a", "transport": "stdio", "command": "x"}, "not stdio"),
                                         ({**GOOD, "headers": {"A": "b"}}, "headers"), ({"name": "a", "transport": "streamable-http"}, "url is missing")])
def test_unsupported_servers_are_named(tmp_path, server, said):
    with pytest.raises(SystemExit, match=said):
        servers_config.expected(task(tmp_path / "t", server))


def test_duplicate_server(tmp_path):
    with pytest.raises(SystemExit, match="declared twice"):
        servers_config.expected(task(tmp_path / "t", GOOD, GOOD))


def test_synthetic_task(tmp_path):
    t = maker.make_task(tmp_path / "t")
    servers_config.check(t)
    import fixture_server
    means = {s: sum(fixture_server.readings(s)) / fixture_server.COUNT for s in fixture_server.SENSORS}
    peaks = {s: max(fixture_server.readings(s)) for s in fixture_server.SENSORS}
    scope = {"__name__": "verify"}
    exec((t / "tests/verify.py").read_text(), scope)
    assert set(means) == checker.EXPECTED_SENSORS
    assert max(means, key=means.get) == checker.EXPECTED_SENSOR == scope["EXPECTED"] != max(peaks, key=peaks.get)
    (tmp_path / "app/output").mkdir(parents=True); (tmp_path / "state").mkdir()
    assert scope["reward"](tmp_path) == 0
    (tmp_path / "app/output/answer.txt").write_text(scope["EXPECTED"] + "\n")
    assert scope["reward"](tmp_path) == 0  # the note is missing
    (tmp_path / "state/notes.jsonl").write_text(json.dumps({"id": "inspection", "text": scope["EXPECTED"]}) + "\n")
    assert scope["reward"](tmp_path) == 1
    hidden = "".join(f.read_text() for f in (t / "environment").rglob("*") if f.is_file() and "server" not in f.parts) + (t / "instruction.md").read_text()
    assert scope["EXPECTED"] not in hidden
