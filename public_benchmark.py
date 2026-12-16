"""Read-only public result benchmark. Run python public_benchmark.py --help."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing

from recruiting.evidence_metrics import analyze
from recruiting.public_evidence import canonical_profile_url


def job_inputs(job_id):
    path = Path(os.getenv("RECRUITING_DB", "data/recruiting.sqlite3")).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT payload FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise ValueError("Job ID not found")
    job = json.loads(row[0])
    if not job.get("approved"):
        raise ValueError("This job has no approved search terms")
    terms = job["role"].get("search_terms") or []
    aliases = re.split(r"\s+OR\s+", terms[0], flags=re.I) if terms else []
    settings = job["settings"]
    location = (settings.get("city") or "").strip() or (settings.get("country") or "").strip()
    saved = [dict(url=x.get("url"), title=x.get("title"), snippet=x.get("evidence"))
             for x in job.get("discovery", [])]
    return aliases, [location], saved


def clean_terms(terms):
    return [s.strip(' "()') for s in terms if s.strip(' "()')]


def query_for(roles, locations):
    if not roles or not locations:
        raise ValueError("Provide a role and location or an approved job with both")
    for value in (roles[0], locations[0]):
        if re.search(r'["\r\n]|\bsite:', value, re.I):
            raise ValueError("Use plain search terms without operators")
    return f'site:linkedin.com/in/ "{roles[0]}" {locations[0]}'


def read_rows(path):
    content = path.read_text(encoding="utf-8-sig").strip()
    if not content:
        raise ValueError("Empty result file")
    if content.startswith("["):
        return json.loads(content)
    return [json.loads(line) for line in content.splitlines() if line.strip()]


def measure(rows, roles, locations):
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            raise ValueError(f"Expected a URL field at row {i}")
        for field in ("title", "snippet", "location"):
            if row.get(field) is not None and not isinstance(row[field], str):
                raise ValueError(f"Expected text in {field} at row {i}")
    profiles = analyze(rows, roles, locations)
    valid = sum(bool(canonical_profile_url(row["url"].strip())) for row in rows)
    metrics = dict(rows=len(rows), invalid_urls=len(rows)-valid, duplicates=valid-len(profiles),
                   unique_profiles=len(profiles))
    for field in ("name", "headline", "role_title", "role_text", "location_match",
                  "date_range", "about", "dated_job", "job_role", "current_role"):
        metrics[field] = sum(bool(p[field]) for p in profiles)
    for field in ("role_title", "current_role"):
        metrics[field + "_and_location"] = sum(p[field] and p["location_match"] for p in profiles)
    return metrics, profiles


def brave_results(query: str, limit: int) -> list[dict]:
    """Fetch at most ten pages of raw web results, keeping duplicates in order."""
    import json
    import os
    from http.client import HTTPException
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    if not isinstance(query, str) or not query.strip():
        raise RuntimeError("Provide a nonempty search query.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise RuntimeError("The result limit must be an integer between 1 and 100.")
    key = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise RuntimeError("Set BRAVE_SEARCH_API_KEY to a valid Brave Search API key.")

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = build_opener(NoRedirect())
    base = "https://api.search.brave.com/res/v1/web/search?"
    count = min(limit, 20)  # Changing the page size shifts the next offset.
    results = []
    for offset in range(10):
        params = urlencode({"q": query, "count": count, "offset": offset,
                            "text_decorations": "false", "spellcheck": "false",
                            "result_filter": "web"})
        request = Request(base + params, headers={"Accept": "application/json"})
        request.add_unredirected_header("X-Subscription-Token", key)
        try:
            with opener.open(request, timeout=20) as response:
                if response.status != 200:
                    raise RuntimeError(f"Brave Search failed (HTTP {response.status}).")
                page = json.load(response)
        except HTTPError as exc:
            exc.close()
            raise RuntimeError(f"Brave Search failed (HTTP {exc.code}).") from None
        except (OSError, HTTPException, ValueError, RecursionError):
            raise RuntimeError("Brave Search request failed or returned invalid JSON.") from None

        if not isinstance(page, dict) or page.get("error") or page.get("type") == "ErrorResponse":
            raise RuntimeError("Unexpected Brave Search response.")
        meta = page.get("query")
        if meta is not None and not isinstance(meta, dict):
            raise RuntimeError("Invalid Brave Search query metadata.")
        more = (meta or {}).get("more_results_available")
        if more is not None and type(more) is not bool:
            raise RuntimeError("Invalid Brave Search pagination flag.")
        web = page.get("web")
        if web is None and more is False:
            break
        if not isinstance(web, dict) or not isinstance(web.get("results"), list):
            raise RuntimeError("Missing or malformed Brave web results.")
        for row in web["results"]:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("title", "url")):
                raise RuntimeError("Malformed Brave web result.")
            snippet = row.get("description")
            if snippet is not None and not isinstance(snippet, str):
                raise RuntimeError("Malformed Brave web result description.")
            results.append({"title": row["title"], "url": row["url"], "snippet": snippet or ""})
            if len(results) == limit:
                return results
        if more is False or (not web["results"] and more is None):
            break
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--job-id", help="Read approved terms and saved links from an existing job")
    p.add_argument("--role", action="append", help="Occupation. Repeat to add evidence aliases")
    p.add_argument("--location", action="append", help="Place. Repeat to add local spellings")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--input", type=Path, help="Local JSON array or JSONL of search results")
    source.add_argument("--brave", action="store_true", help="Use Brave Search API credits explicitly")
    p.add_argument("--limit", type=int, default=100, help="Raw results to examine before deduplication")
    p.add_argument("--output", type=Path, help="Save a new, private JSON report including profile links")
    args = p.parse_args()
    if args.limit < 1:
        p.error("Limit must be positive")
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        p.error("Choose an unused output path in an existing directory")
    try:
        aliases, places, saved = job_inputs(args.job_id) if args.job_id else ([], [], [])
        roles = clean_terms(args.role or aliases)
        locations = clean_terms(args.location or places)
        query = query_for(roles, locations)
        if args.input:
            label, rows = "file", read_rows(args.input)
        elif args.brave:
            label, rows = "Brave Search API", brave_results(query, args.limit)
        elif args.job_id:
            label, rows = "saved citations", saved
        else:
            p.error("Use --input, --job-id or --brave")
        metrics, profiles = measure(rows[:args.limit], roles, locations)
        result = dict(source=label, requested_rows=args.limit, query_template=query,
                      role_aliases=roles, location_aliases=locations, counts=metrics)
        if args.output:
            fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(dict(result, profiles=profiles), out, indent=2, ensure_ascii=False)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ValueError, RuntimeError, OSError, sqlite3.Error, KeyError) as error:
        p.error(str(error))


if __name__ == "__main__":
    main()
