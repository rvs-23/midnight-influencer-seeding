# Midnight influencer seeding

Find local Instagram creators for Midnight Binge, screen them for a gifting/barter collaboration, and draft a first DM. People review the candidates and send messages manually from `@midnightbinge.in`.

The founder's current requirements are in [the original PDF](docs/requirements/Creator%20Data%201%20-%20Creator%20Parameters.pdf) and [the implementation notes](docs/requirements/creator-parameters.md). Defaults target lifestyle/vlog creators with **at least 5K followers** and recent activity. Four-week consistency is checked where the returned history supports it, otherwise flagged for manual review. The original founder brief specified 6K; the user lowered the active minimum to 5K on 2026-12-01. The former 10K trial ceiling has been removed; `filters.max_followers = 0` means no upper ceiling.

## Find the files

Open **iCloud Drive → midnight-influencer-seeding → data → results** in Finder.

- **Delhi:** `data/results/delhi/delhi_creators.csv` — 24 shortlisted profiles, 23 DM drafts.
- **Dehradun:** `data/results/dehradun/dehradun_creators.csv` — 15 shortlisted profiles, 13 DM drafts.
- **Evidence-review pool:** `data/results/evidence/combined/ranked_candidates.csv` (provisional, not an approved outreach list).
- **Founder calibration:** `data/results/calibration/founder_review.csv`.
- **Improvement plan:** [two-page Markdown brief](docs/planning/creator-seeding-improvement-plan.md).
- **All cities:** `data/results/combined/all_cities_creators.csv`.
- **Every collected handle and decision:** `data/results/combined/all_cities_discovery_audit.csv`.
- **Clickable Delhi/Dehradun profile list:** `data/results/profile-links/delhi_dehradun_profile_links.md`.

These counts describe the saved 2026-12-01 results; future runs can append more rows. Per-city creator CSVs remain the source of truth for approval and tracking edits.

```text
midnight-influencer-seeding/
├── config/
│   ├── config.toml              # Shared brand, filter, model and budget settings
│   ├── cities/                  # City hashtags, keywords and overrides
│   └── keywords/                # Optional text lists for experiments
├── scripts/
│   ├── pipeline.py              # Collect, enrich, screen and compare
│   └── export_results.py        # Combine saved outputs without API calls
├── tests/                       # Offline regression tests
├── docs/
│   ├── organization/            # Ontology diagrams and source review
│   ├── requirements/            # Founder PDF and current implementation notes
│   ├── planning/                # Original build plan and one-pager
│   ├── research/                # Creator rate research
│   └── reviews/                 # Code review notes
├── data/
│   ├── organization-model/       # Private operations sources, extracts and transcript
│   ├── results/
│   │   ├── delhi/               # delhi_creators.csv and supporting CSVs
│   │   ├── dehradun/            # dehradun_creators.csv and supporting CSVs
│   │   ├── guwahati/
│   │   ├── shillong/
│   │   ├── combined/            # Combined shortlist and discovery audit
│   │   ├── profile-links/       # Clickable profile lists
│   │   ├── evidence/            # Ranked media-supported / needs-review outputs
│   │   └── calibration/         # Founder feedback (preserved across exports)
│   ├── raw/<city>/              # Cached posts, profiles and search checkpoints
│   ├── raw/shared/<date>/       # Shared live-run API responses
│   └── runs/                    # latest.json plus dated plans and snapshots
├── logs/<date>/                # Detailed logs grouped by day
├── logs/runs.jsonl             # Cumulative costs and run summaries
├── .env                       # Local keys; ignored by Git
├── pyproject.toml
├── uv.lock
└── README.md
```

## Organization ontology

The frozen v14 design covers Production, Procurement, Dispatch and Shared records. The Starter follows the Excel trackers. The Full Design explains the additional records.

- [Frozen ontology](docs/organization/Midnight%20Operations%20-%20Ontology%20Design.md)
- [Source review and decisions](docs/organization/source-review.md)
- [PDF export instructions](docs/organization/brand/README.md)

