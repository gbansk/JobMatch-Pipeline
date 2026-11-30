"""Optional local FastAPI interface for explicit CV customisation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from cv_customise import customise_cv
from db import get_job
from llm_client import create_client
from main import _artifact_job_token, load_profiles
from pipeline_config import PipelineConfig, configured_gemini_key
from report_builder import generate_html_report


class CustomiseRequest(BaseModel):
    profile: str | None = None


class CustomiseResponse(BaseModel):
    job_id: str
    status: str
    cv_filename: str


class JobMatchWebService:
    """Coordinates report lookup, explicit customisation, and artifact output."""

    def __init__(
        self,
        profiles_dir: str,
        output_dir: str,
        config: PipelineConfig,
    ) -> None:
        self.profiles_dir = profiles_dir
        self.output_dir = Path(output_dir)
        self.config = config
        self.profiles = load_profiles(profiles_dir)
        self.client = create_client(
            config.stages["cv_customise"],
            ollama_host=config.ollama_host,
            gemini_api_key=configured_gemini_key(),
        )

    def report_data(self) -> dict[str, Any]:
        path = self.output_dir / "report_data.json"
        if not path.exists():
            return {"timestamp": "", "jobs": []}
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def customise(self, job_id: str, profile_name: str | None = None) -> str:
        if not self.config.stages["cv_customise"].enabled:
            raise ValueError("CV customisation is disabled in web configuration")
        job = get_job(job_id)
        if job is None:
            raise KeyError(f"Job '{job_id}' was not found")
        report_job = next(
            (item for item in self.report_data().get("jobs", []) if str(item.get("job_id")) == str(job_id)),
            None,
        )
        if report_job is None:
            raise KeyError(f"Job '{job_id}' is not present in the generated report")
        profile = self._select_profile(report_job.get("track"), profile_name)
        customised = customise_cv(
            profile["data"],
            job.get("description", ""),
            self.client,
            self.config.max_job_chars,
        )
        safe_company = "".join(char for char in job["company"] if char.isalnum())
        safe_title = "".join(char for char in job["title"] if char.isalnum())
        cv_dir = self.output_dir / "cvs"
        cv_dir.mkdir(parents=True, exist_ok=True)
        filename = (
            f"CustomCV_{safe_company}_{safe_title}_"
            f"{_artifact_job_token(job_id)}.json"
        )
        with (cv_dir / filename).open("w", encoding="utf-8") as handle:
            json.dump(customised, handle, indent=2)
        data = self.report_data()
        for item in data.get("jobs", []):
            if str(item.get("job_id")) == str(job_id):
                item["cv_filename"] = f"cvs/{filename}"
        report_path = self.output_dir / "report_data.json"
        with report_path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        generate_html_report(
            data_path=str(report_path),
            template_path="report_template.html",
            output_path=str(self.output_dir / "match_report.html"),
        )
        return f"cvs/{filename}"

    def _select_profile(self, track: str | None, profile_name: str | None) -> dict:
        if profile_name:
            expected = f"{profile_name.replace('_', ' ').title()} CV"
            for profile in self.profiles:
                if profile["track"] == expected:
                    return profile
            raise KeyError(f"Profile '{profile_name}' was not found")
        for profile in self.profiles:
            if profile["track"] == track:
                return profile
        raise KeyError(f"Report profile '{track}' was not found")


def create_app(
    profiles_dir: str = "profiles",
    output_dir: str = "output",
    config_path: str | None = None,
) -> FastAPI:
    """Create the local web application without starting a server."""
    config = (
        PipelineConfig.from_file(config_path)
        if config_path
        else PipelineConfig.from_mapping({"cv_customise": {"enabled": True}})
    )
    service = JobMatchWebService(profiles_dir, output_dir, config)
    app = FastAPI(title="JobMatch Pipeline")

    @app.get("/api/jobs")
    def list_jobs() -> dict[str, Any]:
        return service.report_data()

    @app.post("/api/jobs/{job_id}/customise", response_model=CustomiseResponse)
    def customise_job(job_id: str, request: CustomiseRequest | None = None) -> CustomiseResponse:
        try:
            filename = service.customise(job_id, request.profile if request else None)
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return CustomiseResponse(job_id=job_id, status="completed", cv_filename=filename)

    @app.get("/")
    def report() -> FileResponse:
        report_path = Path(output_dir) / "match_report.html"
        if not report_path.exists():
            raise HTTPException(status_code=404, detail="Run the pipeline before opening the report")
        return FileResponse(report_path)

    cvs_dir = Path(output_dir) / "cvs"
    pdfs_dir = Path(output_dir) / "pdfs"
    app.mount("/cvs", StaticFiles(directory=cvs_dir, check_dir=False), name="cvs")
    app.mount("/pdfs", StaticFiles(directory=pdfs_dir, check_dir=False), name="pdfs")

    return app
