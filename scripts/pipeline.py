"""Find local micro-influencers for Midnight Binge and draft a first DM for each.

Three stages. Each saves its output in data/, so later stages can re-run
without paying for earlier ones again:

    collect  hashtag posts      -> data/raw/<city>/posts.json     (Apify credit)
    enrich   author profiles    -> data/raw/<city>/profiles.json  (Apify credit)
    build    filter, classify, draft DM
                                -> data/results/<city>/<city>_creators.csv    (Haiku calls)

Usage:
    uv run scripts/pipeline.py collect config/cities/dehradun.toml [--dry-run]
    uv run scripts/pipeline.py enrich  config/cities/dehradun.toml [--dry-run]
    uv run scripts/pipeline.py build   config/cities/dehradun.toml [--no-llm] [--limit N]
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import re
import sys
from statistics import median
import tomllib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import anthropic
from apify_client import ApifyClient
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RESULTS = DATA / "results"


def city_dir(slug: str) -> Path:
    """data/results/<city>/: CSVs for review and tracking; raw JSON is under data/raw/<city>/."""
    return RESULTS / slug


def raw(slug: str, name: str) -> Path:
    return DATA / "raw" / slug / f"{name}.json"
LOGS = ROOT / "logs"

log = logging.getLogger("seeding")

# Only these Apify fields are saved. The full output is ~80 KB a profile, mostly
# image URLs and nested media the pipeline never reads.
POST_FIELDS = ("id", "url", "shortCode", "type", "ownerUsername", "caption", "hashtags",
               "mentions", "likesCount", "commentsCount", "timestamp", "locationName",
               "inputUrl", "isPinned", "videoViewCount", "videoPlayCount", "coauthorProducers", "taggedUsers")
PROFILE_FIELDS = ("id", "username", "fullName", "biography", "followersCount", "followsCount",
                  "postsCount", "private", "verified", "isBusinessAccount",
                  "businessCategoryName", "externalUrl", "url")
CREATOR_COLUMNS = [
    "handle", "profile_url", "name", "followers", "posts", "last_post_date",
    "avg_likes", "avg_comments", "engagement_rate", "category", "city_confidence",
    "city_evidence", "brand_safety", "brand_safety_reason", "language", "hook",
    "seed_hits", "source", "dm_variant", "dm_draft", "approved", "status",
    "sent_date", "reply_date", "address", "tracking", "post_url", "notes",
]
REJECTED_COLUMNS = ["handle", "profile_url", "followers", "reason"]
PREVIEW_COLUMNS = CREATOR_COLUMNS[:9] + ["seed_hits", "source", "notes"]

class Assessment(BaseModel):
    """What the LLM returns for one creator."""

    is_creator: bool = Field(description="A person making their own content, not a business, brand, meme or aggregator page.")
    content_fit: Literal["fit", "review", "reject"] = Field(description="Fit to founder criteria from captions only. Review when evidence is insufficient; never infer speech or video quality from captions.")
    content_fit_reason: str
    category: Literal["food", "lifestyle", "general", "other"]
    city_confidence: Literal["high", "medium", "low"]
    city_evidence: str = Field(description="The phrase that places them in the city, or 'none'.")
    brand_safety: Literal["ok", "review", "reject"]
    brand_safety_reason: str = Field(description="Which hard-no applies, or 'none'.")
    language: Literal["Hindi", "English", "Hinglish", "Other", "Unknown"]
    first_name: str = Field(description="Their first name if the profile shows one, else an empty string.")
    hook: str = Field(description="One specific recent post or topic the DM can mention.")
    dm: str = Field(description="The first message, ready to send. Empty if is_creator is false or brand_safety is reject.")


def setup_logging(stage: str, slug: str) -> Path:
    """Logs INFO to the console and DEBUG to logs/<date>/<timestamp>_<city>_<stage>.log.

    The file keeps per-handle detail (why each profile was dropped, every LLM
    verdict and its token usage) so a run can be audited after the fact.
    """
    now = datetime.now()
    directory = LOGS / now.date().isoformat()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    path = directory / f"{stamp}_{slug}_{stage}.log"
    log.setLevel(logging.DEBUG)
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(message)s"))
    file = logging.FileHandler(path, encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(console)
    log.addHandler(file)
    return path


def record_run(entry: dict) -> None:
    """Appends one line per run to logs/runs.jsonl: stage, city, counts and cost."""
    LOGS.mkdir(exist_ok=True)
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    with open(LOGS / "runs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_config(city_file: str) -> dict:
    """Merges config.toml with one city file.

    Args:
        city_file: Path to a config/cities/<city>.toml file.

    Returns:
        The merged config. Keys: brand, filters, limits, llm, city, slug.
        A city can override any shared table; nested tables merge and lists replace.
    """
    path = Path(city_file)
    with open(ROOT / "config" / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    with open(path, "rb") as f:
        city = tomllib.load(f)
    for table in tuple(cfg):
        cfg[table] = merge_settings(cfg[table], city.pop(table, {}))
    cfg["city"] = city
    cfg["slug"] = path.stem
    validate_config(cfg)
    return cfg


def merge_settings(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if key not in base:
            raise ValueError(f"Unknown configuration key: {key}")
        result[key] = merge_settings(base[key], value) if isinstance(base[key], dict) else value
    return result


def validate_config(cfg: dict) -> None:
    """Fail before paid calls when central settings cannot be used safely."""
    for table, keys in {
        'limits': ['posts_per_hashtag', 'results_per_keyword', 'min_remaining_usd'],
        'apify': ['enrich_batch_size', 'run_timeout_seconds'],
        'llm': ['workers', 'max_output_tokens', 'caption_chars', 'captions_per_profile', 'max_creator_attempts'],
        'dm': ['body_max_chars', 'warn_total_chars'],
        'filters': ['activity_window_days', 'activity_bucket_days'],
    }.items():
        for key in keys:
            if cfg[table][key] <= 0:
                raise ValueError(f"{table}.{key} must be positive")
    if cfg['limits']['max_run_usd'] < 0 or cfg['limits']['max_profiles'] < 0:
        raise ValueError('max_run_usd and max_profiles must be zero (unlimited) or positive')
    if not 1 <= cfg['limits']['results_per_keyword'] <= 250:
        raise ValueError("limits.results_per_keyword must be between 1 and 250")
    if cfg['filters']['max_followers'] < 0:
        raise ValueError('max_followers must be zero (unlimited) or positive')
    if cfg['filters']['max_followers'] and cfg['filters']['min_followers'] > cfg['filters']['max_followers']:
        raise ValueError("min_followers cannot exceed max_followers")
    if cfg['filters']['min_active_weeks'] < 0 or cfg['filters']['min_active_weeks'] * cfg['filters']['activity_bucket_days'] > cfg['filters']['activity_window_days']:
        raise ValueError("min_active_weeks must fit within activity_window_days")
    if cfg['discovery']['source'] not in ('hashtags', 'profiles', 'reels', 'keywords', 'all'):
        raise ValueError("Invalid discovery.source")
    if not cfg['dm']['variants']:
        raise ValueError("dm.variants must not be empty")
    # Validate all prompt placeholders now, rather than after Apify has been paid.
    for variant in cfg['dm']['variants']:
        system_prompt(cfg, variant)


def secret(name: str) -> str:
    """Reads a key from the environment (.env), exiting with a clear message if unset."""
    value = os.environ.get(name, "")
    if not value or value == "REPLACE_ME":
        sys.exit(f"{name} is not set. Put it in .env (see .env.example).")
    return value


def load_json(path: Path) -> list[dict]:
    return json.loads(path.read_text()) if path.exists() else []


def save_json(path: Path, items: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(items, ensure_ascii=False, indent=1))
    temporary.replace(path)


def slim_post(post: dict) -> dict:
    return {k: post[k] for k in POST_FIELDS if k in post}


def slim_profile(profile: dict) -> dict:
    slim = {k: profile[k] for k in PROFILE_FIELDS if k in profile}
    slim["latestPosts"] = [slim_post(p) for p in profile.get("latestPosts") or []]
    return slim


def run_actor(actor_id: str, run_input: dict, max_usd: float | None, *, run_timeout_seconds: float | None = None) -> tuple[list[dict], float, str]:
    """Runs an Apify actor and returns its dataset items.

    Args:
        actor_id: The actor, for example "apify/instagram-hashtag-scraper".
        run_input: The actor's input JSON.
        max_usd: Apify charge cap, or None for an uncapped run.

    Returns:
        The dataset items (partial if the run hit the cost cap) the run's USD cost and its final status.
    """
    client = ApifyClient(secret("APIFY_TOKEN"))
    options = {} if max_usd is None else {'max_total_charge_usd': Decimal(str(max_usd))}
    if run_timeout_seconds is not None:
        options['run_timeout'] = timedelta(seconds=run_timeout_seconds)
    run = client.actor(actor_id).call(run_input=run_input, **options)
    if run is None:
        sys.exit(f"Apify did not start {actor_id}.")
    # The synchronous call can return a stale final-charge snapshot.
    run = client.run(run.id).get() or run
    status = getattr(run.status, "value", run.status)
    cost = float(run.usage_total_usd or 0)
    log.info(f"Apify {actor_id}: {status}, cost ${cost:.3f}, run id {run.id}")
    if status != "SUCCEEDED":
        log.warning("  The run did not finish cleanly (often the cost cap). Saving what it returned.")
    return list(client.dataset(run.default_dataset_id).iterate_items()), cost, status


def remaining_budget(cfg: dict, spent: float) -> float | None:
    """Zero configured budget means no monetary cap, not zero available credit."""
    limit = cfg['limits']['max_run_usd']
    return limit - spent if limit else None


def cache_search_profiles(cfg: dict, items: list[dict]) -> int:
    """Reuse full profiles already paid for by user search, avoiding a second lookup."""
    required = ('username', 'followersCount', 'postsCount', 'private', 'latestPosts')
    usable = [item for item in items if not item.get('error') and
              all(key in item for key in required) and isinstance(item['latestPosts'], list)]
    if not usable:
        return 0
    path = raw(cfg['slug'], 'profiles')
    profiles = {item['username'].lower(): item for item in load_json(path)}
    for item in usable:
        profiles[item['username'].lower()] = slim_profile(item)
    save_json(path, list(profiles.values()))
    return len(usable)


def collect_hashtags(cfg: dict, dry_run: bool) -> float:
    """Fetches recent posts for each seed hashtag and merges them into the posts file."""
    tags = cfg["city"].get("hashtags", [])
    per_tag = cfg["limits"]["posts_per_hashtag"]
    total = len(tags) * per_tag
    log.info(f"{len(tags)} hashtags x {per_tag} posts = up to {total} posts, about ${total * cfg["limits"]["usd_per_result"]:.2f}")
    if dry_run or not tags:
        return 0.0

    items, cost, _ = run_actor(
        cfg["apify"]["hashtag_actor"],
        {"hashtags": tags, "resultsType": "posts", "resultsLimit": per_tag},
        cfg["limits"]["max_run_usd"] or None,
        run_timeout_seconds=cfg["apify"]["run_timeout_seconds"],
    )
    path = raw(cfg['slug'], 'posts')
    posts = {p.get("url") or p.get("id"): slim_post(p) for p in load_json(path)}
    unusable = 0
    for item in items:
        key = item.get("url") or item.get("id")
        if key and item.get("ownerUsername"):
            posts[key] = slim_post(item)
        else:
            unusable += 1
    save_json(path, list(posts.values()))

    authors = {p["ownerUsername"].lower() for p in posts.values()}
    log.info(f"{len(items)} posts fetched, {len(posts)} saved in total, {len(authors)} unique authors")
    record_run({"stage": "collect", "source": "hashtag", "city": cfg["slug"], "fetched": len(items), "unusable": unusable,
                "posts_total": len(posts), "authors": len(authors), "apify_usd": cost})
    if unusable:
        log.warning(f"  {unusable} items had no ownerUsername. If that is most of them, the actor's output fields changed.")
    return cost


def keyword_list(cfg: dict, filename: str | None) -> list[str]:
    """A text file overrides the city's keywords; one query per line, # comments allowed."""
    values = Path(filename).read_text().splitlines() if filename else cfg["city"].get("keywords", [])
    queries = list(dict.fromkeys(q.strip() for q in values if q.strip() and not q.strip().startswith("#")))
    if not queries:
        sys.exit("No keywords. Set keywords in the city TOML or pass --keywords-file FILE.")
    if any("," in q for q in queries):
        sys.exit("Use one keyword phrase per line, without commas (Apify treats commas as separate queries).")
    return queries