The Markdown and the plain and branded PDFs are in `docs/organization/`. Operations sources and extracts are in `data/organization-model/`. Designer assets are in `data/brand/`.

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/). Run commands from this directory:

```bash
uv sync --locked
cp .env.example .env
```

Fill in `APIFY_TOKEN` and `ANTHROPIC_API_KEY` in `.env`. The project `.env` takes precedence over exported shell values. `.env`, the entire `data/` folder (including results), logs and the virtual environment are Git-ignored.

- Apify is used by paid `collect` and `enrich` runs.
- Anthropic is used by `build` unless `--no-llm` is supplied.
- `show-config`, `compare`, discovery dry runs and offline tests require no keys. Enrich dry runs and filter-only builds also require saved discovery/profile data.

## Configuration

Settings live in TOML, with no policy lists or operational defaults embedded in the pipeline:

| Location | Contents |
|---|---|
| `config/config.toml` → `[brand]` | Brand identity, offer, sign-off, tone, competitors, hard-no list, founder criteria |
| `[filters]` | Follower minimum/optional ceiling, activity thresholds/windows, private-account rule, business categories/bio words, paid-only and gifting phrases |
| `[limits]` | Posts per hashtag, results per keyword, maximum profiles, budget, minimum remaining budget, price estimates |
| `[discovery]` | Default discovery source; initially `hashtags` |
| `[batch]` | Cities and discovery source for `run-all` |
| `[apify]` | Hashtag/profile/search actor IDs, enrichment batch size and actor run timeout |
| `[llm]` | Model, effort, concurrency, token/caption limits, request retries and per-creator attempt cap |
| `[screening]` | Accepted city confidence, explicit text-rejection evidence rules and manual-review reminder |
| `[media_review]` | Reel sampling, provider/model, fallback, clip size/runtime, languages and evidence thresholds |
| `[ranking]` | Explicit ranking components, follower bands and the 20-post preference |
| `[dm]`, `[dm.variants]` | Character/emoji limits, stock phrases, message variants |
| `[prompts]` | Editable screening and DM system prompt; named placeholders are supplied by Python |
| `config/cities/<city>.toml` | City name, local terms, hashtags, keywords, extra handles and overrides of shared tables |
| `config/seeds/approved_creators.csv` | Explicit founder-approved seed creators |
| `config/keywords/*.txt` | Optional experiment lists selected explicitly with `--keywords-file` |

City overrides merge recursively into shared settings; lists replace the shared list. For example:

```toml
city = "Jaipur"
local_terms = ["jaipur", "pink city"]
hashtags = ["jaipurvlogger", "jaipurlifestyle"]
keywords = ["Jaipur vlogger", "Jaipur day in my life"]
extra_accounts = []

[discovery]
source = "keywords"

[limits]
results_per_keyword = 10
max_run_usd = 0.50
```

The filename becomes the city folder name under `data/results/` and `data/raw/`. Inspect the merged configuration before spending:

```bash
uv run scripts/pipeline.py show-config config/cities/delhi.toml
```

It includes no API keys. Invalid numeric settings, unknown override keys within settings tables and invalid prompt placeholders fail before API calls. Output column schemas, actor field names and API enum values remain implementation contracts in Python. When editing the prompt, use doubled braces (`{{` and `}}`) for literal braces.

Delhi uses Akshit’s 14 keyword phrases supplied on 2026-12-01, including cravings, daily-life/WIEAD, UGC, healthy snacks and Blinkit finds. Delhi overrides `[discovery].source` to `keywords`, so both profile and reel searches run by default. Broad phrases are used as supplied; locality is checked during screening. Dehradun retains the regional lifestyle/vlog keyword list. Both cities include locality hashtags. Guwahati and Shillong are included in the all-city trial requested on 2026-12-01; their keywords apply the founder themes with a city prefix. The former $0.40 city caps were removed when the user switched to prioritizing coverage. Dehradun retains its 20 regional phrases. Use `--source keywords` to run both search modes for these cities. `smoke-test.toml` is a small hashtag-based configuration.

## Run all four cities

