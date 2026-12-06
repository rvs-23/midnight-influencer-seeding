# Growing Midnight's creator list with stronger targeting

**Two-page working brief · 2 December 2026**  
**Objective:** increase the number of suitable creators we can confidently approach, while making every qualification decision inspectable.

## Page 1 — Improve discovery and qualification

### What the first run taught us

The current Delhi/Dehradun outreach files contain **39 provisional candidates and 36 DM drafts**. These are a useful starting point, not a media-verified final list. The original screening used profile metadata and truncated captions; it could not establish talking content, spoken language or natural presentation. Recorded rejections included many businesses, non-local accounts and some unsupported conclusions about silent or non-narrative content.

The active must-haves are a public individual creator, **at least 5,000 followers**, a dated post within **30 days**, relevant geography and acceptable brand safety. There is no follower ceiling. Twenty lifetime posts is now a preference, not a founder requirement. Insufficient posting history, absent collaboration disclosures or sparse captions should trigger review rather than automatic exclusion.

### 1. Discover through local creators and several independent routes

Use short city/creator terms for profile search and content themes for reel discovery. Keep neighbourhood and nearby-town lifestyle hashtags: Delhi NCR, Rohini, Noida and Gurgaon; Dehradun, Mussoorie and Rishikesh. Record the actual query and route for every discovered handle. A hashtag or one holiday reel alone does not establish residence.

Have the founder identify a small set of genuinely suitable creators. Expand through their public co-authors and tagged creators, then apply the same locality and creator checks to every lead. Until founder approval exists, connections from the current shortlist are explicitly **provisional seed leads**. They are not approved matches. Avoid indiscriminate follower scraping and generic food keywords that mostly return outlets or aggregators.

### 2. Check actual media for the difficult criteria

Review up to three recent, unpinned reels per promising creator, including ordinary personal content where available. Store the reel URL, capture date, reviewed clip duration, model version and timestamped observations. The current implementation analyzes the first configured 60 seconds; it must not claim to have watched the remainder.

| Criterion | Required evidence |
|---|---|
| Vocal content | Audible narration or conversation; distinguish it from music, lip-sync and background speech. |
| Spoken language | Actual audio, allowing multiple languages, other and unknown. Caption language is separate. |
| Lifestyle/travel/WIEAD fit | Multiple content labels and concrete observed examples; travel does not prove residence. |
| Naturalness and quality | Specific audiovisual observations, with founder confirmation of these subjective judgments. |
| Product integration | A plausible place for snacks in the creator's own routines or stories. |
| Local relevance | Profile evidence plus recurring local relevance in more than one reviewed reel. |

Public reels can provide media and optional transcripts through [Apify](https://apify.com/apify/instagram-reel-scraper/input-schema); native [video analysis](https://aistudio.google.com/docs/video-understanding) can assess audio and images together. Missing media, failed downloads or provider errors must remain unknown. Audience age, verified audience geography and willingness to accept barter usually still need direct confirmation.

---

## Page 2 — Turn evidence into an expandable operating process

### 3. Maintain distinct decision lists

**Media-supported:** sampled evidence supports voice, target language, locality, natural integration and presentation, with no observed safety problem. This is machine-supported evidence, not founder approval or proof about the entire account.

**Needs review:** a plausible creator with missing or conflicting evidence. Previous caption-only content rejections return here for reconsideration; they are never silently promoted into the outreach list. Short samples and tourist-only locality signals stay here.

**Rejected with evidence:** clear disqualifiers or an explicit safety concern, with the relevant source and reason. Keep the original decision history. A single sponsored post is not evidence that an entire account is predominantly advertising.

Rank work using configurable locality, vocal-content, integration, naturalness and barter-openness components. Show the components rather than an unexplained score. A ranking score is a prioritization aid, not a predicted reply rate. Track follower bands separately and use median views from the available unpinned sample, with the sample size visible.

### 4. Calibrate with the founder, then expand in batches

Prepare a balanced review sheet containing current picks and previously rejected candidates. The founder marks approve/reject, why, and whether voice and quality were actually checked. Approved creator seeds are entered explicitly; automated guesses must not populate the approval column.

First review the current 39 candidates and recover promising content-fit rejections. Then broaden discovery using the confirmed examples and their creator connections. Process comparable batches per city, preserving credit for enrichment and media review. Expand routes that produce suitable people rather than spending on large volumes of cheap but irrelevant records. Cache profiles, media metadata, downloaded clips and assessments to avoid repeated charges; refresh deliberately when the content becomes stale.

### 5. Measure qualification and campaign outcomes

Track **unique verified/approved matches per 100 discovered handles**, founder approval rate, false rejection rate in a rejected sample, media coverage and cost per approved match. Keep unknowns separate from failures. After outreach, track delivery, replies, positive replies, samples shipped, posts delivered and time to post by creator type and message variant. Use actual responses to improve the next batch.

### Delivery and next decisions

The repository now provides `prepare`, `fetch`, `review`, `report` and `expand-seeds` commands, separate evidence CSVs, timestamped media evidence, a founder calibration sheet and an explicit approved-seed file. Existing outreach CSVs and tracking edits remain the source of truth until reviewed decisions are deliberately promoted. The live pilot completed one creator assessment; further analysis encountered model overload and quota errors. Provider access, credit and media availability determine live coverage; the run report must show which samples were actually assessed.

**Founder input needed next:** review the calibration sheet, approve initial seed creators, and confirm what “natural/presentable” and acceptable travel content look like using concrete examples. This feedback is the quickest way to grow a final list that the brand team will actually use.
