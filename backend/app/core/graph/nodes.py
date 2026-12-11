import json
import re
import requests
from datetime import datetime
from json import JSONDecodeError
from urllib.parse import urlsplit
from app.core.models.resume_state import ResumeState
from app.core.utils.pdf import extract_text_from_pdf
from langchain_google_genai.chat_models import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from app.core.config import settings
from app.core.utils.prompts import extract_profile
from app.core.utils.llm import response_text

# Lazy-load LLMs to avoid blocking app startup
_llm_google = None
_llm_groq = None

def get_llm_google():
    global _llm_google
    if _llm_google is None:
        if not settings.GOOGLE_API_KEY:
            raise RuntimeError("Google Gemini is not configured: GOOGLE_API_KEY is missing.")
        _llm_google = ChatGoogleGenerativeAI(
            model="gemini-3.5-flash-lite",
            temperature=0.0,
            api_key=settings.GOOGLE_API_KEY
        )
    return _llm_google

def get_llm_groq():
    global _llm_groq
    if _llm_groq is None:
        if not settings.GROQ_API_KEY:
            raise RuntimeError("Groq ATS scoring is not configured: GROQ_API_KEY is missing.")
        _llm_groq = ChatGroq(
            model="openai/gpt-oss-120b",
            temperature=0.0,
            api_key=settings.GROQ_API_KEY
        )
    return _llm_groq


def parse_json_response(response, node_name: str) -> dict:
    raw = response_text(response).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        value = json.loads(cleaned)
    except JSONDecodeError as exc:
        raise RuntimeError(
            f"{node_name} returned invalid JSON at character {exc.pos}: {exc.msg}."
        ) from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{node_name} returned JSON of type {type(value).__name__}; expected an object.")
    return value

def ingest_resume(state: ResumeState):
    text = extract_text_from_pdf(state["raw_pdf_path"])
    profile = extract_profile(text)
    return {
        "raw_text": text,
        "candidate_name": profile.get("name") or "Candidate",
        "candidate_email": profile.get("email") or "",
        "candidate_phone": profile.get("phone") or "",
        "iteration": 0,
        "current_date": datetime.now().strftime("%Y-%m-%d"),
        "recommendations": [],
        "job_openings": [],
        "email_draft": "",
        "errors": [],
        "warnings": []
    }

def detect_sections(state: ResumeState):
    prompt = """
Split the resume into sections: header, skills, experience, projects, education, certifications.
Resume:
{raw_text}

Return JSON only.
""".format(raw_text=state.get("raw_text", ""))
    resp = get_llm_google().invoke(prompt)
    return {"sections": parse_json_response(resp, "Section detection")}

def extract_entities(state: ResumeState):
    prompt = """
Extract entities: languages, frameworks, tools, databases, domains.
Sections:
{sections}

Return JSON only.
""".format(sections=state.get("sections", {}))
    resp = get_llm_google().invoke(prompt)
    return {"entities": parse_json_response(resp, "Entity extraction")}

def infer_signals(state: ResumeState):
    prompt = """
Infer signals: seniority_level, role_bias, project_quality, impact_strength.
Entities: {entities}
Sections: {sections}

Return JSON only.
""".format(entities=state.get("entities", {}), sections=state.get("sections", {}))
    resp = get_llm_google().invoke(prompt)
    return {"signals": parse_json_response(resp, "Signal inference")}

def evaluate_resume(state: ResumeState):
    prompt = """
Critically evaluate.
Signals: {signals}
Return JSON: strengths, weaknesses, missing_elements, improvement_advice
""".format(signals=state.get("signals", {}))
    resp = get_llm_google().invoke(prompt)
    return {"evaluation": parse_json_response(resp, "Resume evaluation")}

def ats_scoring(state: ResumeState):
    prompt = """
    You are a strict ATS scoring engine.

    Job role: {job_role}
    Level: {job_level}
    Current date: {current_date}

    Resume text:
    {raw_text}

    Score 0-100. Be harsh.
    Return ONLY JSON:
    {{
      "score": <int 0-100>,
      "breakdown": {{"skills": <0-40>, "domain": <0-20>, "role": <0-20>, "completeness": <0-10>}},
      "missing_keywords": ["..."],
      "penalty_reason": "short reason or empty"
    }}
    """.format(
        job_role=state.get("job_role", ""),
        job_level=state.get("job_level", ""),
        current_date=state.get("current_date", ""),
        raw_text=state.get("raw_text", "")
    )

    resp = get_llm_groq().invoke(prompt)
    raw = response_text(resp).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    cleaned = cleaned.strip()

    try:
        data = json.loads(cleaned)
        if not isinstance(data, dict):
            raise ValueError("result must be a JSON object")
        score = int(data.get("score", 0))
        if score < 0 or score > 100:
            raise ValueError("score must be between 0 and 100")
    except (JSONDecodeError, TypeError, ValueError) as exc:
        raise RuntimeError(f"ATS scoring returned an invalid result: {exc}.") from exc
    return {"ats_score": score, "ats_breakdown": data}

