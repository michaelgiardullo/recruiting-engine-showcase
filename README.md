# Recruiting Engine — Portfolio Showcase
> Archived engineering showcase. This repository contains source code and fictional fixtures only. No real candidate records, connection lists, PDFs, credentials, personal configuration or original Git history are included. The project is not an active recruiting service. LinkedIn automation is not a supported collection workflow; use manually supplied, authorized candidate files. Live model behavior was not verified for this snapshot.

## Architecture

```mermaid
flowchart LR
  JD[Job description] --> API[FastAPI / Pydantic]
  PDF[Authorized PDFs and exports] --> PARSE[Local evidence extraction]
  PARSE --> DB[(SQLite)]
  API --> DB
  DB --> RET[Semantic and keyword retrieval]
  RET --> REVIEW[Human-reviewed evidence matching]
  REVIEW --> REPORT[HTML / Excel report]
  API --> REVIEW
```

Local-only FastAPI / Pydantic / SQLite app. ChatGPT subscription sign-in, no API key, no paid API fallback. Start with `bash start.sh`, open http://127.0.0.1:8765, choose Continue with ChatGPT and consent to plan usage. Eligible accounts and models only. Account-specific usage limits apply; the app stops a batch at the first error. If no access is granted, use Settings → Try fictional demo to verify the workflow without inference.

1. Upload PDF, DOCX or text (legacy DOC requires local LibreOffice if supported by the existing extractor). Add title, city, country and languages if desired.
2. Select English or Japanese output, analyze the JD, review and approve the generated search terms, and set the maximum number of unique public candidates (default 50). Click Find public candidates to accumulate distinct cited occupational profiles using a short editable query derived from the first approved occupational search group of the current JD and its configured location. No occupation, industry, or location is hard-coded into public query generation. Older jobs should have their first group checked and edited if necessary. Industry and specialist skills are evaluated against the JD rather than required for discovery. Cached search is incomplete and stops at the configured limit, an empty initial batch, three batches without new occupational leads after progress, cancellation, or error. The last public search trace is stored locally with the job and exposes the requested query, reported web-search actions and sources, citation counts, parser rejections and model text (bounded; no credentials). A public-only LinkedIn profile site restriction is appended to the discovery query. No direct LinkedIn requests or live browsing fallback. ChatGPT returns cited occupational leads from cached public web search in batches of up to 20 in the app. Each batch is saved locally in discovery order. No individual JD assessment runs during discovery or collection. Collect profile text or PDFs and analyze the ready profiles together. Unavailable profiles remain unscored and outside the ranked report.
3. Review candidate results. Select the name or score to expand a row and inspect the evidence. **Copy & open** copies a suggested PDF filename and opens the profile in a new tab. **Copy filename** leaves the tab unchanged. Use LinkedIn's Save to PDF manually and paste into the full filename field if the browser prompts for a name. For example, a profile named Jane Doe on December 12, 2026 uses `2026-12-12-jane_doe.pdf`. The suggestion uses the browser's local date, preserves Japanese text and appends `-2`, `-3` and so on for duplicate names in that search. If clipboard access fails, select the displayed filename and copy manually.
4. For manual imports, choose **Downloaded PDFs / batch analysis** to jump past the list. Select the exported files together, confirm authorization and choose **Analyze PDF batch**. Default browser filenames still work. The app matches the PDF contents to the candidate, asks about uncertain matches and retains any historical scores from older searches. Use **Back to results** to review the updated records. The clipboard suggestion is independent of the stored download name.

Inspect the primary semantic JD evidence score, separate Python keyword-coverage indicator, supporting evidence, and language flags. Python matches literal phrases and grouped aliases locally before sending the matching concepts to ChatGPT in the same profile-analysis request. The keyword indicator is not a mandatory filter or hiring score; semantic evidence can match without literal keywords. For bilingual alias groups, regenerate older JD analyses. Original profile text can support conservative written-language hints; cached paraphrases cannot establish proficiency. Review individual records yourself. Open the source profile for manual outreach. No automated outreach.

## Team connections

Open **Connections** in Recruiter mode. Unzip the LinkedIn archive locally and import just **Connections.csv** (UTF-8, up to 20 MB). Select multiple CSV files together to combine lists. Use a distinct name for each teammate and reuse that name for updates. Only use exports approved for this purpose. Anyone with access to this local database can see the catalogue.

Search by name, position or employer and filter by teammate. **Open profile** opens one link in your browser using your own LinkedIn access. Imports and searches run locally without profile visits, ChatGPT calls or changes to job rankings. Imported job details may be historical. A name and link alone cannot establish JD fit.

