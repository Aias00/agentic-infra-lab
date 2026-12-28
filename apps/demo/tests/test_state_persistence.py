import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from ail_demo.config import Settings
from ail_demo.state import State


def settings(tmp_path):
    return dataclasses.replace(Settings(), data_dir=tmp_path)


def statements(state):
    recorded = []
    state._database.set_trace_callback(recorded.append)
    return recorded


def writes(recorded):
    return [sql for sql in recorded if sql.startswith(("INSERT", "UPDATE", "DELETE"))]


def test_completed_job_and_input_survive_state_restart_without_loading_photos(tmp_path, monkeypatch):
    conf = settings(tmp_path)
    first = State(conf)
    job = first.submit("edit the photo", "space", b"input-bytes", origin="page")
    job.status = "done"
    job.stage = "collect"
    job.timings = {"sandbox": 100, "agent": 200, "collect": 10, "picture": 300}
    job.backend = "gateway"
    job.backend_real = True
    job.finished_by = "agent"
    first.publish()

    read_bytes = Path.read_bytes
    reads = []

    def observe(path):
        reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", observe)
    second = State(conf)
    loaded = second.jobs[job.id]
    assert reads == []
    assert loaded.status == "done"
    assert loaded.finished_by == "agent"
    assert loaded.photo == b""
    assert second.input_photo(job.id) == b"input-bytes"
    assert reads == [tmp_path / "jobs" / job.id / "input.jpg"]
    assert loaded.photo == b""
    assert second.snapshot()["job"]["id"] == job.id


def test_running_job_is_marked_interrupted_after_restart(tmp_path):
    conf = settings(tmp_path)
    first = State(conf)
    job = first.submit("edit the photo", "space", b"input-bytes")
    job.status = "running"
    job.stage = "agent"
    job.started_ns = 1_000_000
    job.spans = [{"id": "finished-tool", "name": "normalize", "start_ns": 1_000_000, "end_ns": 1_500_000}]
    first.publish()

    second = State(conf)
    loaded = second.jobs[job.id]
    assert loaded.status == "failed"
    assert loaded.error == "application restarted before the job completed"
    assert loaded.ended_ns >= job.started_ns
    assert loaded.photo == b""
    assert loaded.spans == job.spans
    assert not second.waiting()
    assert second.queue.empty()
    third = State(conf)
    assert third.jobs[job.id].ended_ns == loaded.ended_ns


def test_completed_spans_and_end_time_survive_restart(tmp_path):
    conf = settings(tmp_path)
    first = State(conf)
    job = first.submit("edit", None, b"photo")
    job.status = "done"
    job.timings["picture"] = 1
    job.started_ns = 10_000_000
    job.spans = [{"id": "tool", "name": "normalize", "start_ns": job.started_ns, "end_ns": 11_000_000},
                 {"id": job.span_id, "name": "demo app: job", "start_ns": job.started_ns, "end_ns": 15_000_000}]
    first.publish()

    loaded = State(conf).jobs[job.id]
    assert loaded.spans == job.spans
    assert loaded.ended_ns == 15_000_000
    assert loaded.spans_sent == len(loaded.spans)
    assert loaded.open_spans == {}


def test_publish_skips_unchanged_jobs_and_commits_changed_jobs_together(tmp_path):
    state = State(settings(tmp_path))
    first = state.submit("first", None, b"one")
    second = state.submit("second", None, b"two")
    log = statements(state)
    state.publish()
    state.publish()
    assert writes(log) == []
    assert "COMMIT" not in log

    first.status = "done"
    first.timings["picture"] = 1
    second.status = "failed"
    log.clear()
    state.publish()
    assert len(writes(log)) == 2
    assert log.count("COMMIT") == 1

    log.clear()
    first.steps.append({"tool": "normalize", "returned": 3})
    state.publish()
    assert len(writes(log)) == 1
    assert second.id not in writes(log)[0]
    assert log.count("COMMIT") == 1
    log.clear()
    state.publish()
    assert writes(log) == []


def test_root_span_added_after_picture_is_saved(tmp_path):
    state = State(settings(tmp_path))
    job = state.submit("first", None, b"one")
    job.status = "done"
    job.timings["picture"] = 1
    job.started_ns = 1_000_000
    state.publish()
    assert job.ended_ns == 0
    job.spans.append({"id": job.span_id, "name": "demo app: job", "start_ns": job.started_ns, "end_ns": 3_000_000})
    state.publish()
    loaded = State(state.settings).jobs[job.id]
    assert loaded.ended_ns == 3_000_000
    assert loaded.spans == job.spans


def test_publish_rolls_back_batch_and_retries_all_changes(tmp_path):
    state = State(settings(tmp_path))
    first = state.submit("first", None, b"one")
    second = state.submit("second", None, b"two")
    first.status = second.status = "done"
    first.timings["picture"] = second.timings["picture"] = 1
    state._database.execute(
        "CREATE TRIGGER reject_second BEFORE UPDATE ON jobs WHEN NEW.id = "
        f"'{second.id}' BEGIN SELECT RAISE(FAIL, 'save failed'); END"
    )
    state._database.commit()
    with pytest.raises(sqlite3.IntegrityError, match="save failed"):
        state.publish()
    stored = [json.loads(row[0])["status"] for row in state._database.execute("SELECT payload FROM jobs")]
    assert stored == ["queued", "queued"]
    state._database.execute("DROP TRIGGER reject_second")
    state._database.commit()
    state.publish()
    assert {job.status for job in State(state.settings).jobs.values()} == {"done"}


