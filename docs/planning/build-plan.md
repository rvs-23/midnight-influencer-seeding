# Midnight influencer seeding: build plan (internal)

Status: built and run on 2026-11-15 for Dehradun, Delhi, Guwahati and Shillong (64 creators kept). The README has the current behaviour; this plan is kept as the original design. Figures marked (reported) come from third-party write-ups; vendor and Meta pages could not be opened from the cloud session.

Brand facts (from the website repo, `../midnightbinge-core`): Midnight Binge, flavoured makhana; Instagram `@midnightbinge.in`; 20g at ₹50 and 60g at ₹150 per flavour. The website links to Blinkit, Zepto and Amazon, but the brand is not on any e-commerce yet. They ship from Delhi and handle shipping themselves.

## 1. Scope of the trial

- One city, one Google Sheet tab. Suggest Delhi over Dehradun: samples ship locally, and the 1K–10K creator pool is far larger. The seed examples below use Dehradun; a Delhi config is the same shape.
- Target: 50–100 qualified creators in the sheet, about 70 DMs sent over 7 days, ₹0 tooling spend. The real cost is samples and shipping: 20 packs of 3 × 60g is about ₹9,000 at MRP, plus courier.
- Automated: discovery, enrichment, filtering, classification, message drafting.
- Manual: profile glance, sending the DM, replies, shipping.
- Out of scope for now: automated sending, reply automation, scoring model, multi-city runs.

## 2. Constraints we are designing around

| Constraint | Consequence |
|---|---|
| Instagram's API cannot start a conversation; a person must message first | DMs are sent by hand |
| Midnight page is 6 months old with 130 followers | Start at about 10 cold DMs a day (vendor estimates say 10–20 for young accounts); DMs land in Requests |
| Meta hashtag search and Business Discovery need App Review for accounts we do not manage (reported) | Not usable for the trial |
| Creator Marketing Hub needs a verified business portfolio and linked Facebook Page (reported) | Revisit at scale |
| Cloud session cannot reach instagram.com or apify.com | Script runs on a laptop |
| Scraping breaks Instagram's terms | No Midnight credentials anywhere in the pipeline; low volume; public data only |

## 3. Collection options

| Rank | Option | Use |
|---|---|---|
| 1 | Apify free tier: $5 credit a month, no card (reported); official hashtag and profile actors about $2.60 per 1,000 results on the free plan (reported) | Primary |
| 2 | Free directories: Heepsy (500 search results a month, reported), Adda (city filter on free tier, 5 saves, reported), Qoruz, Wobb | Hand-added seeds; also a sanity check on our list |
| 3 | Instaloader on a laptop with a throwaway account; about 200 requests an hour, frequent 429s | Fallback if Apify credit runs out |

Budget check for option 1: 1,000 hashtag posts (about $2.60) plus 500 profile lookups (about $1.30) is about $3.90 of the $5.

## 4. Pipeline

```
seeds (hashtags, locations)
  -> collect posts            Apify hashtag actor
  -> unique authors           dedupe on username
  -> enrich profiles          Apify profile actor
  -> hard filters             followers, activity, account type
  -> LLM classify             category, city confidence, brand safety
  -> draft DM                 LLM, one per creator
  -> Google Sheet             one tab per city
  -> human review and send
```

### 4.1 Seeds

Per-city config file, for example `config/cities/dehradun.toml`:

- Hashtags: `dehradunfoodie`, `doonfoodie`, `dehradunblogger`, `dehradunfood`, `doondiaries`, `dehradundiaries`, `uttarakhandfoodie`
- Known local accounts to expand from: `doonfoodtales`, `cafes_of_dehradun`, `foodicted.fellow`
- Optional: location pages of popular cafés

Scaling to a new city is a new config file and a new tab.

### 4.2 Collect

- Run the hashtag actor for each seed, about 150 recent posts each.
- Keep `ownerUsername`, post URL, caption, likes, comments, timestamp, location if present.
- Dedupe authors; count how many seed hashtags each author appears under (a cheap locality signal).

### 4.3 Enrich

- Profile actor on unique authors, capped at 500.
- Keep: followers, following, post count, bio, external link, business category, public email, last post date, last 6–12 captions.

### 4.4 Hard filters (code, no LLM)

- Followers between 1,000 and 10,000.
- Posted in the last 30 days.
- At least 20 posts.
- Not private.
- Drop obvious businesses (restaurants, shops) by business category and bio keywords.

### 4.5 LLM classification

One call per surviving profile, input is bio plus recent captions, output is JSON:

- `category`: food, lifestyle, general, other
- `is_creator`: true or false (person making content versus a business or meme page)
- `city_confidence`: high, medium, low, with the evidence phrase
- `brand_safety`: ok, review, reject, with reason (obscene, alcohol, betting, competitor)
- `language`: Hindi, English, Hinglish
- `hook`: one specific thing from a recent post to reference in the DM