The importer locates the header after any notes. It accepts First Name and Last Name (or Name), URL and Connected On, with optional Position and Company. Dates are displayed as supplied. It ignores email, reports unusable rows, and matches profiles by canonical LinkedIn URL. Each list retains its own connection dates and previously imported job details when a later file omits them. Imports are additive, so removed connections can remain in old lists. Filter by teammate and use **Remove this list** to clear their data, including entries outside the search filter. Other lists and job records remain intact.

## Optional zero-model-call People search preview

The signed-in LinkedIn search opens a short editable query instead of requiring all three quoted groups. Manually select and copy permitted visible search-result cards into the preview box. Python recognizes common name/connection-degree markers, extracts headlines and current/past/summary snippets, and shows literal search-group and related-keyword matches without calling ChatGPT. Recruiting terms in a headline are flagged, not a rejection rule. If rich clipboard data supplies an unambiguous individual profile link, it is clickable; otherwise locate the name in the original tab. Preview entries accumulate until cleared, switching jobs, or refreshing; they are not candidate records or final JD scores. Check for missed cards and verify the actual role. No automated browser access, scraping, or network request to LinkedIn is made by the preview. The real clipboard layout needs live testing.

## Reviewing JD evidence

The app numbers passages before the single JD analysis request. ChatGPT cites the passages and the app copies the original text into the requirements list. This keeps Japanese evidence intact even when the PDF wraps a word across lines or the summary is in English.

Open **View JD requirements and keywords** to compare the interpretation with its source. A warning above the search terms lists requirements with missing or invalid citations. Those requirements stay out of scoring. If none can be matched, the uploaded text stays in the editor and no search is saved.

## How PDF imports work

- The name comes from the prominent first-page heading when available. Wrapped contact links are checked against the PDF's embedded links locally. The importer asks for confirmation if the evidence conflicts.
- Each job keeps the original PDF bytes in SQLite. Result cards show the download name, for example `jane_doe.pdf`, `jane_doe-2.pdf`, `jane_doe-3.pdf`. Different people can have the same name. The original files in Downloads stay untouched.
- Repeating a file or re-exporting the same profile with unchanged text skips analysis and storage. Imports also consolidate matching legacy copies in the same job, preserving prior scores and known contact details. Conflicting profile links stay separate.
- A changed PDF for the same profile link updates that record and keeps its saved filename. A PDF without a reliable link may require manual confirmation. Supply a verified link when available so future versions can be matched.

## Sign-in and storage

Models are loaded from the signed-in account. Tokens live in `~/.config/recruiting-engine/chatgpt.json` with owner-only permissions; do not share this file. Ordinary restarts should retain the saved session; temporary refresh errors preserve credentials, while confirmed invalid or revoked refresh tokens require reauthorization. Sign out revokes the active renewable session if reachable. The app binds only to 127.0.0.1:8765. Existing database and .env are preserved when applying the update. Existing API/Ollama jobs remain readable but cannot make new inference requests.

The OAuth flow uses the documented local-app dynamic client registration, PKCE, state, nonce, verified ID token, plan-use scopes, OAuth refresh, and streaming Responses requests. No browser password, cookies, or API key. The HTTPS Responses endpoint is still used, but authentication and billing are via your ChatGPT plan. Live sign-in requires your account and consent and has not been verified in this environment. Use only candidate data your employer permits you to send to this service. Scores reflect evidence of listed professional criteria, not suitability or automated hiring decisions. Language and location are separate flags; no sensitive attributes are scored.

OpenAI docs: https://developers.openai.com/siwc/token-sharing-open-source

Tests: `python -m pip install -r requirements-dev.txt`, then `python -m pytest -q`.

### Recovering public search results
All cited profile links remain visible even when evidence cannot be parsed. Recover saved citations reuses explicit name/role information in indexed citation titles without a model call; it never guesses names from URLs or invents a score. Title-only evidence is incomplete and must be verified by the recruiter.


## Search descriptions and profile PDFs

Enter an optional **Search description** with the JD. This local label appears in **My searches** and in the PDF destination picker. Use **Add description** or **Edit description** inside an existing search. Labels stay outside the JD and scoring instructions.

