# Founder creator parameters

Source: [Creator Data 1 - Creator Parameters.pdf](Creator%20Data%201%20-%20Creator%20Parameters.pdf), supplied by the founder via the user on 2026-11-30. These requirements supersede the original food-first, 1K-minimum trial brief.

| Requirement | Implementation |
|---|---|
| Original minimum 6K; current user override 5K | `min_followers = 5000`, updated by the user on 2026-12-01. The former 10K trial maximum was removed for the coverage-focused live run. `max_followers = 0` means no upper ceiling. |
| Lifestyle, vlogging, travel, everyday life, humour, outings, routines, WIEAD | Profile/reel keyword seeds and caption-based `content_fit` assessment. Primarily direct reviews, ads and promotional accounts are rejected when evident. |
| Vocal content mandatory: talking, voiceovers, narration, storytelling | Mandatory manual review; the pipeline has no video/audio analysis. It cannot verify this from captions. |
| Natural but well-made, visually appealing, presentable, aspirational | Manual review, along with expressive/relatable personality and crass/forced content. Caption evidence can flag obvious mismatches. |
| Relevant consumers ideally aged 18–35 | Manual review; follower demographics are unavailable. This is a preference, not an automated age filter. |
| Delhi NCR, North Delhi, Dehradun, Mussoorie, Rishikesh and nearby North India | Updated Delhi/Dehradun discovery seeds and existing city-confidence assessment. Guwahati/Shillong are outside the original founder geography but were explicitly included by the user in the 2026-12-01 all-city trial; they now have city-prefixed founder-theme keywords. |
| Hindi, Hinglish, English | Caption-language labels allow Other/Unknown. V2 media review records actual spoken languages from sampled audio; missing evidence remains unknown. |
| Open to barter/gifting/PR/small brands | Prefer evidence of openness and past gifted collaborations. Explicit paid-only statements are filtered; a rate-card mention alone is no longer enough. Absence of a statement requires review. |
| Consistent weekly posting | At least one post in each of four trailing seven-day windows (`min_active_weeks = 4`), plus a post within the last 30 days (user correction on 2026-12-01). Only returned posts can be checked. Incomplete history is flagged for human review by default; set `strict_weekly_activity = true` to require all four windows in the returned sample. Actual inactivity still fails the recent-post filter. |
| Doubtful locality or audience relevance | Low city confidence rejected; unclear content fit and demographic evidence reviewed by a human. |

The PDF supplies locality, lifestyle/vlog, cravings/snacking, WIEAD and talking/storytelling hashtag families. Delhi/Dehradun configs use a practical subset of locality and content seeds. Broad India-wide snack hashtags are not enabled by default because this trial needs local creators. Keyword phrases are derived from the same themes, not literal hashtags.

The founder's suggested sheet also includes average views and previous brand collaborations. The pipeline currently reports average likes, engagement and caption-based assessment; average views and verified collaboration history still need manual research. Do not treat these as verified by this version.

All kept rows carry a manual review reminder. A kept row is a discovery candidate, not an approval to contact or ship.

Existing creator CSVs and safety/fit rejections remain protected by cross-city deduplication. A locality rejection applies only to the city that made it. Changing criteria does not reassess previously processed handles. Use a fresh test data folder/checkout for a clean experiment; archive prior outputs before deliberately reassessing them.

## Evidence-review update (2026-12-02)

The 20-post threshold is a preference (`filters.min_posts = 0`), not a hard founder rule. V2 analyzes actual video/audio samples, records timestamped source evidence, and outputs separate media-supported and needs-review lists. Sparse captions cannot prove silence, lip-sync or poor quality. Past text-only content/locality rejections are reconsidered without silently changing the outreach CSVs. Founder feedback is authoritative in `data/results/calibration/founder_review.csv`; positive voice/quality checks plus an explicit approval feed the separate founder-approved export.
