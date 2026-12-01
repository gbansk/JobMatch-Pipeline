#!/usr/bin/env python3
"""
Full JobMatch Pipeline:
1. Scrapes jobs from LinkedIn using python-jobspy into SQLite (`jobs.db`).
2. Deduplicates listings via db.py (is_duplicate & save_job).
3. Processes pending jobs against multiple profile JSON configurations (e.g. profiles/*.json).
4. Evaluates match score, compiles LaTeX/PDF cover letters, emits report_data.json, and generates an HTML summary report.
"""

import argparse
from datetime import datetime, timezone
import glob
import hashlib
import json
import os
import sys
from pathlib import Path

# Import local pipeline modules
from db import (
    init_db,
    save_job,
    is_duplicate,
    get_unprocessed_jobs,
    update_job_status
)
from evaluator import evaluate_job
from cover_letter import render_latex_cover_letter
from file_security import write_private_json
from cv_customise import customise_cv
from llm_client import LLMError, create_client, parse_json_response, sanitize_job_text
from pipeline_config import (
    ConfigurationError,
    PipelineConfig,
    configured_gemini_key,
    should_run_stage,
)
from pipeline_state import (
    DEFAULT_STATE_FILE,
    filter_jobs_by_start_date,
    load_last_fetch_timestamp,
    parse_start_date,
    resolve_results_wanted,
    save_last_fetch_timestamp,
    start_of_utc_day,
)
from report_builder import generate_html_report

try:
    from jobspy import scrape_jobs
    JOBSPY_AVAILABLE = True
except ImportError:
    JOBSPY_AVAILABLE = False


def load_profiles(profiles_dir: str = "profiles") -> list[dict]:
    """Loads all profile JSON configuration files from a directory, excluding templates."""
    profiles = []
    pattern = os.path.join(profiles_dir, "*.json")
    
    for filepath in glob.glob(pattern):
        filename = os.path.basename(filepath)
        
        # Skip template files or schema definitions
        if filename.lower() == "template.json":
            continue

        with open(filepath, "r", encoding="utf-8") as f:
            profile_data = json.load(f)
            # Use filename without extension as track identifier
            track_name = os.path.splitext(filename)[0].capitalize() + " CV"
            profiles.append({
                "track": track_name,
                "data": profile_data,
                "file_path": filepath
            })
            
    if not profiles:
        raise FileNotFoundError(f"No profile JSON files found in directory: '{profiles_dir}'")
        
    return profiles


def _artifact_job_token(job_id: str) -> str:
    """Create a filesystem-safe token that remains unique for each job ID."""
    raw_job_id = str(job_id)
    safe_prefix = "".join(char for char in raw_job_id if char.isalnum())[:32] or "job"
    digest = hashlib.sha256(raw_job_id.encode("utf-8")).hexdigest()[:10]
    return f"{safe_prefix}-{digest}"


def run_linkedin_scraper(
    search_term: str,
    location: str,
    results_wanted: int = 15,
    start_date: datetime | None = None,
    state_file: str | Path | None = None,
) -> int:
    """Scrapes LinkedIn listings and saves non-duplicate records to jobs.db."""
    if not JOBSPY_AVAILABLE:
        print("❌ Error: 'python-jobspy' is not installed. Run `pip install python-jobspy`.")
        sys.exit(1)

    print(f"🌐 Scraping LinkedIn for '{search_term}' in '{location}' (Target: {results_wanted})...")
    scrape_started_at = datetime.now(timezone.utc)

    try:
        jobs_df = scrape_jobs(
            site_name=["linkedin"],
            search_term=search_term,
            location=location,
            results_wanted=results_wanted,
            country_code="AU",
        )

        if jobs_df.empty:
            print("⚠️ No jobs returned from scraper.")
        else:
            jobs_df = filter_jobs_by_start_date(jobs_df, start_date)
            if jobs_df.empty:
                print("⚠️ No jobs met the requested date filter.")

        inserted_count = 0
        for _, row in jobs_df.iterrows():
            job_id = str(row.get("id", ""))
            company = str(row.get("company", "Unknown"))
            title = str(row.get("title", "Unknown"))

            # Check database for exact ID or title/company hash deduplication
            if not is_duplicate(job_id, company, title):
                save_job(
                    job_id=job_id,
                    platform="linkedin",
                    company=company,
                    title=title,
                    location=str(row.get("location", "")),
                    raw_url=str(row.get("job_url", "")),
                    summary=str(row.get("description", "")),
                )
                inserted_count += 1

        print(f"📥 Saved {inserted_count} new job(s) to SQLite database.")
    except Exception as e:
        print(f"❌ Scraper error: {e}")
        return 0

    if state_file is not None:
        try:
            save_last_fetch_timestamp(
                scrape_started_at, search_term, location, state_file
            )
        except OSError as error:
            print(f"⚠️ Could not save incremental state: {error}")

    return inserted_count