1. Use **LinkedIn → Sign in** to sign in directly in the app’s headless Chromium viewer. The account shown belongs to that persistent browser. If the viewer cannot confirm the saved session when you open a profile, finish sign-in or verification there and choose **Continue to candidate**. The selected search and profile stay in place. The login is separate from ChatGPT and your desktop browser.
2. For public results, choose **Open profile** under **Save profile PDFs** on the progress screen. For an imported connection, use **Connections → Save profile PDFs**, choose a search, then choose **Open profile**. Inspect the profile and click **Save PDF**. This requests the native PDF once, stores the original in the selected search and closes that tab. The next profile opens only on your click. PDFs are stored as SQLite blobs in `data/recruiting.sqlite3` by default (`RECRUITING_DB` overrides this). Chromium uses a temporary download during transfer. No separate PDF folder is required.
3. Use **Choose saved PDFs** for one or many files. Alternatively, in a browser supporting directory selection, choose **Watch PDF folder** before saving. Select a dedicated folder for authorized profiles. While the dialog is open the app checks new or changed PDFs at that folder's top level. It ignores files already there at setup. Switching searches or closing the dialog stops monitoring. Use the file chooser to recover missed files.
4. For file imports the app checks identity locally and stores the original PDF in the chosen search. A single matching profile URL is required. Ambiguous, unreadable or out-of-list files stay unassigned. An existing PDF or previously saved page in this search is protected. **Enrich with PDF** is a separate advanced option for intentional reassessment.
5. Choose **Review batch** to preselect the pending files in this list. Review your selection, confirm permission and choose **Analyze**. Only this last step sends evidence to ChatGPT. Resume pending files from **My searches**. After successful analysis the app attempts local indexing. Other JDs can retrieve saved evidence without downloading the PDF again.
6. **All sources** combines connections and public candidates in one ranking. Overlap is labeled **Connection + Public** and ranked once. **Add connections to ranking** can retrieve previously saved matches for a job without collecting more profiles.

For a new public search choose limits for connections, saved public profiles and new public leads. Use **Open profile** and **Save PDF** for each new result, then select the profiles for ChatGPT review. **Enrich with PDF** opens the optional file importer. Unchanged PDFs and existing reviews are retained. A different JD needs a new assessment.

For public searches, only proceed with permission. LinkedIn prohibits automated copying and can limit access even when signed out. Install the Chromium runtime with `.venv/bin/python -m playwright install chromium` if needed. Profile discovery uses cached web search. Only the verified app browser opens a selected profile for PDF export. There is no signed-out fallback. Signed-in bulk collection is disabled. Stop if LinkedIn displays an access warning. External links can open your own browser and use its login. ChatGPT sign-in is independent.

## Saved profile pages and the recruiter report

When authorized to process a profile, you can use a manually saved UTF-8 HTML
file in Stage 4. Expand the relevant sections before saving it. The local
parser reads text in the main content, ignores scripts and common navigation,
and does not retrieve linked resources. Collapsed or unloaded details may be
missing. Check the candidate and remove unrelated or private content. **Save
reviewed text only** queues the text for later selection. The original HTML
is discarded. Existing saved sources are protected.

Stage 5 includes completed PDF and reviewed-page analyses for the current
search, independent of the visible Stage 3 filters. Pending, failed and
unreviewed profiles are excluded. The report ranks current job evidence
scores from highest to lowest with equal scores sharing a rank. It does not
re-analyze profiles or contact LinkedIn.

Use **Download recruiter report (.zip)** and extract the whole folder.
Open Report.html in a browser or Candidates.xlsx in Excel. The Ranking and
Evidence sheets show stored scores, changes and criterion-level evidence.
Keep the profiles folder alongside both files. It holds the analyzed PDFs and
reviewed plain text. Only explicit LinkedIn links need a connection.
Treat the entire ZIP as confidential and share only with authorized reviewers.

## Reasoning effort

Under **Advanced settings**, choose the model and separate thinking levels for JD extraction, public search and profile analysis. Each model remembers its own choices in this browser. JD extraction starts at Extra high when offered, then High or Model default. Profile analysis starts at Low when offered, otherwise Model default. Public search uses the previously selected shared level or Model default. These settings influence reasoning effort and cannot guarantee a particular usage rate.

Each search saves its own choices. **View JD & settings** shows the settings that were used. Older searches keep their original shared level. JD extraction uses one structured request with numbered passages. Local checks resolve requirement references to source text before saving the rubric. References that fail to resolve are flagged and excluded.

## Local semantic search and evidence retrieval

