import argparse
from collections import Counter

from app.core.config import settings
from app.core.graph.nodes import fetch_job_openings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check JSearch and Tavily configuration or run a live job-search smoke test."
    )
    parser.add_argument("--role", default="Software Engineer", help="Target role to search for.")
    parser.add_argument("--level", default="Mid-level", help="Target seniority level.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Send one search request to each configured provider; this may use API quota.",
    )
    args = parser.parse_args()

    configured = {
        "RapidAPI JSearch": bool(settings.RAPID_API_KEY),
        "Tavily": bool(settings.TAVILY_API_KEY),
    }
    for provider, is_configured in configured.items():
        print(f"{provider}: {'configured' if is_configured else 'missing API key'}")

    if not args.live:
        print("No provider requests were made. Add --live to run the smoke test.")
        return 0

    missing = [provider for provider, is_configured in configured.items() if not is_configured]
    if missing:
        print(f"Cannot test both providers; configure keys for: {', '.join(missing)}.")
        return 2

    result = fetch_job_openings({"job_role": args.role, "job_level": args.level})
    for warning in result.get("warnings", []):
        print(f"Warning: {warning}")

    if result.get("job_error"):
        print(f"Provider request failed: {result['job_error']}")
        return 1

    jobs = result.get("job_openings", [])
    if not jobs:
        print("Both providers responded without errors, but returned no usable results.")
        print("Try a broader role or seniority level.")
        return 1

    counts = Counter(job["source"] for job in jobs)
    for provider in ("RapidAPI JSearch", "Tavily web search"):
        print(f"{provider}: {counts.get(provider, 0)} usable result(s)")

    for job in jobs:
        company = f" — {job['company']}" if job.get("company") else ""
        print(f"- [{job['source']}] {job['title']}{company}: {job['link']}")

    print(f"Smoke test passed for {args.role} ({args.level}); {len(jobs)} result(s) returned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
