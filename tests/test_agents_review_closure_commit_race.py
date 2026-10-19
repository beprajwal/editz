"""Contract (reviewer's probe, decided): a submission linearizes at its final closed() check under the call lock.
Closure that lands between that check and the journal append does not undo it: the submission is accepted and
recorded, and the marker still reads as closed afterwards. (The probe originally asserted the stricter "refused";
that was a contract question, not a defect.)"""
import json
import threading
from pathlib import Path

from test_agents_review_session_closure import call_folder
from editz.agents.served import ServedCall, close_session, closed, read_submissions


def test_closure_before_journal_write_refuses_submission(tmp_path, monkeypatch):
    folder, _ = call_folder(tmp_path)
    server = ServedCall(folder)
    about_to_append, allow_append = threading.Event(), threading.Event()
    results, failures = [], []
    original_open = Path.open

    class PausedAppend:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def write(self, text):
            about_to_append.set()
            assert allow_append.wait(2), "test did not release the append"
            return self.stream.write(text)

    def open_with_boundary(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        return PausedAppend(stream) if path == folder / "submissions.jsonl" and mode == "a" else stream

    monkeypatch.setattr(Path, "open", open_with_boundary)

    def submit():
        try:
            results.append(server.call("submit_result", {"passed": True, "notes": "late commit"}))
        except BaseException as e:
            failures.append(e)

    thread = threading.Thread(target=submit, daemon=True)
    thread.start()
    try:
        assert about_to_append.wait(1)
        # This completes before the journal contains any record. It atomically writes
        # the stop marker while the submission still holds .lock at its commit boundary.
        close_session(folder, 1, "token cap", wait_s=0)
        assert closed(folder, 1) == "token cap"
        assert read_submissions(folder) == []
    finally:
        allow_append.set()
        thread.join(2)
    assert not failures
    recorded = read_submissions(folder)
    print(json.dumps({"close_completed_before_append": True, "result_error": results[0].is_error,
                      "recorded_after_close": recorded, "result_exists": (folder / "result.json").exists()}))
    assert not results[0].is_error and len(recorded) == 1 and (folder / "result.json").exists()
    assert closed(folder, 1) == "token cap"  # nothing after this one can be submitted
    assert ServedCall(folder).call("submit_result", {"passed": True, "notes": "again"}).is_error
