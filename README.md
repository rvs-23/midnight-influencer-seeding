# Midnight influencer seeding

This pipeline finds Instagram creators in a city with 1,000 to 10,000 followers and writes a first DM for each one. A person reviews the list and sends the DMs by hand from @midnightbinge.in. The offer is a barter: a free box of makhana for one honest reel or post.

The plan behind it is `docs/build-plan.md`. The brief the brand team saw is `docs/one-pager.md`.

## How it works

The pipeline starts from hashtags and narrows down to people in four steps.

```
hashtags ─▶ recent posts ─▶ their authors' profiles ─▶ hard filters ─▶ Haiku ─▶ creators.csv
          collect          enrich                     build (free)    build (¢)
```

1. **Collect posts.** For each hashtag in the city file (for example `#dehradunfoodie`), Apify fetches the most recent posts. This is not every post ever made with that tag. On Apify's free plan it is one page, about 20 to 25 posts per tag.
2. **Look up the authors.** Every person who wrote one of those posts is a lead. Apify fetches each author's profile: follower count, bio, post count and their 12 latest posts. Authors who used more of the city's hashtags are looked up first, since they are more likely to live there.
3. **Apply the hard filters.** Code drops anyone who is too small, too big, inactive, private or a business. This step is free, and it removes most people. See [Hard filters](#hard-filters).
4. **Ask Haiku.** For each survivor, Haiku reads the bio and recent captions and answers four questions. Is this a real person? Do they live in the city? Is their content safe for the brand? What recent post can the DM mention? It then writes the DM in the creator's language.

The first full Dehradun run shows the funnel:

| Step | People left |
|---|---|
| Authors found under 7 hashtags | 121 |
| Profiles fetched | 123 (121 authors plus extra accounts) |
| Passed the hard filters | 12 (86 had under 1,000 followers) |
| Kept by Haiku | 7 (5 were a hotel, cafés and businesses) |

## What you get

Each city gets its own folder. Open the CSVs at the top. Ignore `raw/` unless you are debugging.

| File | What is in it | What to do with it |
|---|---|---|
| `data/<city>/<city>_creators.csv` | People who passed both the filters and Haiku, each with a DM draft | Import into the Google Sheet and send |
| `data/<city>/<city>_rejected.csv` | People who passed the filters but Haiku turned down, with the reason | Spot-check now and then |
| `data/<city>/<city>_preview.csv` | Filter results only, no Haiku, no DMs. Written by `build --no-llm` | Check a filter change for free |
| `data/<city>/raw/` | Apify's posts and profiles as JSON | Nothing. The pipeline reads these |

A person appears in at most one of `<city>_creators.csv` and `<city>_rejected.csv`. People dropped by the hard filters are not written anywhere except the run log, so loosening a filter later considers them again at no Apify cost.

### Columns worth knowing

- `engagement_rate`: the average likes plus average comments on their latest 12 posts, divided by followers. 0.034 means 3.4%. Hidden like counts are treated as 0.
- `seed_hits`: how many of the city's hashtags this person used. More hits means more likely local.
- `city_confidence` and `city_evidence`: Haiku's call on whether they live in the city, and the phrase it based that on. Only `high` and `medium` reach `<city>_creators.csv`.
- `brand_safety` and `brand_safety_reason`: `ok` or `review`. Anything Haiku marks `reject` goes to `<city>_rejected.csv`.
- `dm_variant`: A opens with their post, B opens with the Midnight idea. Rows alternate, so after a week you can compare reply rates.
- `approved`, `status`, `sent_date` and the columns after them are empty for you to fill in the Sheet.

## Run it

You need [uv](https://docs.astral.sh/uv/) (`brew install uv`). Run `uv sync` once.

**Keys.** Put `APIFY_TOKEN` in `.env` (apify.com, Settings, API & Integrations). For `ANTHROPIC_API_KEY`, either put it in `.env` or leave that line commented out and export it in your shell. A key in `.env` wins over one in your shell.

**Every city, three commands:**

```bash
uv run pipeline.py collect cities/dehradun.toml
uv run pipeline.py enrich  cities/dehradun.toml
uv run pipeline.py build   cities/dehradun.toml
```

Re-running is safe and cheap:

- `collect` adds new posts to what is saved.
- `enrich` looks up only authors it has not seen. Handles that returned nothing are listed in `raw/failed_profiles.json` and skipped. Delete that file to retry them.
- `build` skips anyone already in any city's `<city>_creators.csv` or `<city>_rejected.csv`. You never pay Haiku twice for one person, and your edits are never overwritten.

**Useful flags:**

| Flag | Effect |
|---|---|
| `collect --dry-run`, `enrich --dry-run` | Print the cost estimate and stop |
| `build --no-llm` | Hard filters only. Writes `<city>_preview.csv` and spends nothing |
| `build --limit 5` | Send only the top 5 candidates to Haiku, to check DMs cheaply |

**First time on a new machine,** run the three commands on `cities/smoke-test.toml` with `build --no-llm`. It costs about two cents and confirms that Apify still returns the fields the code reads.

**Logs.** Every run writes `logs/<timestamp>_<city>_<stage>.log`. It holds what you saw on screen plus the reason each profile was dropped, every Haiku verdict and the token counts. Each run also adds one line to `logs/runs.jsonl` with its counts and Apify cost.

## Hard filters

`build` checks these in order, in code, before any Haiku call. The first one that matches is the reason in the log.

| Filter | Drops a profile when | Default | Setting |
|---|---|---|---|
| private | the account is private | always on | none |
| too few followers | followers are below the minimum | 1,000 | `min_followers` |
| too many followers | followers are above the maximum | 10,000 | `max_followers` |
| too few posts | the account has fewer posts than this | 20 | `min_posts` |
| no recent posts | Apify returned no dated posts | always on | none |
| inactive | the last post is older than this | 30 days | `max_days_since_post` |
| business category | the Instagram category is a shop, café, hotel and so on | list | `business_categories` |
| business bio | the bio or name contains a word like "restaurant" or "order now" | list | `business_words` |
| paid collabs only | the bio says "paid collabs only", "rate card" and so on | list | `paid_only_words` |

Why 1,000 to 10,000: below 1,000 a post reaches almost nobody. Above 10,000, creators usually expect money, so a free box is an easy no.

### Turning the filters off

To see everyone, add this to a city file:

```toml
[filters]
min_followers = 0
max_followers = 100000000
min_posts = 0
max_days_since_post = 100000
business_words = []
paid_only_words = []
business_categories = []
```

Private accounts and accounts with no posts are still dropped, because there is nothing to read. Run `build --no-llm` first: every survivor becomes a paid Haiku call.

## Add a city

1. Copy a city file: `cp cities/dehradun.toml cities/jaipur.toml`. The file name becomes the data folder name.
2. Change `city`, `local_terms`, `hashtags` and `extra_accounts`.
3. Check the cost: `uv run pipeline.py collect cities/jaipur.toml --dry-run`.
4. Run the three commands.

Choosing hashtags matters more than anything else here. On the free plan each tag gives only about 20 posts, so more tags means more people. Neighbourhood and nearby-town tags (`#hauzkhas`, `#mussoorie`) find individuals. City-wide tags (`#delhifood`) are crowded with brands and agencies. Check a tag on Instagram before adding it.

The brand side (offer, sign-off, tone, hard-no list, competitors) lives in `config.toml` and applies to every city.

## Settings

**City file** (`cities/<city>.toml`):

| Key | Meaning |
|---|---|
| `city` | City name shown to Haiku |
| `local_terms` | Words that show someone is local, such as areas or "doon" |
| `hashtags` | Hashtags to scan, without `#` |
| `extra_accounts` | Handles to look up even if no hashtag found them |
| `[filters]`, `[limits]` | Optional. Override any shared value for this city only |

**Shared** (`config.toml`):

| Section | Key | Default | Meaning |
|---|---|---|---|
| `[brand]` | `handle`, `sign_off` | `midnightbinge.in`, Akshit | Used in every DM |
| | `offer`, `deliverable`, `cta` | placeholder pack | What the DM promises and asks for |
| | `tone` | from the Brand Strategy Document | Voice rules for the DM |
| | `hard_no`, `competitors` | starter list | What makes Haiku reject someone |
| `[filters]` | see [Hard filters](#hard-filters) | | |
| `[limits]` | `posts_per_hashtag` | 150 | Posts asked for per tag. The free plan stops at one page anyway |
| | `max_profiles` | 500 | Profiles looked up per `enrich` run, not in total |
| | `max_run_usd` | 3.00 | Apify stops a run at this charge |
| `[llm]` | `model` | `claude-haiku-5-5` | Model for screening and DMs |

## Cost

Measured on the Dehradun runs:

| Item | Cost |
|---|---|
| Apify free tier | $5 credit a month, no card |
| Collect | about $0.06 per hashtag |
| Enrich | about $0.0026 per profile, so about $0.32 for 120 profiles |
| Haiku | about 3,500 input and 1,800 output tokens per creator, a fraction of a cent |
| Samples | about ₹450 a pack at MRP, plus courier. This is the real cost of the trial |

The real limit is sending, not finding. At 10 DMs a day, one page contacts about 70 creators a week. Sending faster comes with an older account and more followers, not with code.

## Why it is built this way

- **People send the DMs, not the script.** Instagram's API cannot start a conversation, and a bot sending cold DMs from a 130-follower account gets it blocked. A 10-second look at the creator's photos also catches what captions cannot show.
- **Hashtags, not Instagram search.** Meta's search and Business Discovery APIs need App Review, which a 6-month-old page cannot get. Local creators label themselves with city hashtags, and those posts are public.
- **Apify, not a home-made scraper.** Scraping Instagram directly means proxies, logins and constant breakage. The fallback, if credit runs out, is Instaloader on a throwaway account, at about 200 requests an hour.
- **Saved files between stages.** Collect and enrich cost money. Build costs almost nothing. So you collect once and re-run build as often as you like while tuning filters and prompts.
- **Code filters before Haiku.** Anything a rule can decide should not be paid for. Haiku only answers questions that need judgement, and each kept row shows its evidence so a person can check the call.
- **Haiku, not a bigger model.** Reading a bio and 12 captions and returning a few labels is easy work. The output is forced into a fixed schema (`Assessment` in `pipeline.py`), so every row has the same columns.
- **10 DMs a day.** A new account that suddenly messages many strangers looks like spam. Ten a day, spread out and each slightly edited, stays under that.

## Before you send

- **Look at the photos.** Haiku reads captions only. The glance before sending is the visual brand-safety check.
- **Disclosure (ASCI).** In India a free product counts as a collaboration, so the creator must label the post "collab" or "gifted". Say so in the brief after they reply, and check it when you log `post_url`.
- **Addresses are personal data.** Keep them only in the Sheet, share the Sheet with named people only, and delete addresses once the parcel ships.
- **Agree a buy route first.** Midnight is not on e-commerce yet. Before the first post goes up, decide how viewers order (a form or "DM to order"), and count "where can I buy" messages as results.
- **Stop on any warning.** If Instagram shows an action block or warning, stop sending for 48 hours.
- **Fix the starter lists.** `hard_no`, `competitors`, `business_words` and `paid_only_words` are guesses. Correct them after the first 20 rows.
- **Instagram's terms.** Scraping breaks them. So no Midnight credentials go near this pipeline, volume stays low, and only public profiles are read.

## Files

```
pipeline.py          the three stages
config.toml          brand, filters, limits, model (shared by all cities)
cities/*.toml        one file per city; smoke-test.toml for a first check
.env                 your keys; .env.example is the template
data/<city>/         <city>_creators.csv, _rejected.csv, _preview.csv; raw/ holds Apify JSON
logs/                one log per run, plus runs.jsonl
docs/build-plan.md   the full plan, risks and metrics
docs/one-pager.md    the brief the brand team saw
```
