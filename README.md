# Midnight influencer seeding

Finds Instagram creators in a city with 1,000 to 10,000 followers and drafts a first DM for each. A person reviews the list and sends the DMs by hand from @midnightbinge.in. The offer is a barter: a free box of makhana for one honest reel or post.

Plan: `docs/build-plan.md`. Brief the brand team saw: `docs/one-pager.md`. What creators usually charge: `docs/influencer-rates.md`.

## How it works

```mermaid
flowchart LR
    city[/"cities/CITY.toml<br>hashtags, local terms"/] --> collect
    collect["collect<br>Apify: recent posts per hashtag"] --> posts[("raw/posts.json")]
    posts --> enrich["enrich<br>Apify: author profiles,<br>100 at a time"]
    enrich --> profiles[("raw/profiles.json")]
    profiles --> filters["build: hard filters<br>free, in code"]
    filters --> haiku["build: Haiku<br>8 calls in parallel"]
    haiku -->|kept| creators[("CITY_creators.csv<br>with DM draft")]
    haiku -->|turned down| rejected[("CITY_rejected.csv")]
    creators --> sheet["Google Sheet<br>person reviews and sends"]
```

1. **collect:** Apify fetches recent posts for each city hashtag. On the free plan that is one page, about 20 to 25 posts per tag.
2. **enrich:** Apify fetches each author's profile and 12 latest posts, 100 profiles at a time, saving after each batch. Authors who used more city hashtags go first.
3. **build, filters:** code drops anyone too small, too big, inactive, private or a business. Free, and it removes most people.
4. **build, Haiku:** for each survivor, Haiku decides whether it is a real local person with brand-safe content, picks a detail from one of their posts, and writes the DM in their language. Eight calls run at once (`[llm] workers`). Any DM that uses a stock phrase gets a note in the `notes` column.

First Dehradun run: 121 authors, 123 profiles, 12 passed the filters (86 had under 1,000 followers), 7 kept by Haiku.

## Output

Each city gets `data/<city>/`:

| File | Contents |
|---|---|
| `<city>_creators.csv` | Kept creators with a DM draft. Import into the Google Sheet and send |
| `<city>_rejected.csv` | Passed the filters, turned down by Haiku, with the reason |
| `<city>_preview.csv` | Filter results only, from `build --no-llm` |
| `raw/` | Apify JSON. The pipeline reads it; you don't need to |

Hard-filter drops are written only to the run log, so loosening a filter reconsiders them at no Apify cost.

Columns worth knowing:

- `engagement_rate`: average likes plus comments on the latest 12 posts, divided by followers. Hidden likes count as 0.
- `seed_hits`: how many city hashtags they used. More means more likely local.
- `city_confidence`, `city_evidence`: only `high` and `medium` are kept.
- `brand_safety`: `ok` or `review`. `reject` goes to the rejected CSV.
- `dm_variant`: A opens with their post, B with the Midnight idea. Rows alternate so reply rates can be compared.
- `approved`, `status`, `sent_date` onwards: empty, for you to fill in the Sheet.

## Run it

