import json
import os
import stat
import sys
from unittest.mock import MagicMock, patch
import pandas as pd
import pytest

import main

# --- Fixtures ---

@pytest.fixture
def sample_profile_dir(tmp_path):
    """Creates a temporary profiles directory with two mock profile JSON files."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()

    dev_profile = profiles_dir / "developer.json"
    dev_profile.write_text(json.dumps({"basics": {"name": "Alice"}, "skills": ["Go", "Python"]}), encoding="utf-8")

    lead_profile = profiles_dir / "lead.json"
    lead_profile.write_text(json.dumps({"basics": {"name": "Alice"}, "skills": ["Management"]}), encoding="utf-8")

    return str(profiles_dir)


# --- Tests for load_profiles ---

def test_load_profiles_success(sample_profile_dir):
    profiles = main.load_profiles(sample_profile_dir)
    assert len(profiles) == 2
    tracks = {p["track"] for p in profiles}
    assert tracks == {"Developer CV", "Lead CV"}


def test_load_profiles_empty_dir(tmp_path):
    empty_dir = tmp_path / "empty_profiles"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError, match="No profile JSON files found"):
        main.load_profiles(str(empty_dir))


def test_load_profiles_ignores_template(tmp_path):
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()

    # Create valid profile
    dev_profile = profiles_dir / "developer.json"
    dev_profile.write_text(json.dumps({"basics": {"name": "Alice"}}), encoding="utf-8")

    # Create template file that should be ignored
    template_file = profiles_dir / "template.json"
    template_file.write_text(json.dumps({"basics": {"name": "TEMPLATE"}}), encoding="utf-8")

    profiles = main.load_profiles(str(profiles_dir))

    # Assert only developer.json was loaded
    assert len(profiles) == 1
    assert profiles[0]["track"] == "Developer CV"


# --- Tests for run_linkedin_scraper ---

@patch("main.JOBSPY_AVAILABLE", False)
def test_run_linkedin_scraper_jobspy_missing():
    with pytest.raises(SystemExit) as exc_info:
        main.run_linkedin_scraper("Engineer", "Melbourne")
    assert exc_info.value.code == 1


@patch("main.scrape_jobs")
@patch("main.is_duplicate")
@patch("main.save_job")
def test_run_linkedin_scraper_success(mock_save, mock_is_dup, mock_scrape):
    # Mock scraper returning two jobs: one new, one duplicate
    mock_df = pd.DataFrame([
        {"id": "job-1", "company": "Co A", "title": "Dev 1", "location": "Melb", "job_url": "http://ex1.com", "description": "Desc 1"},
        {"id": "job-2", "company": "Co B", "title": "Dev 2", "location": "Syd", "job_url": "http://ex2.com", "description": "Desc 2"},
    ])
    mock_scrape.return_value = mock_df
    mock_is_dup.side_effect = [False, True]  # job-1 is new, job-2 is duplicate

    count = main.run_linkedin_scraper("Software", "Australia", results_wanted=5)

    assert count == 1
    mock_save.assert_called_once_with(
        job_id="job-1",
        platform="linkedin",
        company="Co A",
        title="Dev 1",
        location="Melb",
        raw_url="http://ex1.com",
        summary="Desc 1"
    )


@patch("main.scrape_jobs")
def test_run_linkedin_scraper_empty_dataframe(mock_scrape):
    mock_scrape.return_value = pd.DataFrame()
    count = main.run_linkedin_scraper("Software", "Australia")
    assert count == 0


@patch("main.save_last_fetch_timestamp")
@patch("main.scrape_jobs")
@patch("main.is_duplicate", return_value=False)
@patch("main.save_job")
@patch("main.datetime")
def test_run_linkedin_scraper_filters_ads_and_saves_state(
    mock_datetime, mock_save, mock_is_dup, mock_scrape, mock_save_state, tmp_path
):
    scrape_started_at = main.parse_start_date("2026-10-01")
    mock_datetime.now.return_value = scrape_started_at
    mock_scrape.return_value = pd.DataFrame(
        [
            {
                "id": "before",
                "company": "Co A",
                "title": "Developer",
                "date_posted": "2026-09-30T23:59:59Z",
            },
            {
                "id": "boundary",
                "company": "Co B",
                "title": "Engineer",
                "date_posted": "2026-10-01T00:00:00Z",
            },
        ]
    )

    count = main.run_linkedin_scraper(
        "Software",
        "Australia",
        start_date=main.parse_start_date("2026-10-01"),
        state_file=tmp_path / ".pipeline_state.json",
    )

    assert count == 1
    assert mock_save.call_args.kwargs["job_id"] == "boundary"
    mock_save_state.assert_called_once_with(
        scrape_started_at,
        "Software",
        "Australia",
        tmp_path / ".pipeline_state.json",
    )


@patch("main.save_last_fetch_timestamp")
@patch("main.scrape_jobs")
def test_run_linkedin_scraper_exception_handling(
    mock_scrape, mock_save_state, tmp_path
):
    mock_scrape.side_effect = Exception("API rate limit exceeded")
    count = main.run_linkedin_scraper(
        "Software", "Australia", state_file=tmp_path / ".pipeline_state.json"
    )

    assert count == 0
    mock_save_state.assert_not_called()


@patch("main.save_last_fetch_timestamp", side_effect=OSError("disk full"))
@patch("main.scrape_jobs")
def test_run_linkedin_scraper_continues_when_state_save_fails(
    mock_scrape, mock_save_state, tmp_path, capsys
):
    mock_scrape.return_value = pd.DataFrame()

    count = main.run_linkedin_scraper(
        "Software", "Australia", state_file=tmp_path / ".pipeline_state.json"
    )

    assert count == 0
    assert "Could not save incremental state: disk full" in capsys.readouterr().out
    mock_save_state.assert_called_once()


# --- Tests for generate_html_report ---

def test_generate_html_report_creation(tmp_path):
    report_data_file = tmp_path / "report_data.json"
    report_file = tmp_path / "output" / "report.html"

    data_payload = {
        "jobs": [
            {
                "company": "Tech Corp",
                "title": "Senior Engineer",
                "location": "Melbourne",
                "score": 85,
                "status": "matched",
                "raw_url": "https://example.com/job",
                "cv_track": "Developer CV",
                "pdf_filename": "CoverLetter.pdf",
                "key_alignments": ["Go", "Python"],
                "missing_skills": ["Kubernetes"]
            },
            {
                "company": "Low Fit Inc",
                "title": "Junior QA",
                "location": "Remote",
                "score": 45,
                "status": "skipped_low_score",
                "raw_url": "#",
                "cv_track": "Developer CV",
                "pdf_filename": "",
                "key_alignments": [],
                "missing_skills": ["Testing"]
            }
        ]
    }
    report_data_file.write_text(json.dumps(data_payload), encoding="utf-8")

    main.generate_html_report(str(report_data_file), output_path=str(report_file))

    assert report_file.exists()
    content = report_file.read_text(encoding="utf-8")
    assert "Tech Corp" in content
    assert "85%" in content
    assert "#28a745" in content  # Green color for high score
    assert "#dc3545" in content  # Red color for low score
    assert "CoverLetter.pdf" in content


# --- Tests for run_pipeline ---

@patch("main.get_unprocessed_jobs")
def test_run_pipeline_no_pending_jobs(mock_get_unprocessed):
    mock_get_unprocessed.return_value = []
    # Should exit early without raising errors
    main.run_pipeline("profiles", "llama3.2", "template.tex", "output")
    mock_get_unprocessed.assert_called_once()


@patch("main.generate_html_report")
@patch("main.update_job_status")
@patch("main.evaluate_job")
@patch("main.get_unprocessed_jobs")
def test_run_pipeline_multi_profile_evaluation(
    mock_get_unprocessed, mock_eval, mock_update, mock_report, sample_profile_dir, tmp_path
):
    mock_get_unprocessed.return_value = [
        {"id": "job-100", "title": "Go Developer", "company": "Acme", "location": "Melb", "raw_url": "http://ex.com", "description": "Go role"}
    ]

    # First track score = 65, second track score = 88 (4-tuples)
    mock_eval.side_effect = [
        ("Cover letter body 1", 65, ["Go"], ["Kubernetes"]),
        ("Cover letter body 2", 88, ["Go", "Architecture"], []),
    ]

    out_dir = str(tmp_path / "output")
    main.run_pipeline(
        profiles_dir=sample_profile_dir,
        model="llama3.2",
        template_path="template.tex",
        output_dir=out_dir,
        min_score=70
    )

    # Should update DB with status='matched' and highest score 88
    mock_update.assert_called_once_with("job-100", status="matched", score=88)
    mock_report.assert_called_once()


@patch("main.generate_html_report")
@patch("main.update_job_status")
@patch("main.evaluate_job")
@patch("main.get_unprocessed_jobs")
def test_run_pipeline_low_score_skipped(
    mock_get_unprocessed, mock_eval, mock_update, mock_report, sample_profile_dir, tmp_path
):
    mock_get_unprocessed.return_value = [
        {"id": "job-200", "title": "Product Owner", "company": "Beta", "location": "Syd", "raw_url": "#", "description": "PO role"}
    ]

    # Scores fall below min_score (70) (4-tuples)
    mock_eval.side_effect = [
        ("Body 1", 40, [], ["Management"]),
        ("Body 2", 55, ["Agile"], ["Scrum Master"]),
    ]

    out_dir = str(tmp_path / "output")
    main.run_pipeline(
        profiles_dir=sample_profile_dir,
        model="llama3.2",
        template_path="template.tex",
        output_dir=out_dir,
        min_score=70
    )

    mock_update.assert_called_once_with("job-200", status="skipped_low_score", score=55)


def test_run_pipeline_routes_configured_stages_and_gates(
    monkeypatch, sample_profile_dir, tmp_path
):
    class FakeClient:
        def __init__(self):
            self.calls = []

        def generate(self, prompt, *, structured=False):
            self.calls.append((prompt, structured))
            return '{"cover_letter_body": "Configured cover letter"}'

    clients = {}

    def make_client(stage_config, **kwargs):
        client = FakeClient()
        clients[stage_config.model] = client
        return client

    config = main.PipelineConfig.from_mapping(
        {
            "evaluate": {"provider": "ollama", "model": "evaluate-model"},
            "cover_letter": {"provider": "ollama", "model": "letter-model", "min_score": 80},
            "cv_customise": {
                "provider": "ollama", "model": "cv-model", "min_score": 90, "enabled": True
            },
        }
    )
    monkeypatch.setattr(main, "get_unprocessed_jobs", lambda: [
        {"id": "job-300", "title": "Engineer", "company": "Acme", "description": "Build APIs"}
    ])
    monkeypatch.setattr(main, "create_client", make_client)
    monkeypatch.setattr(
        main, "evaluate_job", lambda **kwargs: ("Evaluation body", 80, [], [])
    )
    mock_render = MagicMock()
    monkeypatch.setattr(main, "render_latex_cover_letter", mock_render)
    monkeypatch.setattr(main, "update_job_status", MagicMock())
    monkeypatch.setattr(main, "generate_html_report", MagicMock())

    main.run_pipeline(
        sample_profile_dir, "ignored", "template.tex", str(tmp_path / "output"),
        pipeline_config=config,
    )

    assert set(clients) == {"evaluate-model", "letter-model", "cv-model"}
    assert clients["evaluate-model"].calls == []
    assert clients["letter-model"].calls[0][1] is True
    assert clients["cv-model"].calls == []
    assert mock_render.call_args.kwargs["body_text"] == "Configured cover letter"


def test_cv_customisation_runs_on_its_own_gate_and_persists_output(
    monkeypatch, sample_profile_dir, tmp_path
):
    class FakeClient:
        def __init__(self, response):
            self.response = response

        def generate(self, prompt, *, structured=False):
            return self.response

    config = main.PipelineConfig.from_mapping(
        {"cv_customise": {
            "provider": "ollama", "model": "cv-model", "min_score": 60, "enabled": True
        }}
    )
    monkeypatch.setattr(main, "get_unprocessed_jobs", lambda: [
        {"id": "job-301", "title": "Engineer", "company": "Acme", "description": "Build APIs"},
        {"id": "job-302", "title": "Engineer", "company": "Acme", "description": "Build APIs"},
    ])
    monkeypatch.setattr(
        main,
        "create_client",
        lambda stage_config, **kwargs: FakeClient('{"summary": "Tailored"}'),
    )
    monkeypatch.setattr(
        main, "evaluate_job", lambda **kwargs: ("Evaluation body", 65, [], [])
    )
    mock_render = MagicMock()
    monkeypatch.setattr(main, "render_latex_cover_letter", mock_render)
    monkeypatch.setattr(main, "update_job_status", MagicMock())
    monkeypatch.setattr(main, "generate_html_report", MagicMock())

    output_dir = tmp_path / "output"
    main.run_pipeline(
        sample_profile_dir, "ignored", "template.tex", str(output_dir),
        pipeline_config=config,
    )

    cv_paths = sorted((output_dir / "cvs").glob("CustomCV_Acme_Engineer_*.json"))
    assert len(cv_paths) == 2
    assert all(json.loads(path.read_text(encoding="utf-8"))["summary"] == "Tailored" for path in cv_paths)
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in cv_paths)
    assert stat.S_IMODE((output_dir / "report_data.json").stat().st_mode) == 0o600
    assert not mock_render.called


def test_cover_letter_provider_failure_keeps_evaluation_body(
    monkeypatch, sample_profile_dir, tmp_path, capsys
):
    class FailingClient:
        def generate(self, prompt, *, structured=False):
            raise main.LLMError("provider unavailable")

    config = main.PipelineConfig.from_mapping(
        {"cover_letter": {"provider": "ollama", "model": "letter-model", "min_score": 60}}
    )
    monkeypatch.setattr(main, "get_unprocessed_jobs", lambda: [
        {"id": "job-302", "title": "Engineer", "company": "Acme", "description": "Build APIs"}
    ])
    monkeypatch.setattr(main, "create_client", lambda stage_config, **kwargs: FailingClient())
    monkeypatch.setattr(
        main, "evaluate_job", lambda **kwargs: ("Evaluation body", 80, [], [])
    )
    mock_render = MagicMock()
    monkeypatch.setattr(main, "render_latex_cover_letter", mock_render)
    monkeypatch.setattr(main, "update_job_status", MagicMock())
    monkeypatch.setattr(main, "generate_html_report", MagicMock())

    main.run_pipeline(
        sample_profile_dir, "ignored", "template.tex", str(tmp_path / "output"),
        pipeline_config=config,
    )

    assert mock_render.call_args.kwargs["body_text"] == "Evaluation body"
    assert "using evaluation text" in capsys.readouterr().out


# --- Tests for CLI main() ---

def test_main_missing_profiles_directory(tmp_path):
    test_args = ["main.py", "--profiles", str(tmp_path / "non_existent_dir")]
    with patch.object(sys, "argv", test_args):
        with pytest.raises(SystemExit) as exc_info:
            main.main()
        assert exc_info.value.code == 1


def test_main_serve_mode_starts_uvicorn(monkeypatch, sample_profile_dir):
    fake_uvicorn = MagicMock()
    fake_webapp = MagicMock()
    fake_webapp.create_app.return_value = "app"
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "webapp", fake_webapp)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main.py",
            "serve",
            "--profiles",
            sample_profile_dir,
            "--outdir",
            "web-output",
            "--port",
            "8123",
        ],
    )

    main.main()

    fake_webapp.create_app.assert_called_once_with(
        profiles_dir=sample_profile_dir,
        output_dir="web-output",
        config_path=None,
    )
    fake_uvicorn.run.assert_called_once_with(
        "app", host="127.0.0.1", port=8123
    )


def test_main_run_alias_uses_normal_pipeline(monkeypatch, sample_profile_dir):
    monkeypatch.setattr(main.os.path, "exists", lambda path: True)
    monkeypatch.setattr(main, "init_db", MagicMock())
    run_pipeline = MagicMock()
    monkeypatch.setattr(main, "run_pipeline", run_pipeline)
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "run", "--profiles", sample_profile_dir, "--skip-scrape"],
    )

    main.main()

    run_pipeline.assert_called_once()


@patch("main.run_pipeline")
@patch("main.run_linkedin_scraper")
@patch("main.init_db")
def test_main_skip_scrape_flag(mock_init, mock_scrape, mock_pipeline, sample_profile_dir):
    test_args = ["main.py", "--profiles", sample_profile_dir, "--skip-scrape"]
    with patch.object(sys, "argv", test_args):
        main.main()

    mock_init.assert_called_once()
    mock_scrape.assert_not_called()
    mock_pipeline.assert_called_once()


@patch("main.run_pipeline")
@patch("main.run_linkedin_scraper")
@patch("main.init_db")
def test_main_passes_explicit_since_date_to_scraper(
    mock_init, mock_scrape, mock_pipeline, sample_profile_dir
):
    test_args = [
        "main.py",
        "--profiles",
        sample_profile_dir,
        "--since-date",
        "2026-10-01",
    ]

    with patch.object(sys, "argv", test_args):
        main.main()

    assert mock_scrape.call_args.kwargs["start_date"] == main.parse_start_date(
        "2026-10-01"
    )
    assert mock_scrape.call_args.kwargs["results_wanted"] == 15


@patch("main.run_pipeline")
@patch("main.run_linkedin_scraper")
@patch("main.load_last_fetch_timestamp")
@patch("main.init_db")
def test_main_loads_last_fetch_timestamp_for_since_last(
    mock_init, mock_load_timestamp, mock_scrape, mock_pipeline, sample_profile_dir
):
    timestamp = main.parse_start_date("2000-01-01").replace(hour=12)
    mock_load_timestamp.return_value = timestamp
    test_args = ["main.py", "--profiles", sample_profile_dir, "--since-last"]

    with patch.object(sys, "argv", test_args):
        main.main()

    mock_load_timestamp.assert_called_once_with(
        "Software Engineer", "Melbourne, Australia", main.DEFAULT_STATE_FILE
    )
    assert mock_scrape.call_args.kwargs["start_date"] == main.parse_start_date(
        "2000-01-01"
    )
    assert mock_scrape.call_args.kwargs["results_wanted"] == 100


@patch("main.run_pipeline")
@patch("main.run_linkedin_scraper")
@patch("main.load_last_fetch_timestamp", side_effect=OSError("permission denied"))
@patch("main.init_db")
def test_main_continues_when_state_load_fails(
    mock_init, mock_load_timestamp, mock_scrape, mock_pipeline, sample_profile_dir, capsys
):
    test_args = ["main.py", "--profiles", sample_profile_dir, "--since-last"]

    with patch.object(sys, "argv", test_args):
        main.main()

    assert "Could not load incremental state: permission denied" in capsys.readouterr().out
    assert mock_scrape.call_args.kwargs["start_date"] is None
    assert mock_scrape.call_args.kwargs["results_wanted"] == 15


def test_main_rejects_multiple_incremental_date_options(sample_profile_dir):
    test_args = [
        "main.py",
        "--profiles",
        sample_profile_dir,
        "--since-last",
        "--since-date",
        "2026-10-01",
    ]

    with patch.object(sys, "argv", test_args), pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 2
