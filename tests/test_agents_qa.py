from editz.agents import qa


def test_qa_static_issues():
    report = {"beats": {"ok": False, "cuts": [{"t": 2.0, "beat": 2.1, "off_frames": 3.0}]},
              "fits": {"reels": True, "tiktok": False}, "duration_s": 61.0, "music": {"short_by_s": 0.5},
              "captions": [{"text": "hi", "start_s": 1.0, "inside_safe_zone": False, "overflow": True,
                            "subject_overlap": 0.4, "contrast_ok": False, "missing_glyphs": ["é"]}]}
    issues = qa.static_issues(report)
    assert [(i.stage, i.severity) for i in issues] == [
        ("director", "major"), ("director", "major"), ("director", "major"), ("compose", "major"),
        ("director", "major"), ("compose", "major"), ("director", "major"), ("compose", "minor")]
    assert qa.static_issues({"beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}, "captions": []}) == []
