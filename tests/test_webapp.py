import json
import stat

import pytest
from fastapi.testclient import TestClient

import db
import webapp


@pytest.fixture
def sample_profile_dir(tmp_path):
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "developer.json").write_text(
        json.dumps(
            {
                "basics": {"name": "Candidate"},
                "summary": "Original",
                "skills": ["Python"],
                "experience": [{"highlights": ["Built APIs"]}],
            }
        ),
        encoding="utf-8",
    )
    return str(profiles_dir)


def test_web_app_lists_jobs_and_customises_selected_job(
    monkeypatch, sample_profile_dir, tmp_path
):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    db.save_job(
        job_id="job-500",
        platform="linkedin",
        company="Acme",
        title="Engineer",
        location="Melbourne",
        raw_url="https://example.test/job",
        summary="Build APIs",
        score=85,
        verdict="matched",
    )
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    (output_dir / "report_data.json").write_text(
        json.dumps(
            {
                "timestamp": "2026-11-29 22:00",
                "jobs": [
                    {
                        "job_id": "job-500",
                        "company": "Acme",
                        "title": "Engineer",
                        "track": "Developer CV",
                        "score": 85,
                        "pdf_filename": "",
                        "cv_filename": "",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class FakeClient:
        def generate(self, prompt, *, structured=False):
            return '{"summary": "Tailored summary"}'

    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: FakeClient())
    app = webapp.create_app(
        profiles_dir=sample_profile_dir,
        output_dir=str(output_dir),
        config_path=None,
    )
    client = TestClient(app)

    assert client.get("/api/jobs").json()["jobs"][0]["job_id"] == "job-500"
    response = client.post(
        "/api/jobs/job-500/customise",
        json={},
        headers={"X-JobMatch-CSRF": app.state.csrf_token},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    cv_files = list((output_dir / "cvs").glob("CustomCV_Acme_Engineer_*.json"))
    assert len(cv_files) == 1
    assert stat.S_IMODE(cv_files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE((output_dir / "report_data.json").stat().st_mode) == 0o600
    assert f"cvs/{cv_files[0].name}" == json.loads(
        (output_dir / "report_data.json").read_text(encoding="utf-8")
    )["jobs"][0]["cv_filename"]


def test_web_app_requires_existing_report(monkeypatch, sample_profile_dir, tmp_path):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())
    app = webapp.create_app(sample_profile_dir, str(tmp_path / "output"))
    assert TestClient(app).get("/").status_code == 404


def test_web_app_rejects_disabled_customisation(
    monkeypatch, sample_profile_dir, tmp_path
):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"cv_customise": {"enabled": False}}), encoding="utf-8"
    )
    app = webapp.create_app(sample_profile_dir, str(tmp_path / "output"), str(config_path))
    response = TestClient(app).post(
        "/api/jobs/unknown/customise",
        json={},
        headers={"X-JobMatch-CSRF": app.state.csrf_token},
    )
    assert response.status_code == 400


def test_web_app_rejects_missing_csrf_token(
    monkeypatch, sample_profile_dir, tmp_path
):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())
    app = webapp.create_app(sample_profile_dir, str(tmp_path / "output"))

    response = TestClient(app).post("/api/jobs/unknown/customise", json={})

    assert response.status_code == 403


def test_web_app_rejects_invalid_csrf_token(
    monkeypatch, sample_profile_dir, tmp_path
):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())
    app = webapp.create_app(sample_profile_dir, str(tmp_path / "output"))

    response = TestClient(app).post(
        "/api/jobs/unknown/customise",
        json={},
        headers={"X-JobMatch-CSRF": "invalid"},
    )

    assert response.status_code == 403