1. On the Mac running the engine, open Ollama and run `ollama pull qwen3-embedding:0.6b` once. Keep Ollama open while searching. The embedding client uses only the loopback address on port 11434. The public search and current reports work independently.
2. Use **Connections → Save profile PDFs** to queue original files for the selected search. Existing local text stays available for historical records.
3. In Recruiter mode choose **Find candidates** to search across all available saved profile text first. Choose independent maxima for connections, saved public profiles and new public profiles. Each starts at 50. Zero skips a source. Saved matches are grouped by current list membership using the profile URL, so a public find that is also a connection counts once under connections. The external saved pool includes other saved profiles outside the connection lists. An imported URL without text remains eligible for collection. The app filters saved URLs locally before filling the public target. Public search may exhaust the available evidence early. A saved match is a local shortlist reference with no prior JD score. Use **Import candidate PDFs** for new public leads and select the saved and newly collected people you want to review together. Imported public profiles retain their source in the local database. They are indexed automatically on the next saved search for another job. Only full source text is eligible, never a public summary alone. Keep the source job to retain those files.
4. Choose **Search saved profiles** on a new or saved job for local retrieval alone. A new JD uses the normal ChatGPT requirements step. Retrieval uses Ollama locally. Set saved public profiles to zero to search connections alone. Name-only contacts are counted separately. Existing pages and identified PDFs in other searches are available without a new download. This includes queued PDFs with a confident local identity check. Uncertain files stay in their original queue. Short public snippets, prior AI summaries and retrieved review copies never supply the index.
5. Inspect passages, select people, confirm permission and choose **Analyze selected**. Only selected profiles go to ChatGPT. It receives the same contact-redacted full text used for detailed review plus the retrieved passages grouped by requirement. Its quotes are checked against the source. Successful results join the existing browser and Excel reports as profile text, with a separate text snapshot for that JD. The source job keeps any original PDF. Deleting a source removes its cached vectors. Removing the last list for a connection removes its attachment. Independent job snapshots persist until you delete those jobs.

**Index saved profiles** in **Connections** builds the local Qwen index across all lists without a JD. The CSV supplies links. Each connection needs usable text from a saved profile or verified PDF. The app checks for changes on each search and reuses existing vectors. You can pause indexing and resume with the same button. No profile visits or ChatGPT requests are made while indexing.

In **Review**, filter by source alongside the review status. A public result also in a team list is visible in both filters and has one rank. A combined search prioritizes connections by URL. A public-only search retrieves the public version even when the person is also connected. Other covers profiles without known acquisition history. Filtering preserves overall ranks and downloads still include the full reviewed list.

After a successful batch of detailed reviews, the app indexes reviewed public pages and PDFs for that search locally. A paused batch or an unavailable Ollama service leaves completed reviews intact. The next saved search can finish indexing. Public sources belong to their original saved searches and deleting the source search removes those sources. A detailed review uses the profile reasoning level saved with the JD, which defaults to Low on supported models.

Distinct URL slugs, including numeric suffixes, are processed independently. The embedding input excludes identity fields and profile links. The index stores one vector payload for identical ordered float32 passage matrices from the same model. The app verifies full byte equality and never merges on a similarity threshold. Saved sources keep independent links and files. Combined results prefer a team connection when two documents match. Empty profiles do not enter this comparison. Identical sparse profiles can belong to different people, so original records remain available.

### Filling gaps in connection profiles

In **Connections**, set **Profile status** to **Needs PDF** to see contacts with missing text or no readable Experience section across saved sources. The checklist recognizes English and Japanese headings. It cannot establish whether a profile is private or whether every role is present. **Download checklist CSV** includes the entire filtered list, one row per normalized URL. Check pending PDFs for identity before obtaining another copy. No one is removed.

Use **Save profile PDFs** for the selected list. Matching files are stored locally for the chosen JD, ready for later analysis.

For a specific job, **Import candidate PDFs** opens the separate job batch review workflow.

### How retrieval works

A pinned copy of AI Writing Engine's SemanticChunker validates the local English and Japanese section boundaries and reconstructs the original lines. The profile adapter separates headline, About, experience and other recognized sections. Only long sections use 950-character windows with 125 characters of overlap inside that section. When headings are missing, unlabeled text stays searchable. Wording matches show where a role alias occurs without inferring job-seeking intent. Existing profile vectors refresh once after the section change. No CSV or source reimport is needed. SQLite stores normalized float32 vectors keyed by source, content fingerprint and local model digest. Each subsequent job embeds its verified requirements once. An exact cosine scan retrieves the closest passage per criterion per profile, then averages those similarities with the existing three-to-one required/preferred weighting. There is no literal keyword filter or minimum similarity. Results are the closest available matches and can include weak evidence. Adjust the result count and review the text before analysis. Existing detailed or queued sources in the target job are left alone. A public summary can be upgraded in place. A new local search resumes indexing after a pause.

The main tests use a deterministic loopback transport. For a live cross-language check with Ollama running, use `RECRUITING_TEST_OLLAMA=1 python -m pytest -qs tests/test_retrieval.py`. All examples are fictional.
