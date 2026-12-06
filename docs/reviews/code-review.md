# Repository review — 2026-11-30

Reviewed the pipeline's collection, enrichment, filtering, assessment, CSV persistence, restart and cross-city behavior, plus configuration, dependency declarations and documentation. Fixed these two priority correctness issues:

## 1. Locality rejection incorrectly became a global exclusion

**Before:** build read every city's rejected CSV into one global set. Someone rejected as `not local` in Delhi could never be assessed for Dehradun, even if they lived there.

**After:** kept creators and safety/content-fit rejections remain globally deduplicated. Reasons listed in `[screening].city_specific_rejection_reasons` (default `not local`) block only the city that made the decision. Comparison counts use the same scope. Existing rejection CSVs remain compatible and unchanged.

**Verification:** regression test creates an outside-city locality rejection and safety rejection, then verifies only the locality-rejected creator reaches the new city's preview. A same-city locality rejection still blocks reassessment.

## 2. Restarted keyword runs repeatedly charged for the first queries

**Before:** every restart began at the first keyword. A list longer than the run budget could repeatedly spend on the same queries and never reach the rest.

**After:** successful, well-formed search results checkpoint actor, search mode, query and result limit after saving discovery. Restarts skip completed searches. Partial/malformed results remain retryable; successful empty results are completed. `--refresh` explicitly clears selected checkpoints to obtain fresh results. Hashtag refresh behavior is unchanged.

**Verification:** regression tests exhaust a budget after profile search, restart, and verify the next paid call is reel search. Additional checks cover explicit refresh, changed limits, partial-run retries and attribution deduplication.

## Related configuration and documentation work

Moved operational settings, rule lists, message variants and the full editable system prompt into `config/config.toml`. City TOMLs contain discovery seeds and recursive overrides. Added `show-config` and preflight configuration checks. Moved the original founder PDF into `docs/`, and rewrote README around current behavior.

Tests are offline and do not verify current vendor pricing, actor availability or live actor output. Collection/enrichment should run serially within a city; only builds currently use a project-wide lock.
