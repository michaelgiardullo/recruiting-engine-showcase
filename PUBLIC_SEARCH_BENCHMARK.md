# Public search benchmark

Run from the project root with Python 3.10 or newer. This diagnostic measures which fields a search source returns. It never signs in to LinkedIn, opens profiles, connects to ChatGPT, scores people, or changes the recruiting database.

## Check an existing job locally

```bash
python public_benchmark.py --job-id JOB_ID
```

The database opens read-only. Set RECRUITING_DB to override the usual data/recruiting.sqlite3 path. The first approved occupational group supplies role aliases. The first alias and the configured city or country form the proposed search. This mode examines whatever citations and evidence the job retained. It cannot reconstruct discarded snippets or the historical search response.

## Check a separate result sample

```bash
python public_benchmark.py --input sample.jsonl --role "project manager" --location Tokyo --location 東京
```

The example terms reproduce one experiment. For a real job, use its approved aliases by passing --job-id instead of --role and --location. Repeat --role or --location to supply aliases instead of the job values. Only the first role and location enter a new query. All aliases count when checking returned text.

Supply a JSON array or one JSON object per line. Each row needs a url. Optional text fields are title, snippet and location. Put only the indexed result text in snippet. Keep queries and metadata separate. Example with fictional values follows.

```json
{"url":"https://jp.linkedin.com/in/example-test/ja","title":"Example Name - Designer","location":"Osaka","snippet":"Designer at Example Studio"}
```

The default sample contains up to 100 rows before deduplication. Use --limit for another sample size. By default only aggregate counts and search parameters print. Use --output data/review.json for a new local report containing public professional fields and links. Keep real samples and reports out of git. Use sources and storage permitted for your work.

## Optional Brave Search API test

```bash
python public_benchmark.py --job-id JOB_ID --brave
```

Only --brave invokes the external API. It needs BRAVE_SEARCH_API_KEY in the environment and can consume credits. Only the proposed public query goes to the search service. No automatic fallback is enabled. The benchmark caps this API test at 100 rows per run, up to ten pages. See [Brave web search parameters](https://api-dashboard.search.brave.com/api-reference/web/search/get). A short page, overlap, omitted descriptions and an error are different outcomes. A request error exits unsuccessfully. This provider was tested with mocked responses only.

## Interpreting evidence

- Invalid URLs include non-profile pages. Locale suffixes such as /en and /ja share a profile key. Ranks retain the original result positions.
- Role in headline is a literal occupational phrase match. Role in text includes a mention anywhere, possibly in a past position.
- Location requires a supplied location field, an explicit location label or an indexed profile header. A city mentioned in a school or employer name is insufficient.
- A date range anywhere may refer to education. Dated employment requires an Experience section with an adjacent title, employer and date range. Open-ended means the indexed dates say Present or an equivalent. It cannot establish the person's employment today.
- The richer extraction recognizes Markdown profile headers and English, Japanese and French section markers. A plain search snippet may provide no structured work history. Missing fields remain unknown. Neither overlap nor a count of titles establishes suitability against a JD.

## Tests

```bash
python -m unittest discover -s tests -p 'test_*benchmark.py'
python -m unittest discover -s tests -p 'test_evidence_metrics.py'
```