def test_web_app_returns_json_for_llm_failure(
    monkeypatch, sample_profile_dir, tmp_path
):
    app, _ = _web_job_setup(
        monkeypatch,
        sample_profile_dir,
        tmp_path,
        report_jobs=[{"job_id": "job-501", "track": "Developer CV"}],
    )
    monkeypatch.setattr(
        webapp,
        "customise_cv",
        lambda *args, **kwargs: (_ for _ in ()).throw(webapp.LLMError("provider unavailable")),
    )

    response = TestClient(app).post(
        "/api/jobs/job-501/customise",
        json={},
        headers={"X-JobMatch-CSRF": app.state.csrf_token},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "CV customisation failed: provider unavailable"


def test_web_app_matches_profile_name_to_filename_stem(
    monkeypatch, sample_profile_dir, tmp_path
):
    profile_path = tmp_path / "profiles" / "data_engineer.json"
    profile_path.write_text("{}", encoding="utf-8")
    app, _ = _web_job_setup(
        monkeypatch,
        sample_profile_dir,
        tmp_path,
        report_jobs=[{"job_id": "job-501", "track": "Developer CV"}],
    )
    service = webapp.JobMatchWebService(
        sample_profile_dir, str(tmp_path / "output"), webapp.PipelineConfig.from_mapping({})
    )
    service.profiles.append(
        {"track": "Data_engineer CV", "data": {}, "file_path": str(profile_path)}
    )

    assert service._select_profile("Developer CV", "data_engineer")["track"] == "Data_engineer CV"


def test_web_app_lists_empty_jobs_when_report_is_missing(
    monkeypatch, sample_profile_dir, tmp_path
):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())

    app = webapp.create_app(sample_profile_dir, str(tmp_path / "output"))

    assert TestClient(app).get("/api/jobs").json() == {"timestamp": "", "jobs": []}


def _web_job_setup(monkeypatch, sample_profile_dir, tmp_path, report_jobs):
    database_path = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "DB_NAME", str(database_path))
    db.init_db()
    db.save_job(
        job_id="job-501",
        platform="linkedin",
        company="Acme",
        title="Engineer",
        location="Melbourne",
        raw_url="https://example.test/job",
        summary="Build APIs",
        score=85,
        verdict="matched",
    )
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    (output_dir / "report_data.json").write_text(
        json.dumps(
            {
                "timestamp": "",
                "jobs": [
                    {
                        "company": "Acme",
                        "title": "Engineer",
                        "score": 85,
                        "job_url": "https://example.test/job",
                        "pdf_filename": "",
                        "cv_filename": "",
                        **job,
                    }
                    for job in report_jobs
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(webapp, "create_client", lambda *args, **kwargs: object())
    return webapp.create_app(sample_profile_dir, str(output_dir)), output_dir


def test_web_app_rejects_job_missing_from_report(
    monkeypatch, sample_profile_dir, tmp_path
):
    app, _ = _web_job_setup(
        monkeypatch, sample_profile_dir, tmp_path, report_jobs=[]
    )

    response = TestClient(app).post(
        "/api/jobs/job-501/customise",
        json={},
        headers={"X-JobMatch-CSRF": app.state.csrf_token},
    )

    assert response.status_code == 400
    assert "generated report" in response.json()["detail"]


def test_web_app_rejects_unknown_profile(
    monkeypatch, sample_profile_dir, tmp_path
):
    app, _ = _web_job_setup(
        monkeypatch,
        sample_profile_dir,
        tmp_path,
        report_jobs=[{"job_id": "job-501", "track": "Missing CV"}],
    )

    response = TestClient(app).post(
        "/api/jobs/job-501/customise",
        json={"profile": "missing"},
        headers={"X-JobMatch-CSRF": app.state.csrf_token},
    )

    assert response.status_code == 400
    assert "Profile 'missing'" in response.json()["detail"]


def test_web_app_serves_report_and_existing_artifacts(
    monkeypatch, sample_profile_dir, tmp_path
):
    report_jobs = [{"job_id": "job-501", "track": "Developer CV"}]
    app, _ = _web_job_setup(
        monkeypatch, sample_profile_dir, tmp_path, report_jobs
    )
    output_dir = tmp_path / "output"
    (output_dir / "match_report.html").write_text("<html>report</html>", encoding="utf-8")
    (output_dir / "cvs").mkdir()
    (output_dir / "pdfs").mkdir()
    (output_dir / "cvs" / "cv.json").write_text("{}", encoding="utf-8")
    (output_dir / "pdfs" / "letter.pdf").write_bytes(b"pdf")
    app = webapp.create_app(sample_profile_dir, str(output_dir))
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.get("/cvs/cv.json").status_code == 200
    assert client.get("/pdfs/letter.pdf").status_code == 200
