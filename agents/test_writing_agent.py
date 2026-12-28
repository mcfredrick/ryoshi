import json

import pytest

import writing_agent


def test_thin_day_writes_no_post_and_calls_no_model(tmp_path, monkeypatch):
    research = tmp_path / "research.json"
    research.write_text(json.dumps({
        "date": "2026-12-28",
        "arxiv": [{"title": f"Paper {i}", "url": f"https://arxiv.org/abs/{i}"} for i in range(3)],
    }))
    monkeypatch.setattr(writing_agent, "RESEARCH_FILE", research)
    monkeypatch.setattr(writing_agent, "POSTS_DIR", tmp_path / "posts")
    monkeypatch.setattr(writing_agent, "call_llm", lambda *a: pytest.fail("model called on a thin day"))

    with pytest.raises(SystemExit) as exit_info:
        writing_agent.main()

    assert exit_info.value.code == 0
    assert not (tmp_path / "posts").exists()


@pytest.mark.parametrize("categories, expected", [
    ({"hardware", "paper"}, ["hardware", "papers", "quantum-computing"]),
    ({"unknown"}, ["quantum-computing"]),
])
def test_extract_tags(categories, expected):
    assert writing_agent.extract_tags([{"category": c} for c in categories]) == expected