Install [uv](https://docs.astral.sh/uv/) and run `uv sync`.

### Keys in `.env`

The pipeline reads its keys from a file named `.env` in this folder. Git ignores it, so keys never get committed. Create it from the template:

```bash
cp .env.example .env
```

Then fill in both lines:

```
APIFY_TOKEN=apify_api_...
ANTHROPIC_API_KEY=sk-ant-...
```

| Key | Where to get it | Used by |
|---|---|---|
| `APIFY_TOKEN` | apify.com, Settings, API & Integrations | `collect`, `enrich` |
| `ANTHROPIC_API_KEY` | platform.claude.com, API Keys | `build` without `--no-llm` |

A key in `.env` wins over one exported in your shell. Leave a value as `REPLACE_ME` and the stage that needs it stops with a message telling you so. `build --no-llm` needs neither key.

### Commands

```bash
uv run pipeline.py collect cities/dehradun.toml
uv run pipeline.py enrich  cities/dehradun.toml
uv run pipeline.py build   cities/dehradun.toml
```

Re-running is safe. `collect` adds new posts. `enrich` looks up only new authors and skips handles listed in `raw/failed_profiles.json`. `build` skips anyone already in any city's creators or rejected CSV, so Haiku is never paid twice and your edits are never overwritten. It also skips anyone whose Haiku call failed 3 times (`raw/retries.json`; delete it to try them again). Run one city's `build` at a time: a second build started at the same time stops with a message.

Three things to know:

- `max_run_usd` in `config.toml` caps each `collect` run and the whole `enrich` stage. When `enrich` reaches it, it stops between batches; run it again to continue.
- `raw/` keeps only the Apify fields the pipeline reads, which is about a tenth of Apify's full output. Files from older runs are trimmed the next time `enrich` or `collect` saves them.
- `build` writes rows in the order Haiku calls finish, not ranked by `seed_hits`. Sort the Sheet if order matters.

| Flag | Effect |
|---|---|
| `--dry-run` (collect, enrich) | Print the cost estimate and stop |
| `build --no-llm` | Filters only, writes the preview CSV, spends nothing |
| `build --limit 5` | Send only the top 5 to Haiku |

On a new machine, check that it works for free with `uv run pipeline.py build cities/smoke-test.toml --no-llm`. To also check that Apify still returns the fields the code reads, run all three stages on `cities/smoke-test.toml` (about two cents).

Each run writes `logs/<timestamp>_<city>_<stage>.log` (why each profile was dropped, every Haiku verdict, token counts) and adds a line to `logs/runs.jsonl`.

## Hard filters

Checked in order; the first match is the reason in the log.

| Drops a profile when | Default | Setting |
|---|---|---|
| the account is private | always | |
| followers are below the minimum | 1,000 | `min_followers` |
| followers are above the maximum | 10,000 | `max_followers` |
| it has too few posts | 20 | `min_posts` |
| it has no dated posts | always | |
| the last post is too old | 30 days | `max_days_since_post` |
| its category is a shop, café, hotel and so on | list | `business_categories` |
| the bio or name says "restaurant", "order now" and so on | list | `business_words` |
| the bio says "paid collabs only", "rate card" and so on | list | `paid_only_words` |

Below 1,000 followers a post reaches almost nobody. Above 10,000, creators usually expect money. To see everyone, override the `[filters]` table in a city file with zeros, a huge maximum and empty lists, and run `build --no-llm` first.

## Add a city

1. `cp cities/dehradun.toml cities/jaipur.toml`. The file name becomes the data folder name.
2. Change `city`, `local_terms`, `hashtags` and `extra_accounts`.
3. `uv run pipeline.py collect cities/jaipur.toml --dry-run`, then run the three stages.

Hashtags matter most. Each gives only about 20 posts, so use more of them. Neighbourhood and nearby-town tags (`#hauzkhas`, `#mussoorie`) find people; city-wide tags (`#delhifood`) are full of brands. A city file can override any `[filters]` or `[limits]` value.

Brand settings (offer, sign-off, tone, hard-no list, competitors), shared filters, cost limits and the model live in `config.toml`, commented.

## Cost

| Item | Cost |
|---|---|
| Apify free tier | $5 credit a month |
| Collect | about $0.06 per hashtag |
| Enrich | about $0.0026 per profile |
| Haiku | a fraction of a cent per creator |
| Samples | about ₹450 a pack plus courier, the real cost |

Sending is the real limit. At 10 DMs a day, one page contacts about 70 creators a week.

## Why it is built this way

- **People send the DMs.** Instagram's API cannot start a conversation, and bot DMs from a small page get it blocked. A glance at the photos also catches what captions miss.
- **Hashtags and Apify.** Meta's search APIs need App Review, and a home-made scraper breaks constantly. Fallback if credit runs out: Instaloader on a throwaway account.
- **Saved files between stages.** Collect and enrich cost money, build almost nothing, so tune filters and prompts by re-running build.
- **Code before Haiku, Haiku before bigger models.** Rules decide what they can for free. Haiku handles the judgement calls into a fixed schema (`Assessment` in `pipeline.py`).

## Before you send

- **Look at the photos.** Haiku reads only captions.
- **Disclosure (ASCI).** A free product is a collaboration; the creator must label the post "collab" or "gifted".
- **Addresses are personal data.** Keep them only in the Sheet, shared with named people, and delete them once the parcel ships.
- **Agree a buy route** before the first post, since Midnight is not on e-commerce yet.
- **Stop on any warning.** After an action block, pause sending for 48 hours.
- **Fix the starter lists** in `config.toml` after the first 20 rows.
- **Instagram's terms.** Scraping breaks them, so no Midnight credentials go near this pipeline and volume stays low.