def discovery_queries(cfg: dict, source: str, filename: str | None = None) -> dict[str, list[str]]:
    modes = {"hashtags": [], "profiles": ["user"], "reels": ["popular"],
             "keywords": ["user", "popular"], "all": ["user", "popular"]}[source]
    result = {}
    for mode in modes:
        key = 'profile_keywords' if mode == 'user' else 'reel_keywords'
        effective = {**cfg, 'city': {**cfg['city'], 'keywords': cfg['city'].get(key, cfg['city'].get('keywords', []))}}
        result[mode] = keyword_list(effective, filename)
    return result


def collect(cfg: dict, dry_run: bool, source: str | None = None, keywords_file: str | None = None, refresh: bool = False) -> None:
    """Collect hashtags, keyword profiles, keyword reels, or a combination under one budget."""
    source = source or cfg["discovery"]["source"]
    by_mode = discovery_queries(cfg, source, keywords_file)
    queries = list(dict.fromkeys(q for values in by_mode.values() for q in values))
    per_query = cfg["limits"]["results_per_keyword"]
    if not 1 <= per_query <= 250:
        sys.exit("results_per_keyword must be between 1 and 250.")
    spent = collect_hashtags(cfg, dry_run) if source in ("hashtags", "all") else 0.0
    modes = list(by_mode)
    path = raw(cfg['slug'], 'discoveries')
    records = {(r["handle"], r["source"], r["query"]): r for r in load_json(path)}
    checkpoint_path = raw(cfg['slug'], 'search_checkpoints')
    completed = {tuple(key) for key in load_json(checkpoint_path)}
    if refresh:
        actor = cfg['apify']['search_actor']
        completed = {key for key in completed if not (key[0] == actor and key[2] in queries and key[1] in modes and key[3] == per_query)}
        if not dry_run:
            save_json(checkpoint_path, sorted(completed))
    # Interleave profile and reel searches so both get a chance before the budget runs out.
    for query in queries:
        for mode in modes:
            if query not in by_mode[mode]:
                continue
            key = (cfg['apify']['search_actor'], mode, query, per_query)
            if key in completed:
                log.info(f"Already collected {mode}: {query!r}; use --refresh to search again.")
                continue
            label = "keyword_profile" if mode == "user" else "keyword_reel"
            estimate = per_query * cfg["limits"]["search_usd_per_result"]
            log.info(f"{label}: {query!r}, up to {per_query} results, estimate ${estimate:.3f}")
            if dry_run:
                continue
            budget = remaining_budget(cfg, spent)
            if budget is not None and budget < cfg["limits"]["min_remaining_usd"]:
                log.warning("Reached max_run_usd; remaining searches were not run.")
                return
            items, cost, status = run_actor(cfg["apify"]["search_actor"], {
                "search": query, "searchType": mode, "searchLimit": per_query,
            }, budget, run_timeout_seconds=cfg["apify"]["run_timeout_seconds"])
            spent += cost
            handles = set()
            unusable = 0
            for item in items:
                handle = item.get("username") if mode == "user" else item.get("ownerUsername")
                if item.get("error") or not isinstance(handle, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", handle):
                    unusable += 1
                    continue
                handle = handle.lower()
                handles.add(handle)
                records[handle, label, query] = {"handle": handle, "source": label, "query": query}
            save_json(path, list(records.values()))
            if mode == 'user':
                cached = cache_search_profiles(cfg, items)
                log.info(f"  Reused {cached} complete search profiles; no separate enrichment needed for them")
            record_run({"stage": "collect", "city": cfg["slug"], "source": label,
                        "query": query, "fetched": len(items), "authors": len(handles),
                        "unusable": unusable, "apify_usd": cost, "status": status})
            log.info(f"  {len(handles)} authors saved; {unusable} unusable results")
            # Persist discovery before marking a query complete. A partial or malformed
            # response stays retryable; empty successful results are valid checkpoints.
            empty_search = bool(items) and all(item.get("error") == "no_items" for item in items)
            if status == "SUCCEEDED" and (not items or handles or empty_search):
                completed.add(key)
                save_json(checkpoint_path, sorted(completed))
            if status != "SUCCEEDED":
                log.warning("Search stopped early; saved partial results. Stopping collection.")
                return


def discovery_sources(cfg: dict) -> dict[str, set[str]]:
    sources: dict[str, set[str]] = defaultdict(set)
    for post in load_json(raw(cfg['slug'], 'posts')):
        sources[post['ownerUsername'].lower()].add("hashtag")
    for row in load_json(raw(cfg['slug'], 'discoveries')):
        sources[row['handle']].add(row['source'])
    for handle in cfg["city"].get("extra_accounts", []):
        sources[handle.lower()].add("extra_accounts")
    return sources


def seed_hits(posts: list[dict], hashtags: list[str]) -> dict[str, set[str]]:
    """Maps each author to the seed hashtags they have used. More hits suggests a local creator."""
    seeds = {t.lower() for t in hashtags}
    hits: dict[str, set[str]] = defaultdict(set)
    for post in posts:
        tags = {t.lower() for t in post.get("hashtags") or []}
        tags |= {t.lower() for t in re.findall(r"#(\w+)", post.get("caption") or "")}
        hits[post["ownerUsername"].lower()] |= tags & seeds
    return hits


def enrich(cfg: dict, dry_run: bool) -> None:
    """Looks up the profile of every new author, most seed hits first, up to max_profiles."""
    posts = load_json(raw(cfg['slug'], 'posts'))
    sources = discovery_sources(cfg)
    if not sources:
        sys.exit("No authors yet. Run collect first.")
    path = raw(cfg['slug'], 'profiles')
    profiles = {p["username"].lower(): slim_profile(p) for p in load_json(path)}
    reused = 0
    for cached_path in DATA.glob('raw/*/profiles.json'):
        if cached_path == path:
            continue
        for profile in load_json(cached_path):
            handle = profile['username'].lower()
            if handle in sources and handle not in profiles:
                profiles[handle] = slim_profile(profile)
                reused += 1
    if reused:
        if not dry_run:
            save_json(path, list(profiles.values()))
        log.info(f"{'Would reuse' if dry_run else 'Reused'} {reused} profiles already saved for other cities")
    # Handles Apify could not return (deleted, renamed, private-blocked). Skipped
    # on later runs so the same dead lookup is not paid for every time.
    failed_path = raw(cfg['slug'], 'failed_profiles')
    failed = set(load_json(failed_path))

    hits = seed_hits(posts, cfg["city"].get("hashtags", []))
    ranked = sorted(sources, key=lambda u: len(hits.get(u, set())), reverse=True)
    wanted = [u.lower() for u in cfg["city"].get("extra_accounts", [])] + ranked
    todo = list(dict.fromkeys(u for u in wanted if u not in profiles and u not in failed))
    if cfg["limits"]["max_profiles"]:
        todo = todo[:cfg["limits"]["max_profiles"]]
    log.info(f"{len(todo)} new profiles to look up, about ${len(todo) * cfg["limits"]["usd_per_result"]:.2f}")
    if dry_run or not todo:
        return

    # Batches, so a crash or the cost cap loses at most one batch of paid lookups.
    spent, fetched, returned, missing = 0.0, 0, set(), set()
    for start in range(0, len(todo), cfg["apify"]["enrich_batch_size"]):
        budget = remaining_budget(cfg, spent)
        if budget is not None and budget < cfg["limits"]["min_remaining_usd"]:
            log.warning("  Reached max_run_usd. Run enrich again to continue.")
            break
        batch = todo[start:start + cfg["apify"]["enrich_batch_size"]]
        items, cost, status = run_actor(cfg["apify"]["profile_actor"], {"usernames": batch}, budget, run_timeout_seconds=cfg["apify"]["run_timeout_seconds"])
        spent += cost
        fetched += len(items)
        got = set()
        for item in items:
            if item.get("username") and not item.get("error"):
                profiles[item["username"].lower()] = slim_profile(item)
                got.add(item["username"].lower())
        returned |= got
        save_json(path, list(profiles.values()))
        if status != "SUCCEEDED":
            break  # a cost-capped run stops early, so its misses are not real misses
        missing |= set(batch) - got
        if missing:
            save_json(failed_path, sorted(failed | missing))
    if missing:
        log.info(f"  {len(missing)} handles returned nothing; listed in {failed_path.relative_to(ROOT)} and skipped next time")
        log.debug(f"  missing: {sorted(missing)}")
    log.info(f"{fetched} profiles fetched for ${spent:.3f}, {len(profiles)} saved in total")
    record_run({"stage": "enrich", "city": cfg["slug"], "requested": len(todo), "fetched": len(returned),
                "failed": len(missing), "profiles_total": len(profiles), "apify_usd": spent})


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def metrics(profile: dict) -> dict:
    """Computes the numeric sheet columns from a profile and its latest posts."""
    latest = profile.get("latestPosts") or []
    followers = profile.get("followersCount") or 0
    # Instagram reports hidden like counts as -1.
    likes = [max(p.get("likesCount") or 0, 0) for p in latest]
    comments = [max(p.get("commentsCount") or 0, 0) for p in latest]
    avg_likes = sum(likes) / len(likes) if likes else 0
    avg_comments = sum(comments) / len(comments) if comments else 0
    dates = [d for d in (parse_time(p.get("timestamp")) for p in latest) if d]
    views = [p.get('videoViewCount', p.get('videoPlayCount')) for p in latest if not p.get('isPinned')]
    views = [v for v in views if isinstance(v, (int, float)) and v >= 0]
    last = max(dates) if dates else None
    return {
        "followers": followers,
        "median_reel_views": median(views) if views else "",
        "posts": profile.get("postsCount") or 0,
        "last_post": last,
        "last_post_date": last.date().isoformat() if last else "",
        "avg_likes": round(avg_likes),
        "avg_comments": round(avg_comments),
        "engagement_rate": round((avg_likes + avg_comments) / followers, 4) if followers else 0,
    }


def has_word(text: str, words: list[str]) -> str | None:
    """Returns the first of `words` found in `text` as a whole word, ignoring case."""
    for word in words:
        if re.search(rf"(?<!\w){re.escape(word.lower())}(?!\w)", text):
            return word
    return None


def active_weeks(profile: dict, filters: dict) -> int:
    now = datetime.now(timezone.utc)
    weeks = set()
    for post in profile.get('latestPosts') or []:
        date = parse_time(post.get('timestamp'))
        if date:
            age = (now - date).total_seconds() / 86400
            if 0 <= age < filters['activity_window_days']:
                weeks.add(int(age // filters['activity_bucket_days']))
    return len(weeks)


def activity_review_note(profile: dict, filters: dict) -> str:
    required = filters['min_active_weeks']
    observed = active_weeks(profile, filters) if required else 0
    if required and observed < required and not filters['strict_weekly_activity']:
        return f"manual review: weekly activity unverified in limited post history ({observed}/{required} windows)"
    return ''


def hard_filter(profile: dict, m: dict, filters: dict) -> str | None:
    """Applies the free, code-only filters.

    Returns:
        None if the profile passes, else a short reason it was dropped.
    """
    if filters["exclude_private"] and profile.get("private"):
        return "private"
    if m["followers"] < filters["min_followers"]:
        return "too few followers"
    if filters["max_followers"] and m["followers"] > filters["max_followers"]:
        return "too many followers"
    if m["posts"] < filters["min_posts"]:
        return "too few posts"
    if not m["last_post"]:
        return "no recent posts"
    if (datetime.now(timezone.utc) - m["last_post"]).days > filters["max_days_since_post"]:
        return "inactive"
    required_weeks = filters["min_active_weeks"]
    if filters['strict_weekly_activity'] and required_weeks and active_weeks(profile, filters) < required_weeks:
        return "inconsistent weekly activity"
    category = (profile.get("businessCategoryName") or "").lower()
    if category and category in {c.lower() for c in filters["business_categories"]}:
        return "business category"
    bio = f"{profile.get('biography') or ''} {profile.get('fullName') or ''}".lower()
    if has_word(bio, filters["business_words"]):
        return "business bio"
    paid_only = has_word(bio, filters["paid_only_words"])
    gifting_open = has_word(bio, filters["gifting_open_words"])
    if paid_only and (not gifting_open or has_word(bio, filters["barter_refusal_words"])):
        return "paid collabs only"
    return None


def system_prompt(cfg: dict, variant: str) -> str:
    brand, city = cfg["brand"], cfg["city"]
    hard_no = "\n".join(f"  - {x}" for x in brand["hard_no"])
    return cfg["prompts"]["system"].format(
        brand_name=brand['name'],
        brand_handle=brand['handle'],
        brand_description=brand['description'],
        city_name=city['city'],
        local_terms=', '.join(city.get('local_terms', [])),
        creator_criteria=brand['creator_criteria'],
        hard_no=hard_no,
        competitors=', '.join(brand['competitors']),
        sender_name=brand['sign_off'].split(',')[0],
        body_max_chars=cfg['dm']['body_max_chars'],
        max_emojis=cfg['dm']['max_emojis'],
        variant_instruction=cfg['dm']['variants'][variant],
        offer=brand['offer'],
        deliverable=brand['deliverable'],
        cta=brand['cta'],
        sign_off=brand['sign_off'],
        tone=brand['tone'].strip(),
        stock_phrases=', '.join(cfg['dm']['stock_phrases']),
    )


def profile_text(profile: dict, cfg: dict) -> str:
    captions = [
        (p.get("caption") or "")[:cfg["llm"]["caption_chars"]]
        for p in (profile.get("latestPosts") or [])[:cfg["llm"]["captions_per_profile"]]
    ]
    return json.dumps({
        "handle": profile.get("username"),
        "name": profile.get("fullName"),
        "bio": profile.get("biography"),
        "followers": profile.get("followersCount"),
        "business_category": profile.get("businessCategoryName"),
        "link": profile.get("externalUrl"),
        "recent_captions": captions,
        "language_note": "Caption language only; spoken language requires media review. Other and Unknown are valid.",
    }, ensure_ascii=False)


def classify(client: anthropic.Anthropic, cfg: dict, profile: dict, variant: str) -> tuple[Assessment | None, int, int]:
    """Asks the LLM to classify one creator and draft their DM.

    Returns:
        The assessment (None on a refusal), input tokens and output tokens.
    """
    response = client.messages.parse(
        model=cfg["llm"]["model"],
        max_tokens=cfg["llm"]["max_output_tokens"],
        system=system_prompt(cfg, variant),
        messages=[{"role": "user", "content": profile_text(profile, cfg)}],
        output_format=Assessment,
        # Haiku 5.5 thinks at medium effort by default, which was ~90% of output
        # tokens here. Screening a bio and writing a short DM needs little of it.
        output_config={"effort": cfg["llm"]["effort"]},
    )
    u = response.usage
    log.debug(f"  {profile.get('username')}: stop={response.stop_reason} tokens in={u.input_tokens} out={u.output_tokens}")
    assessment = None if response.stop_reason == "refusal" else response.parsed_output
    return assessment, u.input_tokens, u.output_tokens


def explicit_text_mismatch(profile: dict, cfg: dict) -> bool:
    """Only repeated explicit ad/repost disclosures justify a text-only content rejection."""
    captions = [(row.get('caption') or '').casefold()[:cfg['llm']['caption_chars']]
                for row in (profile.get('latestPosts') or [])[:cfg['llm']['captions_per_profile']]]
    captions = [text for text in captions if text.strip()]
    settings = cfg['screening']
    if len(captions) < settings['content_rejection_min_captions']:
        return False
    for key in ('explicit_promo_markers', 'explicit_repost_markers'):
        if sum(bool(has_word(text, settings[key])) for text in captions)/len(captions) >= settings['content_rejection_fraction']:
            return True
    return False


def stock_note(dm: str, cfg: dict) -> str:
    """Returns a note naming any stock phrases in a DM, or an empty string."""
    found = [s for s in cfg["dm"]["stock_phrases"] if s in dm.lower()]
    return f"rewrite stock phrases: {', '.join(found)}" if found else ""


def read_handles(pattern: str) -> set[str]:
    handles = set()
    for path in RESULTS.glob(pattern):
        if path.name not in {f"{path.parent.name}_creators.csv", f"{path.parent.name}_rejected.csv"}:
            continue
        with open(path, newline="") as f:
            handles |= {row["handle"].lower() for row in csv.DictReader(f)}
    return handles


def rejected_handles(cfg: dict) -> set[str]:
    """Global safety/fit rejections stay global; locality rejections belong to a city."""
    handles = set()
    local_reasons = set(cfg['screening']['city_specific_rejection_reasons'])
    for path in RESULTS.glob("*/*_rejected.csv"):
        if path.name != f"{path.parent.name}_rejected.csv":
            continue
        with path.open(newline="") as f:
            for row in csv.DictReader(f):
                if path.parent.name == cfg['slug'] or row['reason'] not in local_reasons:
                    handles.add(row['handle'].lower())
    return handles


def append_row(path: Path, columns: list[str], row: dict) -> None:
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow(row)


def build(cfg: dict, no_llm: bool, limit: int | None) -> None:
    """Filters profiles, classifies the survivors and appends new creators to the CSV.

    Kept creators and safety/fit rejections are skipped globally; locality
    rejections are city-specific. Existing human edits are never overwritten.
    """
    slug = cfg["slug"]
    profiles = load_json(raw(slug, 'profiles'))
    if not profiles:
        sys.exit("No profiles yet. Run enrich first.")
    # Every build reads all cities' CSVs to skip known creators, so two builds at
    # once could both keep the same person. The lock makes the second one stop.
    DATA.mkdir(exist_ok=True)
    with open(DATA / ".build.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Another build is running. Run one city at a time.")
        _build_locked(cfg, profiles, no_llm, limit)


def _build_locked(cfg: dict, profiles: list[dict], no_llm: bool, limit: int | None) -> None:
    slug = cfg['slug']
    retries_path = raw(slug, 'retries')
    tries = Counter(load_json(retries_path) or {})
    hits = seed_hits(load_json(raw(slug, 'posts')), cfg["city"].get("hashtags", []))
    sources = discovery_sources(cfg)
    seen = read_handles("*/*_creators.csv") | rejected_handles(cfg)

    dropped: Counter[str] = Counter()
    candidates = []
    for profile in profiles:
        handle = profile["username"].lower()
        if handle in seen:
            dropped["already in a CSV"] += 1
            continue
        if tries[handle] >= cfg["llm"]["max_creator_attempts"]:
            dropped[f"failed {cfg['llm']['max_creator_attempts']} Haiku calls"] += 1
            continue
        m = metrics(profile)
        reason = hard_filter(profile, m, cfg["filters"])
        if reason:
            dropped[reason] += 1
            log.debug(f"  drop {handle}: {reason} (followers={m['followers']}, posts={m['posts']}, last={m['last_post_date']})")
            continue
        tags = hits.get(handle, set())
        candidates.append({
            **m,
            "handle": handle,
            "profile_url": f"https://www.instagram.com/{handle}/",
            "name": profile.get("fullName") or "",
            "seed_hits": len(tags),
            "source": ";".join(sorted(sources.get(handle, {"unknown"}))),
            "_profile": profile,
            "notes": activity_review_note(profile, cfg["filters"]),
        })
    candidates.sort(key=lambda c: (c["seed_hits"], c["engagement_rate"]), reverse=True)
    log.info(f"{len(profiles)} profiles, {len(candidates)} pass the hard filters")
    for reason, n in dropped.most_common():
        log.info(f"  dropped {n}: {reason}")
    if limit:
        candidates = candidates[:limit]

    if no_llm:
        path = city_dir(slug) / f"{slug}_preview.csv"
        path.unlink(missing_ok=True)
        for c in candidates:
            append_row(path, PREVIEW_COLUMNS, c)
        record_run({"stage": "build", "city": slug, "no_llm": True, "profiles": len(profiles),
                    "candidates": len(candidates), "dropped": dict(dropped)})
        log.info(f"Wrote {len(candidates)} rows to {path.relative_to(ROOT)} (no LLM, not the real output)")
        return

    # Extra retries because parallel calls hit rate limits sooner.
    client = anthropic.Anthropic(api_key=secret("ANTHROPIC_API_KEY"), max_retries=cfg["llm"]["request_retries"])
    out = city_dir(slug) / f"{slug}_creators.csv"
    rejected = city_dir(slug) / f"{slug}_rejected.csv"
    # Alternate A/B across runs too, so the split stays even as rows are appended.
    written = len(read_handles(f"{slug}/{slug}_creators.csv"))
    kept = skipped = rejected_n = tokens_in = tokens_out = 0
    pool = ThreadPoolExecutor(max_workers=cfg["llm"]["workers"])
    jobs = {}
    variants = list(cfg["dm"]["variants"])
    for n, c in enumerate(candidates):
        variant = variants[(written + n) % len(variants)]
        jobs[pool.submit(classify, client, cfg, c["_profile"], variant)] = (c, variant)
    try:
        # Rows are written as each call finishes, so an interrupted run keeps
        # everything already paid for. Sort the Sheet afterwards if order matters.
        for i, job in enumerate(as_completed(jobs), 1):
            c, variant = jobs[job]
            try:
                a, t_in, t_out = job.result()
            except anthropic.AuthenticationError:
                pool.shutdown(cancel_futures=True)
                sys.exit("ANTHROPIC_API_KEY was rejected. Check .env.")
            except Exception as e:  # one bad creator must not kill a paid run
                log.warning(f"  {c['handle']}: {e.__class__.__name__}, will retry next run")
                log.debug(f"  {c['handle']}: {e!r}")
                tries[c["handle"]] += 1
                skipped += 1
                continue
            tokens_in += t_in
            tokens_out += t_out
            if a is None:
                log.warning(f"  {c['handle']}: model declined, will retry next run")
                tries[c["handle"]] += 1
                skipped += 1
                continue

            save_json(DATA / 'evidence' / slug / 'text' / f"{c['handle']}.json", {
                'source': 'captions_only', 'model': cfg['llm']['model'],
                'at': datetime.now(timezone.utc).isoformat(), 'assessment': a.model_dump()})
            if a.content_fit == 'reject' and not explicit_text_mismatch(c['_profile'], cfg):
                a.content_fit = 'review'
                a.content_fit_reason = 'Media check required; sparse captions do not prove a content mismatch. '+a.content_fit_reason

            if not a.is_creator:
                reason = "not a creator"
            elif a.brand_safety in cfg["screening"]["reject_brand_safety"]:
                reason = f"brand safety: {a.brand_safety_reason}"
            elif a.city_confidence not in cfg["screening"]["accepted_city_confidence"]:
                reason = "not local"
            elif a.content_fit in cfg["screening"]["reject_content_fit"]:
                reason = f"content fit: {a.content_fit_reason}"
            else:
                reason = None
            if reason:
                append_row(rejected, REJECTED_COLUMNS, {**c, "reason": reason})
                rejected_n += 1
                log.info(f"  [{i}/{len(candidates)}] {c['handle']}: rejected, {reason}")
                log.debug(f"  {c['handle']}: {a.model_dump_json()}")
                continue

            notes = "; ".join(n for n in (
                c.get("notes", ""),
                "caption language unclear/unsupported: verify spoken language" if a.language in ("Other", "Unknown") else "",
                "DM missing: inspect a real post before personalizing outreach" if not a.dm.strip() else "",
                cfg["screening"]["manual_review_note"],
                f"content fit review: {a.content_fit_reason}" if a.content_fit == "review" else "",
                f"brand safety review: {a.brand_safety_reason}" if a.brand_safety == "review" else "",
                f"dm over {cfg['dm']['warn_total_chars']} chars, trim before sending" if len(a.dm) > cfg["dm"]["warn_total_chars"] else "",
                stock_note(a.dm, cfg),
            ) if n)
            append_row(out, CREATOR_COLUMNS, {
                **c, **a.model_dump(exclude={"dm"}),
                "dm_variant": variant, "dm_draft": a.dm,
                "status": "new" if a.dm.strip() else "needs_profile_review", "notes": notes,
            })
            kept += 1
            log.debug(f"  {c['handle']}: {a.model_dump_json()}")
            log.info(f"  [{i}/{len(candidates)}] {c['handle']}: kept ({a.category}, {a.city_confidence})")
    finally:
        pool.shutdown(cancel_futures=True)
        if tries:
            save_json(retries_path, dict(tries))

    log.info(f"{kept} creators added to {out.relative_to(ROOT)}, {rejected_n} rejected, {skipped} to retry")
    log.info(f"Tokens: {tokens_in} in, {tokens_out} out")
    record_run({"stage": "build", "city": slug, "model": cfg["llm"]["model"], "profiles": len(profiles),
                "candidates": len(candidates), "kept": kept, "rejected": rejected_n, "retry": skipped,
                "tokens_in": tokens_in, "tokens_out": tokens_out, "dropped": dict(dropped)})


def compare(cfg: dict) -> None:
    """Free source comparison, including overlapping handles in each source's counts."""
    sources = discovery_sources(cfg)
    profiles = {p["username"].lower(): p for p in load_json(raw(cfg['slug'], 'profiles'))}
    kept = read_handles("*/*_creators.csv")
    rejected = rejected_handles(cfg)
    costs: Counter = Counter()
    if (LOGS / "runs.jsonl").exists():
        for line in (LOGS / "runs.jsonl").read_text().splitlines():
            run = json.loads(line)
            if run.get("city") == cfg['slug'] and run.get("stage") == "collect":
                costs[run.get("source", "hashtag")] += run.get("apify_usd", 0)
    path = city_dir(cfg['slug']) / f"{cfg['slug']}_comparison.csv"
    columns = ["source", "discovered", "exclusive", "enriched", "pass_filters", "kept", "rejected", "collection_usd"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for source in sorted(set(costs) | {s for ss in sources.values() for s in ss}):
            handles = {h for h, ss in sources.items() if source in ss}
            enriched = handles & profiles.keys()
            row = {"source": source, "discovered": len(handles),
                   "exclusive": sum(len(sources[h]) == 1 for h in handles),
                   "enriched": len(enriched),
                   "pass_filters": sum(hard_filter(profiles[h], metrics(profiles[h]), cfg['filters']) is None for h in enriched),
                   "kept": len(handles & kept), "rejected": len(handles & rejected),
                   "collection_usd": round(costs[source], 4)}
            writer.writerow(row)
            log.info(str(row))
    log.info(f"Wrote {path.relative_to(ROOT)}. Source counts overlap; costs are collection only, across all runs.")


def run_all(dry_run: bool, no_llm: bool) -> None:
    with (ROOT / 'config' / 'config.toml').open('rb') as f:
        batch = tomllib.load(f)['batch']
    cities = batch['cities']
    if not cities or len(set(cities)) != len(cities) or any(Path(city).name != city for city in cities):
        raise ValueError('batch.cities must be unique city filenames')
    if batch['source'] not in ('hashtags', 'profiles', 'reels', 'keywords', 'all'):
        raise ValueError('Invalid batch.source')
    configs = [load_config(str(ROOT / 'config' / 'cities' / f'{city}.toml')) for city in cities]
    for cfg in configs:
        if batch['source'] != 'hashtags':
            discovery_queries(cfg, batch['source'])
    for cfg in configs:
        # Close handlers between cities to keep each city's audit log separate.
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)
        setup_logging('all', cfg['slug'])
        log.info(f"City {cfg['city']['city']}: {batch['source']}, "
                 f"{cfg['limits']['results_per_keyword']} results per keyword, "
                 f"spending cap={cfg['limits']['max_run_usd'] or 'none'}, "
                 f"profile cap={cfg['limits']['max_profiles'] or 'none'}")
        collect(cfg, dry_run, batch['source'])
        if dry_run:
            continue
        if discovery_sources(cfg):
            enrich(cfg, False)
        if load_json(raw(cfg['slug'], 'profiles')):
            build(cfg, no_llm, None)
        compare(cfg)


def main() -> None:
    # override=True: the project .env wins over any key already exported in the shell.
    load_dotenv(ROOT / ".env", override=True)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="stage", required=True)
    p = sub.add_parser("run-all", help="collect, enrich, screen and compare every configured city")
    p.add_argument("--dry-run", action="store_true", help="show discovery estimates without API calls")
    p.add_argument("--no-llm", action="store_true", help="write free filter previews instead of paid assessments")
    for stage in ("collect", "enrich"):
        p = sub.add_parser(stage)
        p.add_argument("city_file")
        p.add_argument("--dry-run", action="store_true", help="print the cost estimate and stop")
        if stage == "collect":
            p.add_argument("--source", choices=["hashtags", "profiles", "reels", "keywords", "all"], default=None,
                           help="keywords runs both profile and reel searches; all also collects hashtags")
            p.add_argument("--refresh", action="store_true", help="rerun completed keyword searches (spends again)")
            p.add_argument("--keywords-file", help="text file, one keyword phrase per line; overrides city keywords")
    p = sub.add_parser("show-config", help="print merged settings without secrets or API calls")
    p.add_argument("city_file")
    p = sub.add_parser("compare", help="write a free discovery source comparison CSV")
    p.add_argument("city_file")
    p = sub.add_parser("build")
    p.add_argument("city_file")
    p.add_argument("--no-llm", action="store_true", help="filters only, write data/results/<city>/<city>_preview.csv")
    p.add_argument("--limit", type=int, help="only process the first N candidates")
    args = parser.parse_args()

    if args.stage == "run-all":
        run_all(args.dry_run, args.no_llm)
        return
    cfg = load_config(args.city_file)
    if args.stage == "show-config":
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
        return
    log_path = setup_logging(args.stage, cfg["slug"])
    log.debug(f"args: {vars(args)}")
    log.info(f"Logging to {log_path.relative_to(ROOT)}")
    if args.stage == "collect":
        collect(cfg, args.dry_run, args.source, args.keywords_file, args.refresh)
    elif args.stage == "enrich":
        enrich(cfg, args.dry_run)
    elif args.stage == "compare":
        compare(cfg)
    else:
        build(cfg, args.no_llm, args.limit)


if __name__ == "__main__":
    main()
