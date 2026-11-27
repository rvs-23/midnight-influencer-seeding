"""Find local micro-influencers for Midnight Binge and draft a first DM for each.

Three stages. Each saves its output in data/, so later stages can re-run
without paying for earlier ones again:

    collect  hashtag posts      -> data/<city>/raw/posts.json     (Apify credit)
    enrich   author profiles    -> data/<city>/raw/profiles.json  (Apify credit)
    build    filter, classify, draft DM
                                -> data/<city>/<city>_creators.csv    (Haiku calls)

Usage:
    uv run pipeline.py collect cities/dehradun.toml [--dry-run]
    uv run pipeline.py enrich  cities/dehradun.toml [--dry-run]
    uv run pipeline.py build   cities/dehradun.toml [--no-llm] [--limit N]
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
import tomllib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

import anthropic
from apify_client import ApifyClient
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
DATA = ROOT / "data"


def city_dir(slug: str) -> Path:
    """data/<city>/: the CSVs a person opens. Raw Apify JSON sits under raw/."""
    return DATA / slug


def raw(slug: str, name: str) -> Path:
    return DATA / slug / "raw" / f"{name}.json"
LOGS = ROOT / "logs"

log = logging.getLogger("seeding")

HASHTAG_ACTOR = "apify/instagram-hashtag-scraper"
PROFILE_ACTOR = "apify/instagram-profile-scraper"
# Reported free-plan price per result in USD. Only used for --dry-run estimates;
# the real cost is printed from Apify after each run.
PRICE_PER_RESULT = 0.0026
# Captions are cut to this length before going to the LLM, to bound cost.
CAPTION_CHARS = 400
# Profiles are looked up this many at a time, and saved after each batch.
ENRICH_BATCH = 100
# Only these Apify fields are saved. The full output is ~80 KB a profile, mostly
# image URLs and nested media the pipeline never reads.
POST_FIELDS = ("id", "url", "shortCode", "type", "ownerUsername", "caption", "hashtags",
               "mentions", "likesCount", "commentsCount", "timestamp", "locationName")
PROFILE_FIELDS = ("id", "username", "fullName", "biography", "followersCount", "followsCount",
                  "postsCount", "private", "verified", "isBusinessAccount",
                  "businessCategoryName", "externalUrl", "url")
CAPTIONS_PER_PROFILE = 12
# A creator whose Haiku call fails or is refused this many times is skipped for good.
MAX_TRIES = 3

CREATOR_COLUMNS = [
    "handle", "profile_url", "name", "followers", "posts", "last_post_date",
    "avg_likes", "avg_comments", "engagement_rate", "category", "city_confidence",
    "city_evidence", "brand_safety", "brand_safety_reason", "language", "hook",
    "seed_hits", "source", "dm_variant", "dm_draft", "approved", "status",
    "sent_date", "reply_date", "address", "tracking", "post_url", "notes",
]
REJECTED_COLUMNS = ["handle", "profile_url", "followers", "reason"]
PREVIEW_COLUMNS = CREATOR_COLUMNS[:9] + ["seed_hits", "source"]

# Phrases that mark a DM as machine-written. The prompt forbids them, and build
# flags any that slip through in the notes column for the person sending.
STOCK_PHRASES = [
    "amazing", "stunning", "love your vibe", "unforgettable", "so much energy",
    "came across your profile", "made us hungry", "stuck with me", "caught my eye",
    "caught our eye", "no pressure", "fancy a", "we'd love to", "hope you're doing well",
    "everyone has a midnight", "stayed with me", "stopped me", "caught my attention",
]

VARIANTS = {
    "A": "Open with their hook, so it is obvious you actually saw their post.",
    "B": "Open with the Midnight idea, the late-night snack moment everyone has, "
         "then connect it to their hook.",
}


class Assessment(BaseModel):
    """What the LLM returns for one creator."""

    is_creator: bool = Field(description="A person making their own content, not a business, brand, meme or aggregator page.")
    category: Literal["food", "lifestyle", "general", "other"]
    city_confidence: Literal["high", "medium", "low"]
    city_evidence: str = Field(description="The phrase that places them in the city, or 'none'.")
    brand_safety: Literal["ok", "review", "reject"]
    brand_safety_reason: str = Field(description="Which hard-no applies, or 'none'.")
    language: Literal["Hindi", "English", "Hinglish"]
    first_name: str = Field(description="Their first name if the profile shows one, else an empty string.")
    hook: str = Field(description="One specific recent post or topic the DM can mention.")
    dm: str = Field(description="The first message, ready to send. Empty if is_creator is false or brand_safety is reject.")


def setup_logging(stage: str, slug: str) -> Path:
    """Logs INFO to the console and DEBUG to logs/<timestamp>_<city>_<stage>.log.

    The file keeps per-handle detail (why each profile was dropped, every LLM
    verdict and its token usage) so a run can be audited after the fact.
    """
    LOGS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = LOGS / f"{stamp}_{slug}_{stage}.log"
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
        city_file: Path to a cities/<city>.toml file.

    Returns:
        The merged config. Keys: brand, filters, limits, llm, city, slug.
        A city's [filters] and [limits] tables override the shared ones key by key.
    """
    path = Path(city_file)
    with open(ROOT / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    with open(path, "rb") as f:
        city = tomllib.load(f)
    for table in ("filters", "limits"):
        cfg[table] = cfg[table] | city.pop(table, {})
    cfg["city"] = city
    cfg["slug"] = path.stem
    return cfg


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
    path.write_text(json.dumps(items, ensure_ascii=False, indent=1))


def slim_post(post: dict) -> dict:
    return {k: post[k] for k in POST_FIELDS if k in post}


def slim_profile(profile: dict) -> dict:
    slim = {k: profile[k] for k in PROFILE_FIELDS if k in profile}
    slim["latestPosts"] = [slim_post(p) for p in profile.get("latestPosts") or []]
    return slim


def run_actor(actor_id: str, run_input: dict, max_usd: float) -> tuple[list[dict], float, str]:
    """Runs an Apify actor and returns its dataset items.

    Args:
        actor_id: The actor, for example "apify/instagram-hashtag-scraper".
        run_input: The actor's input JSON.
        max_usd: Apify stops the run once it has charged this much.

    Returns:
        The dataset items (partial if the run hit the cost cap) the run's USD cost and its final status.
    """
    client = ApifyClient(secret("APIFY_TOKEN"))
    run = client.actor(actor_id).call(run_input=run_input, max_total_charge_usd=Decimal(str(max_usd)))
    if run is None:
        sys.exit(f"Apify did not start {actor_id}.")
    status = getattr(run.status, "value", run.status)
    cost = float(run.usage_total_usd or 0)
    log.info(f"Apify {actor_id}: {status}, cost ${cost:.3f}, run id {run.id}")
    if status != "SUCCEEDED":
        log.warning("  The run did not finish cleanly (often the cost cap). Saving what it returned.")
    return list(client.dataset(run.default_dataset_id).iterate_items()), cost, status


def collect(cfg: dict, dry_run: bool) -> None:
    """Fetches recent posts for each seed hashtag and merges them into the posts file."""
    tags = cfg["city"]["hashtags"]
    per_tag = cfg["limits"]["posts_per_hashtag"]
    total = len(tags) * per_tag
    log.info(f"{len(tags)} hashtags x {per_tag} posts = up to {total} posts, about ${total * PRICE_PER_RESULT:.2f}")
    if dry_run:
        return

    items, cost, _ = run_actor(
        HASHTAG_ACTOR,
        {"hashtags": tags, "resultsType": "posts", "resultsLimit": per_tag},
        cfg["limits"]["max_run_usd"],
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
    record_run({"stage": "collect", "city": cfg["slug"], "fetched": len(items), "unusable": unusable,
                "posts_total": len(posts), "authors": len(authors), "apify_usd": cost})
    if unusable:
        log.warning(f"  {unusable} items had no ownerUsername. If that is most of them, the actor's output fields changed.")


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
    if not posts:
        sys.exit("No posts yet. Run collect first.")
    path = raw(cfg['slug'], 'profiles')
    profiles = {p["username"].lower(): slim_profile(p) for p in load_json(path)}
    # Handles Apify could not return (deleted, renamed, private-blocked). Skipped
    # on later runs so the same dead lookup is not paid for every time.
    failed_path = raw(cfg['slug'], 'failed_profiles')
    failed = set(load_json(failed_path))

    hits = seed_hits(posts, cfg["city"]["hashtags"])
    ranked = sorted(hits, key=lambda u: len(hits[u]), reverse=True)
    wanted = [u.lower() for u in cfg["city"].get("extra_accounts", [])] + ranked
    todo = list(dict.fromkeys(u for u in wanted if u not in profiles and u not in failed))[: cfg["limits"]["max_profiles"]]
    log.info(f"{len(todo)} new profiles to look up, about ${len(todo) * PRICE_PER_RESULT:.2f}")
    if dry_run or not todo:
        return

    # Batches, so a crash or the cost cap loses at most one batch of paid lookups.
    spent, fetched, returned, missing = 0.0, 0, set(), set()
    for start in range(0, len(todo), ENRICH_BATCH):
        budget = cfg["limits"]["max_run_usd"] - spent
        if budget < 0.05:
            log.warning("  Reached max_run_usd. Run enrich again to continue.")
            break
        batch = todo[start:start + ENRICH_BATCH]
        items, cost, status = run_actor(PROFILE_ACTOR, {"usernames": batch}, budget)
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
    last = max(dates) if dates else None
    return {
        "followers": followers,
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


def hard_filter(profile: dict, m: dict, filters: dict) -> str | None:
    """Applies the free, code-only filters.

    Returns:
        None if the profile passes, else a short reason it was dropped.
    """
    if profile.get("private"):
        return "private"
    if m["followers"] < filters["min_followers"]:
        return "too few followers"
    if m["followers"] > filters["max_followers"]:
        return "too many followers"
    if m["posts"] < filters["min_posts"]:
        return "too few posts"
    if not m["last_post"]:
        return "no recent posts"
    if (datetime.now(timezone.utc) - m["last_post"]).days > filters["max_days_since_post"]:
        return "inactive"
    category = (profile.get("businessCategoryName") or "").lower()
    if category and category in {c.lower() for c in filters["business_categories"]}:
        return "business category"
    bio = f"{profile.get('biography') or ''} {profile.get('fullName') or ''}".lower()
    if has_word(bio, filters["business_words"]):
        return "business bio"
    if has_word(bio, filters["paid_only_words"]):
        return "paid collabs only"
    return None


def system_prompt(cfg: dict, variant: str) -> str:
    brand, city = cfg["brand"], cfg["city"]
    hard_no = "\n".join(f"  - {x}" for x in brand["hard_no"])
    return f"""You screen Instagram creators for {brand['name']} (@{brand['handle']}), a flavoured makhana snack brand, and write the first DM of a barter offer.

Trial city: {city['city']}. Words that signal a local: {', '.join(city.get('local_terms', []))}.

Judge only from the profile and recent captions you are given.
- is_creator: a person making their own content. Businesses, brands, meme pages and aggregator pages are not creators.
- category: food, lifestyle, general (mixed personal content), or other.
- city_confidence: high if the bio or captions clearly place them in {city['city']}, medium if some posts are local, low if nothing is. Quote the phrase in city_evidence.
- brand_safety: reject if any hard-no applies, review if unsure, ok otherwise.
  Hard no:
{hard_no}
  Competing brands: {', '.join(brand['competitors'])}.
- language: what their captions are mostly written in.
- hook: one concrete detail from a post of their own: the dish, the place, the thing they made, or a line they wrote. Not an event or trend many people posted about, and not a hashtag.

Then write dm, the first message. {brand['sign_off'].split(',')[0]} sends it by hand from the brand page, so it must read like one person typing to another.
- Write in the creator's language: English, Hindi or Hinglish, matching how they caption.
- At most 300 characters before the sign-off. Short sentences. No links, no hashtags, at most one emoji.
- Greet them by first name if you have one.
- {VARIANTS[variant]}
- Mention the hook plainly, in their terms: "your aloo tikki chaat from Paltan Bazaar", not "your amazing food content".
- Say who we are in one plain clause: we make flavoured makhana.
- Make the offer in your own words: {brand['offer']}, for {brand['deliverable']}.
- End with a question they can answer with a yes ({brand['cta']}). Then a new line: "- {brand['sign_off']}"
- Brand tone: {brand['tone'].strip()}

The DM must not read as written by a machine:
- Never use these, or anything like them: {', '.join(STOCK_PHRASES)}. Praise adjectives in place of a detail count too.
- No neat contrasts like "not just a snack, it's a moment", and no lists of three.
- Do not reuse the tone wording above as phrases. Say the Midnight idea in plain words, once at most.
- Read it aloud in your head. If a 25-year-old wouldn't type it to a stranger, rewrite it.
Leave dm empty if is_creator is false or brand_safety is reject. Write it for everyone else, including review; a person decides."""


def profile_text(profile: dict) -> str:
    captions = [
        (p.get("caption") or "")[:CAPTION_CHARS]
        for p in (profile.get("latestPosts") or [])[:CAPTIONS_PER_PROFILE]
    ]
    return json.dumps({
        "handle": profile.get("username"),
        "name": profile.get("fullName"),
        "bio": profile.get("biography"),
        "followers": profile.get("followersCount"),
        "business_category": profile.get("businessCategoryName"),
        "link": profile.get("externalUrl"),
        "recent_captions": captions,
    }, ensure_ascii=False)


def classify(client: anthropic.Anthropic, cfg: dict, profile: dict, variant: str) -> tuple[Assessment | None, int, int]:
    """Asks the LLM to classify one creator and draft their DM.

    Returns:
        The assessment (None on a refusal), input tokens and output tokens.
    """
    response = client.messages.parse(
        model=cfg["llm"]["model"],
        max_tokens=4000,
        system=system_prompt(cfg, variant),
        messages=[{"role": "user", "content": profile_text(profile)}],
        output_format=Assessment,
        # Haiku 5.5 thinks at medium effort by default, which was ~90% of output
        # tokens here. Screening a bio and writing a short DM needs little of it.
        output_config={"effort": cfg["llm"].get("effort", "low")},
    )
    u = response.usage
    log.debug(f"  {profile.get('username')}: stop={response.stop_reason} tokens in={u.input_tokens} out={u.output_tokens}")
    assessment = None if response.stop_reason == "refusal" else response.parsed_output
    return assessment, u.input_tokens, u.output_tokens


def stock_note(dm: str) -> str:
    """Returns a note naming any stock phrases in a DM, or an empty string."""
    found = [s for s in STOCK_PHRASES if s in dm.lower()]
    return f"rewrite stock phrases: {', '.join(found)}" if found else ""


def read_handles(pattern: str) -> set[str]:
    handles = set()
    for path in DATA.glob(pattern):
        with open(path, newline="") as f:
            handles |= {row["handle"].lower() for row in csv.DictReader(f)}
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

    Creators already in any city's creators or rejected CSV are skipped, so the
    LLM is only paid for once per creator and human edits are never overwritten.
    """
    slug = cfg["slug"]
    profiles = load_json(raw(slug, 'profiles'))
    if not profiles:
        sys.exit("No profiles yet. Run enrich first.")
    # Every build reads all cities' CSVs to skip known creators, so two builds at
    # once could both keep the same person. The lock makes the second one stop.
    DATA.mkdir(exist_ok=True)
    lock = open(DATA / ".build.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another build is running. Run one city at a time.")
    retries_path = raw(slug, 'retries')
    tries = Counter(load_json(retries_path) or {})
    hits = seed_hits(load_json(raw(slug, 'posts')), cfg["city"]["hashtags"])
    seen = read_handles("*/*_creators.csv") | read_handles("*/*_rejected.csv")

    dropped: Counter[str] = Counter()
    candidates = []
    for profile in profiles:
        handle = profile["username"].lower()
        if handle in seen:
            dropped["already in a CSV"] += 1
            continue
        if tries[handle] >= MAX_TRIES:
            dropped[f"failed {MAX_TRIES} Haiku calls"] += 1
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
            "source": "hashtag" if tags else "extra_accounts",
            "_profile": profile,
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
    client = anthropic.Anthropic(api_key=secret("ANTHROPIC_API_KEY"), max_retries=5)
    out = city_dir(slug) / f"{slug}_creators.csv"
    rejected = city_dir(slug) / f"{slug}_rejected.csv"
    # Alternate A/B across runs too, so the split stays even as rows are appended.
    written = len(read_handles(f"{slug}/{slug}_creators.csv"))
    kept = skipped = rejected_n = tokens_in = tokens_out = 0
    pool = ThreadPoolExecutor(max_workers=cfg["llm"].get("workers", 8))
    jobs = {}
    for n, c in enumerate(candidates):
        variant = "AB"[(written + n) % 2]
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

            if not a.is_creator:
                reason = "not a creator"
            elif a.brand_safety == "reject":
                reason = f"brand safety: {a.brand_safety_reason}"
            elif a.city_confidence == "low":
                reason = "not local"
            else:
                reason = None
            if reason:
                append_row(rejected, REJECTED_COLUMNS, {**c, "reason": reason})
                rejected_n += 1
                log.info(f"  [{i}/{len(candidates)}] {c['handle']}: rejected, {reason}")
                log.debug(f"  {c['handle']}: {a.model_dump_json()}")
                continue

            notes = "; ".join(n for n in (
                "dm over 400 chars, trim before sending" if len(a.dm) > 400 else "",
                stock_note(a.dm),
            ) if n)
            append_row(out, CREATOR_COLUMNS, {
                **c, **a.model_dump(exclude={"dm"}),
                "dm_variant": variant, "dm_draft": a.dm, "status": "new", "notes": notes,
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


def main() -> None:
    # override=True: the project .env wins over any key already exported in the shell.
    load_dotenv(ROOT / ".env", override=True)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="stage", required=True)
    for stage in ("collect", "enrich"):
        p = sub.add_parser(stage)
        p.add_argument("city_file")
        p.add_argument("--dry-run", action="store_true", help="print the cost estimate and stop")
    p = sub.add_parser("build")
    p.add_argument("city_file")
    p.add_argument("--no-llm", action="store_true", help="filters only, write data/<city>/<city>_preview.csv")
    p.add_argument("--limit", type=int, help="only process the first N candidates")
    args = parser.parse_args()

    cfg = load_config(args.city_file)
    log_path = setup_logging(args.stage, cfg["slug"])
    log.debug(f"args: {vars(args)}")
    log.info(f"Logging to {log_path.relative_to(ROOT)}")
    if args.stage == "collect":
        collect(cfg, args.dry_run)
    elif args.stage == "enrich":
        enrich(cfg, args.dry_run)
    else:
        build(cfg, args.no_llm, args.limit)


if __name__ == "__main__":
    main()