def test_legacy_payload_without_spans_loads_without_rewriting_history(tmp_path):
    state = State(settings(tmp_path))
    job = state.submit("first", None, b"one")
    legacy = job.persisted()
    legacy.pop("spans", None)
    legacy.pop("ended_ns", None)
    legacy["status"] = "done"
    legacy["timings"]["picture"] = 1
    state._database.execute("UPDATE jobs SET payload = ? WHERE id = ?", (json.dumps(legacy), job.id))
    state._database.commit()
    restored = State(state.settings)
    loaded = restored.jobs[job.id]
    assert loaded.status == "done"
    assert loaded.spans == []
    assert loaded.ended_ns == 0
    assert restored.input_photo(job.id) == b"one"
    log = statements(restored)
    restored.publish()
    assert writes(log) == []


def test_clear_jobs_removes_selected_files_and_metadata_across_restart(tmp_path):
    state = State(settings(tmp_path))
    first = state.submit("first", None, b"one")
    second = state.submit("second", None, b"two")
    first.status = "done"
    first.timings["picture"] = 1
    second.status = "failed"
    state.publish()
    images = tmp_path / "images"
    images.mkdir()
    for name in (f"{first.id}.jpg", f"{first.id}-source.jpg", f"{second.id}.jpg"):
        (images / name).write_bytes(b"image")
    state.clear_jobs({"done"})
    assert not (tmp_path / "jobs" / first.id).exists()
    assert not (images / f"{first.id}.jpg").exists()
    assert not (images / f"{first.id}-source.jpg").exists()
    loaded = State(state.settings)
    assert set(loaded.jobs) == {second.id}
    assert (images / f"{second.id}.jpg").read_bytes() == b"image"
    assert loaded.input_photo(second.id) == b"two"
    log = statements(state)
    state.publish()
    assert writes(log) == []
    loaded.clear_jobs()
    assert State(state.settings).jobs == {}


def test_publish_does_not_serialize_restored_or_completed_history(tmp_path, monkeypatch):
    conf = settings(tmp_path)
    first = State(conf)
    historic = first.submit("historical", None, b"old")
    historic.status = "done"
    historic.timings["picture"] = 1
    first.publish()
    restored = State(conf)
    historic = restored.jobs[historic.id]
    active = restored.submit("active", None, b"new")
    active.status = "done"
    active.timings["picture"] = 1
    active.started_ns = 1_000_000
    restored.publish()

    def no_history():
        raise AssertionError("history was serialized")

    monkeypatch.setattr(historic, "persisted", no_history)
    # A shown image does not close a job. Its eventual root span must still be saved.
    active.spans.append({"id": active.span_id, "name": "demo app: job", "start_ns": active.started_ns,
                         "end_ns": 2_000_000})
    restored.publish()
    assert active.ended_ns == 2_000_000
    assert restored._saved_payloads == {}
    monkeypatch.setattr(active, "persisted", no_history)
    log = statements(restored)
    restored.publish()
    restored.publish()
    assert writes(log) == []
    assert restored._saved_payloads == {}


def test_clear_jobs_sql_failure_keeps_memory_and_files_for_retry(tmp_path):
    state = State(settings(tmp_path))
    job = state.submit("completed", None, b"photo")
    job.status = "done"
    job.timings["picture"] = 1
    state.publish()
    images = tmp_path / "images"
    images.mkdir()
    result = images / f"{job.id}.jpg"
    result.write_bytes(b"result")
    state._database.execute("CREATE TRIGGER prevent_clear BEFORE DELETE ON jobs "
                            "BEGIN SELECT RAISE(FAIL, 'delete failed'); END")
    state._database.commit()
    with pytest.raises(sqlite3.IntegrityError, match="delete failed"):
        state.clear_jobs({"done"})
    assert state.jobs[job.id] is job
    assert state.input_photo(job.id) == b"photo"
    assert result.read_bytes() == b"result"
    assert State(state.settings).jobs[job.id].status == "done"
    state._database.execute("DROP TRIGGER prevent_clear")
    state._database.commit()
    state.clear_jobs({"done"})
    assert job.id not in state.jobs
    assert not result.exists()
    assert not (tmp_path / "jobs" / job.id).exists()


def test_clear_jobs_preserves_unrelated_files_in_job_directory(tmp_path):
    state = State(settings(tmp_path))
    job = state.submit("completed", None, b"photo")
    job.status = "done"
    job.timings["picture"] = 1
    state.publish()
    job_dir = tmp_path / "jobs" / job.id
    unrelated = job_dir / "operator-note.txt"
    unrelated.write_text("keep this")
    partial = job_dir / "input.part"
    partial.write_bytes(b"partial upload")
    state.clear_jobs({"done"})
    assert unrelated.read_text() == "keep this"
    assert not (job_dir / "input.jpg").exists()
    assert not partial.exists()
    assert State(state.settings).jobs == {}
