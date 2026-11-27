# Backlog

Findings from the 2026-11-28 review, mostly about scaling from about 60 creators to thousands. Nothing here is fixed yet. Plan first, then fix.

## Scale

| # | Finding | Evidence | Suggested fix |
|---|---|---|---|
| 1 | Haiku calls run one at a time, about 10 seconds each. 1,000 creators take about 3 hours and 10,000 about 28 hours | Log timestamps in `logs/*_build.log` | Message Batches API (50% cheaper, results within 24 hours), or a small thread pool |
| 2 | About 2,100 of the roughly 2,300 output tokens per creator are hidden thinking. Haiku 5.5 thinks by default at `medium` effort | A no-thinking reply used 139 output tokens; kept creators used 2,100–2,500 | Set `output_config={"effort": "low"}`, then spot-check 20 DMs against the current ones |
| 3 | Raw profiles are about 80 KB each, and `enrich` loads and rewrites the whole file every run. 10,000 profiles is about 800 MB per city | `data/dehradun/raw/profiles.json` is 24.7 MB for 308 profiles | Keep only the fields the code reads (drop `latestIgtvVideos`, picture URLs and so on), or append JSONL |
| 4 | `enrich` saves only after the whole Apify run returns. A crash after paying loses the local copy | `enrich()` calls `save_json` once, at the end | Send usernames in chunks of about 100 and save after each chunk |
| 5 | Rejected creators still get a full DM written, which is wasted output tokens. About 45% of candidates are rejected | `system_prompt` ends "Write a dm for every creator" | Return an empty `dm` when `is_creator` is false or `brand_safety` is `reject` |
| 6 | Apify cost per kept creator is about $0.07, so 1,000 creators cost about $70. That needs a paid plan, because the free tier is $5 a month and one page per hashtag | `logs/runs.jsonl`: about $4.36 for 64 kept | Budget call, not code. Move `PRICE_PER_RESULT` into `config.toml` |
| 7 | Sending, not finding, sets the ceiling. At 10 DMs a day, 1,000 creators take 100 days from one page, and samples cost about ₹4.5 lakh | README, Cost section | Business call: more sender accounts, or a smaller and better-ranked list |

## Correctness

| # | Finding | Suggested fix |
|---|---|---|
| 8 | A creator whose call errors or is refused is retried on every run, with no cap | Count attempts in a `raw/retries.json` and give up after 3 |
| 9 | Two cities built at the same time can both keep the same handle, because the dedupe set is read once at the start | Run cities one after another (document it), or re-check the handle before appending |
| 10 | `messages.parse(output_format=...)` uses a deprecated parameter | Switch to `output_config={"format": ...}` |
| 11 | The config's `deliverable` and `cta` are long fixed phrases, so DMs often run past 300 characters | Shorten them in `config.toml`, for example "one honest reel tagging @midnightbinge.in", and move the 10-day window to the brief sent after they reply |

## Docs

| # | Finding |
|---|---|
| 12 | `docs/build-plan.md` still says "built, not yet run". It has run on 4 cities |
| 13 | The `max_run_usd` comment in `config.toml` quotes old estimates ($2.73 + $1.30). Real Dehradun runs cost $1.08 + $0.48 |