Captions only catch part of the brand-safety risk; visuals are checked by the human glance before sending.

### 4.6 DM draft

- Template with variables: creator first name, hook, offer, CTA.
- CTA per his answer: reply with a delivery address if interested.
- Under 400 characters, signed by a named person, no links in the first message.
- Two variants (A/B) so the trial also tells us which message works.

### 4.7 Sheet schema (one tab per city)

| Column | Filled by |
|---|---|
| handle, profile_url, name | script |
| followers, posts, last_post_date, avg_likes, avg_comments, engagement_rate | script |
| category, city_confidence, brand_safety, language | LLM |
| seed_hits, source (apify, directory, manual) | script |
| dm_draft, dm_variant | LLM |
| approved (Y/N) | human |
| status: new, sent, replied, address_received, shipped, posted, declined, no_reply | human |
| sent_date, reply_date, address, tracking, post_url, notes | human |

Dedupe key is `handle` across all cities' CSVs, so re-runs append only new creators and never overwrite the human columns.

## 5. Tech choices

- Python project managed with uv (`pyproject.toml` and `uv.lock`, run with `uv run`), on a laptop; dependencies `apify-client` and `anthropic`.
- Secrets in a local `.env`, never committed: Apify token, Anthropic API key (provided by him).
- Raw actor output saved as JSON per run, so filters can be re-run without spending Apify credit.
- No scheduler for the trial; run by hand.
- Output is a CSV, imported into the Google Sheet by hand. A service account and `gspread` are not worth setting up for one city and one run.
- Classification and DM drafts (4.5, 4.6) use Claude Haiku through the API: cheapest model, and a few hundred short calls cost very little. The same code then works unchanged for every new city.

## 6. Build steps

| # | Step | Depends on |
|---|---|---|
| 1 | Create Apify account, test one hashtag by hand in the Apify console, confirm output fields and real cost | nothing |
| 2 | Create the Google Sheet with the schema in 4.7; share it with him only | nothing |
| 3 | Script: collect and enrich, raw JSON to disk | 1 |
| 4 | Script: hard filters and CSV writer | 3 |
| 5 | Script: Haiku classification and DM drafts into the CSV; import into the sheet | 2, 4, his offer and tone decisions |
| 6 | Spot-check 20 rows by hand against the real profiles; fix filters and prompt | 5 |
| 7 | Hand over the sheet with a 5-line sending guide | 6, his page clean-up |

Step 1 is the go/no-go: if the free credit or actor output differs from what was reported, switch to option 3 before writing more code.

## 7. Trial metrics

- Yield: qualified creators per 1,000 posts collected.
- Precision: share of sheet rows he approves on the profile glance.
- Reply rate and positive reply rate per DM variant.
- Address-to-post conversion and days to post.
- Any action blocks or warnings on the Midnight page.
- "Where can I buy" or order enquiries after each post (no e-commerce yet, so sales are not measurable).

## 8. Risks

| Risk | Mitigation |
|---|---|
| Free credit smaller or actors pricier than reported | Step 1 check; Instaloader fallback |
| Few creators in the 1K–10K band for a small city | Widen hashtags, add Uttarakhand-level tags, add directory seeds |
| Many hashtag authors are not local | Seed-hit count plus `city_confidence`; send only high and medium |
| DMs ignored in Requests | Page clean-up first; reference a real post; consider following and liking a post before DMing |
| Page gets action-blocked | 10 a day, spaced out, no copy-paste identical text, stop for 48 hours on any warning |
| Addresses sitting in a sheet | Restrict sheet sharing to named people; delete addresses after shipping |
| Reels create interest nobody can act on (no e-commerce yet) | Agree a buy route before the first post (website order form or "DM to order") and put it in the brief |
| Undisclosed barter posts | Disclosure line in the brief; check each post when logging `post_url` |

## 9. After the trial

- Scoring rules from real data: which signals predicted a yes and a good post.
- Reply handling through the official messaging API once creators have messaged first (needs the professional account and a linked Facebook Page).
- Email outreach where a public address exists; this channel can be automated.
- Creator Marketing Hub once the business portfolio is verified.
- Paid tier decision: Apify paid plan or a discovery tool, based on trial yield per rupee.

## 10. Waiting on him

- Trial city (suggest Delhi).
- How a viewer buys after seeing a reel, since there is no e-commerce yet.
- Sample pack contents and sender name (he is sending these).
- Anthropic API key (he is sending this).
- Sample count, deliverable, hard-no list, tone.
- His filter criteria list.
- Professional account switch and page clean-up.