def run_pipeline(
    profiles_dir: str,
    model: str,
    template_path: str,
    output_dir: str,
    min_score: int = 70,
    pipeline_config: PipelineConfig | None = None,
):
    """Processes pending jobs against all profiles, picks the highest-scoring track, generates PDF cover letters, and builds HTML report."""
    pending_jobs = get_unprocessed_jobs()

    if not pending_jobs:
        print("✅ No pending/unprocessed jobs in database.")
        return

    profiles = load_profiles(profiles_dir)
    legacy_mode = pipeline_config is None
    config = pipeline_config or PipelineConfig.from_mapping(
        {"evaluate": {"model": model}, "cover_letter": {"model": model}, "cv_customise": {"model": model}}
    )
    active_stages = ("evaluate", "cover_letter") + (
        ("cv_customise",) if not legacy_mode and config.stages["cv_customise"].enabled else ()
    )
    if not legacy_mode and not config.stages["cover_letter"].enabled:
        active_stages = ("evaluate",) + (
            ("cv_customise",) if config.stages["cv_customise"].enabled else ()
        )
    clients = {} if legacy_mode else {
        stage: create_client(
            config.stages[stage],
            ollama_host=config.ollama_host,
            gemini_api_key=configured_gemini_key(),
        )
        for stage in active_stages
    }
    print(f"📋 Found {len(pending_jobs)} unprocessed job(s) in queue.")
    print(f"📁 Loaded {len(profiles)} profile track(s): {[p['track'] for p in profiles]}\n")

    os.makedirs(output_dir, exist_ok=True)
    evaluated_results = []

    for idx, job in enumerate(pending_jobs, 1):
        job_db_id = job.get("id")
        title = job.get("title", "Position")
        company = job.get("company", "Company")
        location = job.get("location", "")
        raw_url = job.get("raw_url", "#")
        description = job.get("description", "")

        print(f"\n--- [{idx}/{len(pending_jobs)}] Evaluating: '{title}' at '{company}' ---")

        # Create unique clean output file names
        safe_company = "".join(c for c in company if c.isalnum())
        safe_title = "".join(c for c in title if c.isalnum())
        pdf_dir = os.path.join(output_dir, "pdfs")
        os.makedirs(pdf_dir, exist_ok=True)
        output_tex = os.path.join(pdf_dir, f"CoverLetter_{safe_company}_{safe_title}.tex")
        output_pdf = os.path.join(pdf_dir, f"CoverLetter_{safe_company}_{safe_title}.pdf")

        best_score = -1
        best_body_text = ""
        best_profile = None
        best_alignments = []
        best_missing = []

        # Evaluate job against every profile track (e.g. Developer vs Management)
        for profile in profiles:
            try:
                body_text, fit_score, key_alignments, missing_skills = evaluate_job(
                    cv_path=profile["file_path"],
                    job_description=description,
                    model=model,
                    template_path=template_path,
                    output_tex=output_tex,
                    llm_client=clients.get("evaluate"),
                    max_job_chars=config.max_job_chars,
                )

                print(f"   ↳ Track '{profile['track']}': {fit_score}/100")

                if fit_score > best_score:
                    best_score = fit_score
                    best_body_text = body_text
                    best_profile = profile
                    best_alignments = key_alignments
                    best_missing = missing_skills

            except Exception as e:
                print(f"❌ Error evaluating track '{profile['track']}' for job ID {job_db_id}: {e}")

        if best_profile is None:
            update_job_status(job_db_id, status="error")
            continue

        print(f"📊 Best Match Fit Score: {best_score}/100 ({best_profile['track']})")

        selected_cv = best_profile["data"]
        cv_filename = ""
        if (
            not legacy_mode
            and config.stages["cv_customise"].enabled
            and should_run_stage("cv_customise", best_score, config)
        ):
            try:
                selected_cv = customise_cv(
                    selected_cv, description, clients["cv_customise"], config.max_job_chars
                )
                cv_dir = os.path.join(output_dir, "cvs")
                os.makedirs(cv_dir, exist_ok=True)
                cv_basename = (
                    f"CustomCV_{safe_company}_{safe_title}_"
                    f"{_artifact_job_token(job_db_id)}.json"
                )
                cv_path = os.path.join(cv_dir, cv_basename)
                write_private_json(cv_path, selected_cv)
                cv_filename = os.path.join("cvs", cv_basename)
            except (LLMError, TypeError, ValueError, OSError) as error:
                print(f"⚠️ CV customisation failed; using base CV: {error}")

        pdf_filename = ""
        if best_score >= min_score:
            status = "matched"
            if (
                not legacy_mode
                and config.stages["cover_letter"].enabled
                and should_run_stage("cover_letter", best_score, config)
            ):
                try:
                    cover_prompt = (
                        "Return ONLY a JSON object with key cover_letter_body. "
                        "Write three concise first-person paragraphs using this CV and job description.\n"
                        f"CV: {selected_cv}\nJob description: "
                        f"{sanitize_job_text(description, config.max_job_chars)}"
                    )
                    cover_data = clients["cover_letter"].generate(cover_prompt, structured=True)
                    parsed_cover = parse_json_response(cover_data)
                    cover_body = parsed_cover.get("cover_letter_body")
                    if isinstance(cover_body, str) and cover_body.strip():
                        best_body_text = cover_body.strip()
                except (LLMError, TypeError, ValueError) as error:
                    print(f"⚠️ Cover-letter JSON was unusable; using evaluation text: {error}")
            render_latex_cover_letter(
                cv_data=selected_cv,
                body_text=best_body_text,
                template_path=template_path,
                output_tex=output_tex,
                company=company
            )
            print(f"✨ Match found! Cover letter saved to: {output_tex}")
            pdf_filename = os.path.basename(output_pdf)
        else:
            status = "skipped_low_score"
            print(f"⏩ Skipped (Score {best_score} below minimum threshold {min_score})")

        update_job_status(job_db_id, status=status, score=best_score)

        evaluated_results.append({
            "job_id": job_db_id,
            "company": company,
            "title": title,
            "location": location,
            "track": best_profile["track"],
            "score": best_score,
            "summary": description[:250] + "..." if len(description) > 250 else description,
            "key_alignments": best_alignments,
            "missing_skills": best_missing,
            "job_url": raw_url,
            "pdf_filename": pdf_filename,
            "cv_filename": cv_filename,
        })

    if evaluated_results:
        # Prepare structured JSON report payload
        report_data = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "jobs": evaluated_results
        }

        json_out_path = os.path.join(output_dir, "report_data.json")
        html_out_path = os.path.join(output_dir, "match_report.html")

        # Save report_data.json
        write_private_json(json_out_path, report_data)

        # Generate Jinja2 rendered HTML report
        generate_html_report(
            data_path=json_out_path,
            template_path="report_template.html",
            output_path=html_out_path
        )
        print(f"\n📊 Match Report generated: {html_out_path}")


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "serve":
        serve_parser = argparse.ArgumentParser(description="Run the local JobMatch web server.")
        serve_parser.add_argument("--profiles", default="profiles")
        serve_parser.add_argument("--outdir", default="output")
        serve_parser.add_argument("--config", default=None)
        serve_parser.add_argument("--host", default="127.0.0.1")
        serve_parser.add_argument("--port", type=int, default=8000)
        serve_args = serve_parser.parse_args(argv[1:])
        try:
            import uvicorn
            from webapp import create_app
        except ImportError as error:
            serve_parser.error(
                "Web mode requires fastapi and uvicorn. Install requirements.txt first."
            )
        uvicorn.run(
            create_app(
                profiles_dir=serve_args.profiles,
                output_dir=serve_args.outdir,
                config_path=serve_args.config,
            ),
            host=serve_args.host,
            port=serve_args.port,
        )
        return
    if argv and argv[0] == "run":
        sys.argv = [sys.argv[0], *argv[1:]]

    parser = argparse.ArgumentParser(description="End-to-end Job Match Pipeline using SQLite database.")
    parser.add_argument(
        "-s", "--search", default="Software Engineer", help="Search query/title for scraper"
    )
    parser.add_argument(
        "-l", "--location", default="Melbourne, Australia", help="Search location"
    )
    parser.add_argument(
        "-n",
        "--count",
        type=int,
        help="Number of jobs to scrape (overrides the adaptive --since-last default)",
    )
    parser.add_argument(
        "-p", "--profiles", default="profiles", help="Path to directory containing profile JSON files"
    )
    parser.add_argument(
        "-m", "--model", default="llama3.2", help="Ollama model to use"
    )
    parser.add_argument(
        "-t", "--template", default="cover_letter_template.tex", help="LaTeX template path"
    )
    parser.add_argument(
        "-o", "--outdir", default="output", help="Directory to output generated files"
    )
    parser.add_argument(
        "--min-score", type=int, default=70, help="Minimum fit score threshold (0-100) to render cover letter"
    )
    parser.add_argument(
        "--config", default=None, help="Optional JSON file configuring evaluate, cover_letter, and cv_customise stages"
    )
    parser.add_argument(
        "--skip-scrape", action="store_true", help="Skip scraping and process existing pending jobs in DB"
    )
    date_filter_group = parser.add_mutually_exclusive_group()
    date_filter_group.add_argument(
        "--since-last",
        action="store_true",
        help="Fetch postings since the last successful scrape",
    )
    date_filter_group.add_argument(
        "--since-date",
        type=parse_start_date,
        metavar="YYYY-MM-DD",
        help="Fetch postings posted or updated on or after this UTC date",
    )

    args = parser.parse_args()

    if not os.path.exists(args.profiles):
        print(f"❌ Profiles directory '{args.profiles}' not found.")
        sys.exit(1)

    print("🚀 Starting JobMatch Pipeline...")

    # Step 1: Initialize database schema
    init_db()

    # Step 2: Scrape jobs unless skipped
    if not args.skip_scrape:
        last_fetch_timestamp = None
        if args.since_last:
            try:
                last_fetch_timestamp = load_last_fetch_timestamp(
                    args.search, args.location, DEFAULT_STATE_FILE
                )
            except OSError as error:
                print(f"⚠️ Could not load incremental state: {error}")
        start_date = (
            start_of_utc_day(last_fetch_timestamp)
            if last_fetch_timestamp is not None
            else args.since_date
        )
        results_wanted = resolve_results_wanted(args.count, last_fetch_timestamp)
        run_linkedin_scraper(
            search_term=args.search,
            location=args.location,
            results_wanted=results_wanted,
            start_date=start_date,
            state_file=DEFAULT_STATE_FILE,
        )

    # Step 3: Run pipeline for pending database records through multi-profile evaluator
    try:
        pipeline_config = (
            PipelineConfig.from_file(args.config)
            if args.config
            else PipelineConfig.from_mapping(
                {
                    "evaluate": {"model": args.model},
                    "cover_letter": {"model": args.model},
                    "cv_customise": {"model": args.model, "enabled": False},
                }
            )
        )
    except (OSError, ValueError, ConfigurationError) as error:
        parser.error(f"Invalid pipeline configuration: {error}")

    run_pipeline(
        profiles_dir=args.profiles,
        model=args.model,
        template_path=args.template,
        output_dir=args.outdir,
        min_score=args.min_score,
        pipeline_config=pipeline_config,
    )

    print("\n🎉 Pipeline run complete!")


if __name__ == "__main__":
    main()