The current configuration prioritizes coverage: **no monetary cap**, no profile-count cap, and up to **250 results per keyword** (the search actor's supported maximum input). Returned results may be fewer, particularly for popular reels. Each city combines hashtags, keyword profile search and keyword reel search; every discovered handle is eligible for enrichment, and every hard-filter survivor is eligible for model assessment and a DM draft.

```bash
# Free estimate across Delhi, Dehradun, Guwahati and Shillong.
uv run scripts/pipeline.py run-all --dry-run

# Full live run: discovery, enrichment, assessment/DMs and comparison per city.
uv run scripts/pipeline.py run-all

# Same discovery/enrichment, with free filter previews instead of model calls.
uv run scripts/pipeline.py run-all --no-llm
```

`[batch]` in `config/config.toml` defines the city order and combined discovery source. The smoke-test config is excluded. `limits.max_run_usd = 0` disables the charge cap; positive values restore the cap per collection/enrichment invocation. `limits.max_profiles = 0` enriches all discovered handles, still in `apify.enrich_batch_size` batches. `run-all` supplies no candidate limit to build. These settings supersede the earlier $5 campaign/pilot limits; the code does not impose a cumulative campaign cap.

The runner processes cities sequentially and uses each stage's saved data/checkpoints. Hashtag collection refreshes each time. Provider errors stop the runner and preserve previously saved files; rerun after resolving the error. A partial actor result is saved but may leave collection/enrichment incomplete until another invocation. Full coverage here means configured queries and returned handles, not an exhaustive directory of every creator in a city.

## Run the pipeline

```mermaid
flowchart LR
    inputs[City hashtags and keyword lists] --> collect
    collect[Collect hashtag posts, keyword profiles or reel authors] --> raw[Saved discovery and attribution]
    raw --> enrich[Enrich unique handles]
    enrich --> profiles[Saved profiles]
    profiles --> filters[Hard filters]
    filters --> llm[Caption assessment and DM draft]
    llm --> csv[Creators and rejected CSVs]
    csv --> human[Human reviews and sends]
```

For the founder’s active list, run `uv run scripts/pipeline.py collect config/cities/delhi.toml --dry-run`, then omit `--dry-run` when ready. Current settings use up to 250 results per keyword and uncapped spending. For a smaller experiment, use [the three-query Delhi keyword list](config/keywords/delhi-trial.txt). One UTF-8 phrase per line; blank lines and lines starting with `#` are ignored. The file overrides city keywords. Commas are not allowed within a phrase because Apify treats them as query separators.

```bash
# Free: estimate BOTH profile and popular-reel searches from the same list.
uv run scripts/pipeline.py collect config/cities/delhi.toml --source keywords --keywords-file config/keywords/delhi-trial.txt --dry-run

# Paid discovery and enrichment.
uv run scripts/pipeline.py collect config/cities/delhi.toml --source keywords --keywords-file config/keywords/delhi-trial.txt
uv run scripts/pipeline.py enrich config/cities/delhi.toml

# Free: inspect candidates passing the hard filters.
uv run scripts/pipeline.py build config/cities/delhi.toml --no-llm

# Paid: assess and draft DMs for up to five candidates.
uv run scripts/pipeline.py build config/cities/delhi.toml --limit 5

# Free: compare discovery routes using saved results.
uv run scripts/pipeline.py compare config/cities/delhi.toml
```

| `collect --source` | Runs |
|---|---|
| `hashtags` | Existing hashtag-post collector |
| `profiles` | Keyword profile search |
| `reels` | Keyword popular-reel search; extracts author handles |
| `keywords` | Both profile and reel searches, interleaved per query |
| `all` | Hashtag collection followed by both keyword modes |

Without `--source`, `[discovery].source` applies. Keyword modes need city keywords or `--keywords-file`. To compare hashtags too, collect them into the same city folder. Search uses the [Apify Instagram Search Scraper](https://apify.com/apify/instagram-search-scraper/input-schema) with `search`, `searchType=user|popular` and `searchLimit`; it returns ranked results, not an exhaustive search of every caption.

Actor runtime is limited by `apify.run_timeout_seconds` (180 seconds by default); timed-out runs retain partial results and can be retried. `--dry-run` prints estimates and makes no API calls. When positive, `max_run_usd` is shared across all selected collection routes in that invocation; enrichment has its own invocation budget. Zero disables that cap (the current default). With a positive cap, earlier queries can consume that budget. Actual charges are recorded in `logs/runs.jsonl`; estimated prices in TOML are not vendor price guarantees.

## Restart and refresh behavior

- **Keyword collection resumes.** Successful queries are checkpointed by actor, mode, query and result limit in `raw/search_checkpoints.json`. Re-running skips them and reaches unfinished queries. Partial runs and wholly malformed results stay retryable; individual unavailable handles do not force a whole successful query to be paid for again. Empty successful searches are checkpointed too.
- Use `collect ... --refresh` to rerun completed keyword queries and spend again. A refresh clears the selected checkpoints before collecting; to resume an interrupted refresh, rerun without `--refresh`. Changed queries, actor IDs or result limits are new searches. Old handles and attribution are retained, so results accumulate rather than representing a fresh snapshot.
- **Hashtag collection refreshes on each run** and merges posts by URL/ID. `--refresh` only affects keyword checkpoints. With `--source all`, hashtags consume budget first; use `--source keywords` to resume only keyword searches.
- **Enrichment resumes** from saved profiles (including complete profiles returned by keyword user search), saves after each batch and skips `raw/failed_profiles.json` handles. It also reuses profiles already saved for another city when handles overlap. It does not automatically refresh existing profiles. Extra handles go first, then authors ranked by city-hashtag hits. Keyword-only authors can be enriched without hashtag posts.
- **Build preserves previous CSV rows.** Creators kept in any city remain globally deduplicated. Safety/fit rejections remain global; a `not local` rejection applies only to its own city, allowing reassessment elsewhere. Same-city rejected rows remain skipped. Failed model calls are capped by `[llm].max_creator_attempts`; remove the relevant entry from `raw/retries.json` to retry deliberately.
- Run one build at a time: a project-wide lock rejects concurrent builds. Run collection/enrichment serially within a city because they update shared raw files. Completed model results are written as calls finish, so output order is not ranking order.

Changing the filters or prompt does not reassess existing output rows. Use a separate checkout for a clean experiment or deliberately archive affected outputs first. Saved data and logs are not included in a fresh Git clone.

## Output and comparison

Each city writes review CSVs to `data/results/<city>/` and cached JSON to `data/raw/<city>/`:

| File | Contents |
|---|---|
| `<city>_creators.csv` | Kept candidates, DM draft, review notes and tracking fields; `status` starts as `new`, or `needs_profile_review` when a personal DM could not be drafted |
| `<city>_rejected.csv` | Model-rejected candidates and reasons |
| `<city>_preview.csv` | Hard-filter survivors from `build --no-llm` |
| `<city>_comparison.csv` | Discovery, overlap, enrichment, filter/assessment outcomes and collection cost per route |
| `data/raw/<city>/posts.json` | Trimmed hashtag posts |
| `data/raw/<city>/discoveries.json` | Keyword handle/source/query attribution |
| `data/raw/<city>/search_checkpoints.json` | Completed keyword searches |
| `data/raw/<city>/profiles.json` | Trimmed enriched profiles and returned recent posts |
| `data/raw/<city>/failed_profiles.json`, `data/raw/<city>/retries.json` | Failed profile lookups and model attempt counts, when present |

Hard-filter drops appear in logs, not in the model-rejection CSV. Builds with no hard-filter survivors produce no preview rows/file. Logs are in `logs/<date>/<timestamp>_<city>_<stage>.log`, with run summaries in `logs/runs.jsonl`; `show-config` only prints settings.

The comparison counts each discovered handle once per source. A creator found by multiple routes counts in each; `exclusive` counts handles unique to a route. Filter passes use current settings. Kept/rejected counts reflect saved decisions: creators across all cities, global rejections, and the current city's locality rejections. These may predate the current criteria. Costs are cumulative **collection costs only**, excluding shared enrichment/LLM costs. Compare comparable enriched/assessed samples: budget, profile caps and build limits can leave candidates unprocessed.

`source` may contain several semicolon-separated routes. Existing CSV source fields are preserved; the comparison uses raw attribution to include later overlaps. `seed_hits` counts city hashtags used. Engagement is average likes plus comments over returned recent posts, divided by followers; hidden likes count as zero. The model receives only the configured number of truncated captions. Message variants cycle through `[dm.variants]` on submitted candidates; rejections and completion order mean kept CSV rows need not alternate evenly.

## Screening and human review

Default hard filters drop private accounts, fewer than 5K followers, missing dates, no post within the last 30 days, business categories/bios and explicit paid-only statements. Paid-only wording with explicit gifting/barter openness is allowed unless an explicit refusal phrase is also present. A rate-card mention alone is not rejection grounds.

The recent-activity window is **30 days**, updated per the user on 2026-12-01. Delhi and Dehradun were re-screened with the 5K minimum and 30-day window on 2026-12-01; Guwahati and Shillong retain their earlier screening results until rerun; previously hard-filtered profiles can be reconsidered from saved data without new Apify collection.

Weekly activity means at least one dated post in each of four trailing seven-day windows, over 28 days. These values are configurable. Only posts returned by Apify are available. With the default `strict_weekly_activity = false`, missing weeks create a manual-review note rather than an automatic rejection, since 12 recent posts may cover only a few days for active creators. Set `strict_weekly_activity = true` to require observed posts in all configured windows, or `min_active_weeks = 0` to disable the check.

The model assesses locality, content fit and brand safety from captions. Every kept row requires manual review for talking/voiceover, video quality, personality, audience relevance and barter openness. **A kept row is a candidate, not an approval to contact or ship.** Average views and verified past brand collaborations from the founder's suggested sheet still require manual research.

Keep delivery addresses in a restricted operational sheet. Confirm the sample offer, buying route and gifted-post disclosure in the creator brief before sending.

## Combine and inspect saved results

```bash
uv run scripts/export_results.py
```

This makes no API calls. It regenerates `data/results/combined/all_cities_creators.csv` (combined shortlist with city and DM drafts), `data/results/combined/all_cities_discovery_audit.csv` (every handle, profile metrics and decision/reason), and `data/runs/latest.json` (the current local run summary). Keep manual tracking edits in the per-city creator CSVs; combined files are generated snapshots. A blank DM is explicitly flagged `needs_profile_review`: inspect an actual post before personalizing it rather than inventing a hook.

The 2026-12-01 live batch used profile search, reel search and local hashtags in all four cities. The replacement account had only $5 free allowance, so the live exploration used smaller balanced discovery batches and preserved credit for enrichment; it did not execute every query at the uncapped 250-result setting. Local hashtags produced substantially more useful coverage outside Delhi than the long keyword phrases tested. All candidates still require human approval.

## Evidence-based review and targeted expansion

The [two-page improvement plan](docs/planning/creator-seeding-improvement-plan.md) explains the operating approach and what needs founder input. The original outreach files remain provisional and are not overwritten by media review. The first video/audio pilot completed one creator assessment; other attempts hit model availability/quota errors. The ranked pool includes unreviewed candidates and must not be described as a verified final outreach list.

```bash
# Free: reconsider saved content/locality rejections and prepare a founder review sheet.
uv run scripts/review_creators.py prepare

# Optional paid metadata refresh when video links are missing or expired.
# Uses one capped Apify run; no paid transcript/download add-ons enabled.
uv run scripts/review_creators.py fetch --limit 20

# Paid: analyze available audio AND video; cached unchanged assessments are reused.
# --limit 4 samples existing picks and previous rejections in each city.
uv run scripts/review_creators.py review --limit 4

# Free: rebuild complete ranked and review lists from saved evidence.
uv run scripts/review_creators.py report

# Free: explore connections from explicitly founder-approved seeds.
uv run scripts/review_creators.py expand-seeds

# Optional exploration of provisional shortlist connections; never marks them approved.
uv run scripts/review_creators.py expand-seeds --provisional-seeds --add-discovered
```

These commands default to the cities in `[media_review].cities`; repeat `--city delhi --city dehradun` to select explicitly. They need `ffmpeg` and `ffprobe` for clips, and `GEMINI_API_KEY` for media analysis. Settings live in `config/config.toml`. Google provider availability can differ from its model-list endpoint; overload/quota errors pause bulk review. Missing or expired media links remain unknown; refresh metadata explicitly. Provider errors do not become content rejections.

Profile search can use city-specific `profile_keywords` while reel discovery uses `reel_keywords` or the original `keywords` fallback. `--keywords-file` explicitly overrides both modes. Short account-oriented queries and content-oriented reel themes can now be tested separately.

Outputs under `data/results/`:

| Path | Meaning |
|---|---|
| `evidence/<city>/candidate_queue.csv` | Eligible candidates including caption-only content/locality rejections for reconsideration |
| `evidence/<city>/ranked_candidates.csv` | Full evidence queue with transparent ranking components and uncertainty |
| `evidence/<city>/media_supported.csv` | Sample supports voice, language, local relevance, naturalness, presentation and integration; human approval still required |
| `evidence/<city>/needs_review.csv` | All remaining plausible candidates, including unattempted and provider-blocked cases |
| `evidence/<city>/rejected_media.csv` | Explicit sampled safety rejection with evidence |
| `evidence/combined/` | Combined ranked lists, separate `founder_approved.csv`, and current evidence-review summary |
| `calibration/founder_review.csv` | Balanced sample of picks/rejections for founder feedback; existing decisions preserved |
| `evidence/<city>/provisional_seed_expansion.csv` | Unapproved seed connections requiring normal checks; can include businesses |

Raw assessment JSON with reel URLs, clip coverage, timestamps and actual model is under `data/evidence/<city>/`. Downloaded/re-encoded clips are cached under `data/media/clips/`. Only the configured opening portion of each reel is analyzed; full-account consistency and audience demographics are not established. A score is a work-priority heuristic, not a confidence percentage or predicted reply rate. Views are the median of the available unpinned sample, with its sample size shown.

The post-count threshold is now a preference (`ranking.minimum_posts_preference`); `filters.min_posts = 0` removes the extra hard exclusion. Caption-only content rejections require repeated explicit promotional/repost disclosures. Missing captions or absence of narration evidence produce review, not a silent-content rejection. Caption language allows Other/Unknown; spoken language is separately assessed from audio and may include multiple languages.

For approved seed expansion, either add explicit approvals to `config/seeds/approved_creators.csv`, or mark `founder_decision=approved`, `voice_checked=yes` and `quality_checked=yes` in the calibration CSV. Provisional seed mode is labelled separately. New connections enter discovery only with `--add-discovered`; normal enrichment and screening still apply. Nothing sends DMs automatically.

## Validation and project notes

```bash
uv run python -m unittest discover -s tests -v
```

Tests include media evidence grounding, timestamps, missing data, locality/language gates, cache reuse, seed approvals, output-path migration, exporter paths and deduplication across source CSVs versus generated exports. Tests use temporary data and mocked APIs; no paid services are called. They also verify uncapped actor calls, full batched enrichment and all-city screening without a candidate limit. They cover discovery modes, source attribution, budgets, resumable searches, refreshes, keyword-only enrichment/build, founder filters, cross-city rejection handling and central settings. A CLI keyword dry run has also been checked. Live Apify tests on 2026-12-01 verified both keyword profile and reel results. Complete user-search profiles are now cached, avoiding redundant enrichment. Successful searches with some unavailable handles are checkpointed; searches with no usable results due to malformed output remain retryable.

[Build plan](docs/planning/build-plan.md) and [the original one-pager](docs/planning/one-pager.md) are historical; their 1K minimum, food-first scope and example numbers do not describe current settings. [Creator rate notes](docs/research/influencer-rates.md) are background research. [Review notes](docs/reviews/code-review.md) record the two issues fixed in this update.