def refine_resume(state: ResumeState):
    iteration = state.get("iteration", 0) + 1
    max_iter = 3
    if iteration > max_iter:
        return {
            "iteration": iteration,
            "next_action": "FINAL"   
        }

    prompt = """
Improve resume for {job_role} {job_level}.
Score: {ats_score}
Breakdown: {ats_breakdown}

Rewrite raw text to fix gaps.
Return only the new raw_text string.
""".format(
        job_role=state.get("job_role", ""),
        job_level=state.get("job_level", ""),
        ats_score=state.get("ats_score", 0),
        ats_breakdown=state.get("ats_breakdown", {})
    )
    new_text = response_text(get_llm_groq().invoke(prompt)).strip()
    return {
        "raw_text": new_text,
        "iteration": iteration,
        "recommendations": state.get("recommendations", []) + [f"Refined iteration {iteration}"]
    }

def _search_rapidapi_jobs(query: str) -> list:
    url = "https://jsearch.p.rapidapi.com/search"
    params = {"query": query, "page": "1", "num_pages": "3"}
    headers = {
        "X-RapidAPI-Key": settings.RAPID_API_KEY,
        "X-RapidAPI-Host": "jsearch.p.rapidapi.com"
    }
    response = requests.get(url, headers=headers, params=params, timeout=15)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data", []), list):
        raise ValueError("RapidAPI returned an invalid job-search response.")
    return [
        {
            "title": job.get("job_title"),
            "company": job.get("employer_name"),
            "link": job.get("job_apply_link"),
            "source": "RapidAPI JSearch",
            "result_type": "job_listing",
        }
        for job in payload.get("data", [])[:3]
        if isinstance(job, dict)
        and job.get("job_title")
        and _is_http_url(job.get("job_apply_link"))
    ]


def _is_http_url(value: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc) and not parsed.username and not parsed.password


def _search_tavily_jobs(query: str) -> list:
    response = requests.post(
        "https://api.tavily.com/search",
        json={
            "api_key": settings.TAVILY_API_KEY,
            "query": f"{query} jobs hiring",
            "topic": "general",
            "search_depth": "basic",
            "max_results": 3,
        },
        timeout=15,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("results", []), list):
        raise ValueError("Tavily returned an invalid search response.")
    return [
        {
            "title": result.get("title"),
            "company": "",
            "link": result.get("url"),
            "description": result.get("content", ""),
            "source": "Tavily web search",
            "result_type": "web_result",
        }
        for result in payload.get("results", [])[:3]
        if isinstance(result, dict)
        and result.get("title")
        and _is_http_url(result.get("url"))
    ]


def fetch_job_openings(state: ResumeState):
    query = f"{state.get('job_role', '')} {state.get('job_level', '')} India"
    jobs = []
    warnings = list(state.get("warnings", []))
    errors = []

    if settings.RAPID_API_KEY:
        try:
            jobs.extend(_search_rapidapi_jobs(query))
        except (requests.RequestException, ValueError) as exc:
            message = f"RapidAPI job search unavailable: {exc}"
            warnings.append(message)
            errors.append(message)
    else:
        warnings.append("RapidAPI job search skipped: RAPID_API_KEY is not configured.")

    if settings.TAVILY_API_KEY:
        try:
            jobs.extend(_search_tavily_jobs(query))
        except (requests.RequestException, ValueError) as exc:
            message = f"Tavily job search unavailable: {exc}"
            warnings.append(message)
            errors.append(message)
    else:
        warnings.append("Tavily supplemental search skipped: TAVILY_API_KEY is not configured.")

    unique_jobs = []
    seen_links = set()
    for job in jobs:
        link = job.get("link")
        normalized_link = link.rstrip("/") if isinstance(link, str) and link else None
        if normalized_link and normalized_link in seen_links:
            continue
        if normalized_link:
            seen_links.add(normalized_link)
        unique_jobs.append(job)

    result = {
        "job_openings": unique_jobs,
        "jobs_fetched": True,
        "warnings": warnings,
    }
    if errors:
        result["job_error"] = "; ".join(errors)
    return result

def draft_email(state: ResumeState):
    if state.get("ats_score", 0) < 80:
        return {"email_draft": "Score too low or no jobs — no draft", "emails_drafted": state.get("emails_drafted", 0) + 1}

    job = next(
        (
            opening
            for opening in state.get("job_openings", [])
            if opening.get("result_type") == "job_listing"
            and opening.get("company")
        ),
        None,
    )
    if job is None:
        return {
            "email_draft": "No structured job listing with an employer name was available for an outreach draft.",
            "emails_drafted": state.get("emails_drafted", 0) + 1,
        }

    prompt = """
Draft short email for {job_role} at {company}.

Subject, greeting, 2-3 sentences why fit, attach resume, closing.
""".format(job_role=state.get('job_role', ''), company=job.get('company', 'this company'))
    resp = get_llm_groq().invoke(prompt)
    return {"email_draft": response_text(resp).strip(), "emails_drafted": state.get("emails_drafted", 0) + 1}

def generate_final_output(state: ResumeState):
    prompt = """
Summarize resume optimization.

Score: {ats_score}
Breakdown: {ats_breakdown}
Recommendations: {recommendations}
Jobs: {job_openings}
Email draft: {email_draft}

Return concise markdown report.
""".format(
        ats_score=state.get("ats_score", 0),
        ats_breakdown=state.get("ats_breakdown", {}),
        recommendations=state.get("recommendations", []),
        job_openings=state.get("job_openings", []),
        email_draft=state.get("email_draft", "none")
    )
    resp = get_llm_google().invoke(prompt)
    return {"final_output": response_text(resp).strip()}
