"""Offline regression tests: no Apify or Anthropic requests."""

import csv
import copy
from types import SimpleNamespace
import tempfile
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pipeline as p


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        def close_logs():
            for handler in list(p.log.handlers):
                handler.close()
                p.log.removeHandler(handler)

        self.addCleanup(close_logs)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name, value in [
            ("DATA", self.root / "data"),
            ("RESULTS", self.root / "data" / "results"),
            ("LOGS", self.root / "logs"),
        ]:
            ctx = patch.object(p, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.config_text = (p.ROOT / "config" / "config.toml").read_text()
        self.cfg = p.load_config(str(p.ROOT / "config/cities/delhi.toml"))
        self.cfg["discovery"]["source"] = "hashtags"
        self.cfg["filters"]["min_posts"] = 20
        self.cfg["filters"]["min_followers"] = 6000
        self.cfg["filters"]["strict_weekly_activity"] = True
        self.cfg["filters"]["max_followers"] = 10000
        self.cfg["limits"]["results_per_keyword"] = 20
        self.cfg["limits"]["max_run_usd"] = 3.0
        self.cfg["city"].pop("profile_keywords", None)
        self.cfg["city"].pop("reel_keywords", None)
        self.cfg["city"]["keywords"] = ["Delhi vlogger", "Delhi lifestyle"]
        self.cfg["city"]["hashtags"] = []
        self.cfg["city"]["extra_accounts"] = []
        ctx = patch.object(p, "ROOT", self.root)
        ctx.start()
        self.addCleanup(ctx.stop)

    def profile(self, username="person"):
        return dict(
            username=username,
            followersCount=7000,
            postsCount=40,
            latestPosts=[
                {
                    "timestamp": (
                        datetime.now(timezone.utc) - timedelta(days=d)
                    ).isoformat()
                }
                for d in (1, 8, 15, 22)
            ],
        )

    def test_keyword_file_overrides_and_deduplicates(self):
        file = self.root / "keywords.txt"
        file.write_text("# comment\nDelhi vlog\n\nDelhi vlog\nNoida lifestyle\n")
        self.assertEqual(
            p.keyword_list(self.cfg, str(file)), ["Delhi vlog", "Noida lifestyle"]
        )

    def test_dry_run_needs_no_key_or_network(self):
        with patch.object(p, "run_actor") as actor:
            p.collect(self.cfg, True, "keywords")
        actor.assert_not_called()
        self.assertFalse(p.raw("delhi", "discoveries").exists())

    def test_both_modes_keep_query_attribution_and_normalize(self):
        def actor(_, inputs, budget, **kwargs):
            key = "username" if inputs["searchType"] == "user" else "ownerUsername"
            return (
                [{key: "Person"}, {key: "Person"}, {"error": "missing"}],
                0.01,
                "SUCCEEDED",
            )

        with patch.object(p, "run_actor", side_effect=actor) as mock:
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(
            [call.args[1]["searchType"] for call in mock.call_args_list],
            ["user", "popular", "user", "popular"],
        )
        rows = p.load_json(p.raw("delhi", "discoveries"))
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["handle"] for r in rows}, {"person"})
        self.assertEqual(
            p.discovery_sources(self.cfg)["person"], {"keyword_profile", "keyword_reel"}
        )
        with patch.object(p, "run_actor", side_effect=actor):
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(len(p.load_json(p.raw("delhi", "discoveries"))), 4)

    def test_budget_shared_across_searches(self):
        self.cfg["limits"]["max_run_usd"] = 0.10
        with patch.object(
            p, "run_actor", return_value=([{"username": "one"}], 0.08, "SUCCEEDED")
        ) as actor:
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(actor.call_count, 1)
        self.assertEqual(len(p.load_json(p.raw("delhi", "discoveries"))), 1)

    def test_partial_results_saved_and_stop(self):
        with patch.object(
            p, "run_actor", return_value=([{"username": "one"}], 0.02, "TIMED-OUT")
        ) as actor:
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(actor.call_count, 1)
        self.assertEqual(p.load_json(p.raw("delhi", "discoveries"))[0]["handle"], "one")

    def test_keyword_only_enrichment_and_preview(self):
        p.save_json(
            p.raw("delhi", "discoveries"),
            [{"handle": "person", "source": "keyword_profile", "query": "Delhi vlog"}],
        )
        with patch.object(
            p, "run_actor", return_value=([self.profile()], 0.01, "SUCCEEDED")
        ) as actor:
            p.enrich(self.cfg, False)
        self.assertEqual(actor.call_args.args[1], {"usernames": ["person"]})
        p.build(self.cfg, True, None)
        with (p.city_dir("delhi") / "delhi_preview.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["source"], "keyword_profile")
        p.compare(self.cfg)
        with (p.city_dir("delhi") / "delhi_comparison.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["pass_filters"], "1")

    def test_founder_follower_and_weekly_activity_filters(self):
        profile = self.profile()
        self.assertIsNone(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"])
        )
        profile["followersCount"] = 5999
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]),
            "too few followers",
        )
        profile["followersCount"] = 6000
        profile["latestPosts"] = profile["latestPosts"][:2]
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]),
            "inconsistent weekly activity",
        )

    def test_caption_mismatch_rejected_and_unknown_fit_flagged(self):
        rejected_profile = self.profile("rejectme")
        for post in rejected_profile["latestPosts"]:
            post["caption"] = "#ad Paid promotion for a product."
        p.save_json(
            p.raw("delhi", "profiles"), [self.profile("reviewme"), rejected_profile]
        )
        assessment = dict(
            is_creator=True,
            content_fit="review",
            content_fit_reason="Need video review",
            category="lifestyle",
            city_confidence="high",
            city_evidence="Delhi",
            brand_safety="ok",
            brand_safety_reason="none",
            language="English",
            first_name="Test",
            hook="daily vlog",
            dm="Want to try our makhana?",
        )

        def classify(client, cfg, profile, variant):
            values = dict(assessment)
            if profile["username"] == "rejectme":
                values.update(
                    content_fit="reject", content_fit_reason="Primarily advertisements"
                )
            return p.Assessment(**values), 10, 10

        with (
            patch.object(p, "secret", return_value="test"),
            patch.object(p, "classify", side_effect=classify),
        ):
            p.build(self.cfg, False, None)
        with (p.city_dir("delhi") / "delhi_creators.csv").open() as f:
            kept = list(csv.DictReader(f))
        self.assertEqual([r["handle"] for r in kept], ["reviewme"])
        self.assertIn("verify talking/voiceover", kept[0]["notes"])
        with (p.city_dir("delhi") / "delhi_rejected.csv").open() as f:
            self.assertIn("content fit:", list(csv.DictReader(f))[0]["reason"])

    def test_hashtag_and_keyword_collection_share_budget(self):
        self.cfg["city"]["hashtags"] = ["delhivlog"]
        self.cfg["limits"]["max_run_usd"] = 0.10
        with patch.object(
            p, "run_actor", return_value=([], 0.08, "SUCCEEDED")
        ) as actor:
            p.collect(self.cfg, False, "all")
        self.assertEqual(actor.call_count, 1)

    def test_resume_skips_completed_search_and_reaches_next_mode(self):
        self.cfg["limits"]["max_run_usd"] = 0.10
        with patch.object(
            p, "run_actor", return_value=([{"username": "person"}], 0.08, "SUCCEEDED")
        ):
            p.collect(self.cfg, False, "keywords")
        with patch.object(
            p,
            "run_actor",
            return_value=([{"ownerUsername": "person"}], 0.08, "SUCCEEDED"),
        ) as actor:
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(actor.call_count, 1)
        self.assertEqual(actor.call_args.args[1]["searchType"], "popular")

    def test_completed_search_can_be_refreshed_and_new_limit_is_not_skipped(self):
        self.cfg["city"]["keywords"] = ["Delhi vlogger"]
        with patch.object(
            p, "run_actor", return_value=([], 0.01, "SUCCEEDED")
        ) as actor:
            p.collect(self.cfg, False, "profiles")
            p.collect(self.cfg, False, "profiles")
            self.assertEqual(actor.call_count, 1)
            p.collect(self.cfg, False, "profiles", refresh=True)
            self.assertEqual(actor.call_count, 2)
            self.cfg["limits"]["results_per_keyword"] += 1
            p.collect(self.cfg, False, "profiles")
            self.assertEqual(actor.call_count, 3)

    def test_partial_search_remains_retryable(self):
        self.cfg["city"]["keywords"] = ["Delhi vlogger"]
        with patch.object(
            p, "run_actor", return_value=([{"username": "person"}], 0.01, "TIMED-OUT")
        ):
            p.collect(self.cfg, False, "profiles")
        with patch.object(
            p, "run_actor", return_value=([], 0.01, "SUCCEEDED")
        ) as actor:
            p.collect(self.cfg, False, "profiles")
        actor.assert_called_once()

    def test_other_city_locality_rejection_is_reassessed_but_safety_stays_global(self):
        p.append_row(
            p.city_dir("other") / "other_rejected.csv",
            p.REJECTED_COLUMNS,
            {"handle": "person", "reason": "not local"},
        )
        p.append_row(
            p.city_dir("other") / "other_rejected.csv",
            p.REJECTED_COLUMNS,
            {"handle": "unsafe", "reason": "brand safety: gambling"},
        )
        p.save_json(
            p.raw("delhi", "profiles"), [self.profile("person"), self.profile("unsafe")]
        )
        p.build(self.cfg, True, None)
        with (p.city_dir("delhi") / "delhi_preview.csv").open() as f:
            self.assertEqual([r["handle"] for r in csv.DictReader(f)], ["person"])
        p.append_row(
            p.city_dir("delhi") / "delhi_rejected.csv",
            p.REJECTED_COLUMNS,
            {"handle": "person", "reason": "not local"},
        )
        self.assertIn("person", p.rejected_handles(self.cfg))

    def test_config_controls_actor_caption_limits_prompt_and_dm_phrases(self):
        self.cfg["apify"]["search_actor"] = "custom/search"
        self.cfg["llm"]["caption_chars"] = 3
        self.cfg["llm"]["captions_per_profile"] = 1
        self.cfg["dm"]["body_max_chars"] = 123
        self.cfg["dm"]["stock_phrases"] = ["custom phrase"]
        with patch.object(
            p, "run_actor", return_value=([], 0.01, "SUCCEEDED")
        ) as actor:
            p.collect(self.cfg, False, "profiles")
        self.assertEqual(actor.call_args.args[0], "custom/search")
        self.assertIn("123 characters", p.system_prompt(self.cfg, "A"))
        self.assertIn("custom phrase", p.stock_note("Custom phrase!", self.cfg))
        import json

        self.assertEqual(
            json.loads(
                p.profile_text(
                    {"latestPosts": [{"caption": "abcdef"}, {"caption": "second"}]},
                    self.cfg,
                )
            )["recent_captions"],
            ["abc"],
        )

    def test_nested_overrides_and_invalid_config(self):
        self.assertEqual(
            p.merge_settings(
                {"variants": {"A": "one", "B": "two"}}, {"variants": {"A": "changed"}}
            ),
            {"variants": {"A": "changed", "B": "two"}},
        )
        with self.assertRaisesRegex(ValueError, "Unknown configuration key"):
            p.merge_settings({"workers": 8}, {"workerz": 2})
        self.cfg["apify"]["enrich_batch_size"] = 0
        with self.assertRaisesRegex(ValueError, "enrich_batch_size"):
            p.validate_config(self.cfg)

    def test_uncapped_collection_passes_no_actor_charge_limit(self):
        self.cfg["limits"]["max_run_usd"] = 0
        with patch.object(p, "run_actor", return_value=([], 0.5, "SUCCEEDED")) as actor:
            p.collect(self.cfg, False, "keywords")
        self.assertEqual(actor.call_count, 4)
        self.assertTrue(all(call.args[2] is None for call in actor.call_args_list))

    def test_run_actor_omits_cap_for_unlimited_setting(self):
        with (
            patch.object(p, "ApifyClient") as client,
            patch.object(p, "secret", return_value="test"),
        ):
            client.return_value.actor.return_value.call.return_value = SimpleNamespace(
                status="SUCCEEDED",
                usage_total_usd=0.5,
                id="run",
                default_dataset_id="dataset",
            )
            client.return_value.run.return_value.get.return_value = (
                client.return_value.actor.return_value.call.return_value
            )
            client.return_value.dataset.return_value.iterate_items.return_value = iter(
                []
            )
            p.run_actor("test/actor", {"search": "test"}, None, run_timeout_seconds=180)
            self.assertEqual(
                client.return_value.actor.return_value.call.call_args.kwargs[
                    "run_timeout"
                ],
                timedelta(seconds=180),
            )
            self.assertNotIn(
                "max_total_charge_usd",
                client.return_value.actor.return_value.call.call_args.kwargs,
            )

    def test_unlimited_enrichment_processes_all_handles_in_batches(self):
        self.cfg["limits"]["max_run_usd"] = 0
        self.cfg["limits"]["max_profiles"] = 0
        self.cfg["apify"]["enrich_batch_size"] = 2
        p.save_json(
            p.raw("delhi", "discoveries"),
            [
                {"handle": h, "source": "keyword_profile", "query": "Delhi vlog"}
                for h in ["one", "two", "three"]
            ],
        )

        def actor(_, inputs, cap, **kwargs):
            self.assertIsNone(cap)
            return [self.profile(h) for h in inputs["usernames"]], 0.01, "SUCCEEDED"

        with patch.object(p, "run_actor", side_effect=actor) as mock:
            p.enrich(self.cfg, False)
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(len(p.load_json(p.raw("delhi", "profiles"))), 3)

    def test_all_city_runner_builds_every_city_without_candidate_limit(self):
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "config/config.toml").write_text(self.config_text)

        def config(path):
            cfg = copy.deepcopy(self.cfg)
            cfg["slug"] = Path(path).stem
            return cfg

        with (
            patch.object(p, "load_config", side_effect=config),
            patch.object(p, "collect") as collect,
            patch.object(
                p, "discovery_sources", return_value={"person": {"keyword_profile"}}
            ),
            patch.object(p, "enrich") as enrich,
            patch.object(p, "load_json", return_value=[self.profile()]),
            patch.object(p, "build") as build,
            patch.object(p, "compare"),
        ):
            p.run_all(False, False)
        self.assertEqual(
            [call.args[0]["slug"] for call in collect.call_args_list],
            ["delhi", "dehradun", "guwahati", "shillong"],
        )
        self.assertTrue(all(call.args[2] == "all" for call in collect.call_args_list))
        self.assertEqual(enrich.call_count, 4)
        self.assertEqual(build.call_count, 4)
        self.assertTrue(
            all(call.args[1:] == (False, None) for call in build.call_args_list)
        )

    def test_full_search_profiles_are_cached_for_free_enrichment(self):
        profile = self.profile()
        profile["private"] = False
        self.assertEqual(
            p.cache_search_profiles(self.cfg, [profile, {"username": "incomplete"}]), 1
        )
        self.assertEqual(
            p.load_json(p.raw("delhi", "profiles"))[0]["username"], "person"
        )
        p.save_json(
            p.raw("delhi", "discoveries"),
            [{"handle": "person", "source": "keyword_profile", "query": "Delhi vlog"}],
        )
        with patch.object(p, "run_actor") as actor:
            p.enrich(self.cfg, False)
        actor.assert_not_called()

    def test_zero_follower_ceiling_allows_larger_founder_fit_creators(self):
        profile = self.profile()
        profile["followersCount"] = 50000
        self.cfg["filters"]["max_followers"] = 0
        self.assertIsNone(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"])
        )
        self.cfg["filters"]["max_followers"] = 10000
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]),
            "too many followers",
        )

    def test_explicit_empty_actor_search_is_checkpointed(self):
        self.cfg["city"]["keywords"] = ["Delhi vlog"]
        with patch.object(
            p,
            "run_actor",
            return_value=(
                [{"error": "no_items", "inputUrl": "search"}],
                0,
                "SUCCEEDED",
            ),
        ) as actor:
            p.collect(self.cfg, False, "profiles")
            p.collect(self.cfg, False, "profiles")
        actor.assert_called_once()

    def test_existing_other_city_profile_is_reused_without_api_call(self):
        profile = self.profile()
        p.save_json(p.raw("other", "profiles"), [profile])
        p.save_json(
            p.raw("delhi", "discoveries"),
            [{"handle": "person", "source": "keyword_reel", "query": "Delhi"}],
        )
        with patch.object(p, "run_actor") as actor:
            p.enrich(self.cfg, True)
            self.assertFalse(p.raw("delhi", "profiles").exists())
            p.enrich(self.cfg, False)
        actor.assert_not_called()
        self.assertEqual(
            p.load_json(p.raw("delhi", "profiles"))[0]["username"], "person"
        )

    def test_limited_activity_history_can_be_reviewed_without_rejecting(self):
        profile = self.profile()
        profile["latestPosts"] = profile["latestPosts"][:1]
        self.cfg["filters"]["strict_weekly_activity"] = False
        self.assertIsNone(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"])
        )
        self.assertIn(
            "weekly activity unverified",
            p.activity_review_note(profile, self.cfg["filters"]),
        )
        profile["latestPosts"] = [
            {"timestamp": (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()}
        ]
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]), "inactive"
        )

    def test_missing_dm_is_flagged_for_profile_review(self):
        p.save_json(p.raw("delhi", "profiles"), [self.profile()])
        assessment = p.Assessment(
            is_creator=True,
            content_fit="review",
            content_fit_reason="Insufficient captions",
            category="lifestyle",
            city_confidence="high",
            city_evidence="Delhi",
            brand_safety="ok",
            brand_safety_reason="none",
            language="English",
            first_name="",
            hook="",
            dm="",
        )
        with (
            patch.object(p, "secret", return_value="test"),
            patch.object(p, "classify", return_value=(assessment, 10, 10)),
        ):
            p.build(self.cfg, False, None)
        with (p.city_dir("delhi") / "delhi_creators.csv").open() as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row["status"], "needs_profile_review")
        self.assertIn("DM missing:", row["notes"])

    def test_thirty_day_activity_window_accepts_recent_month_and_rejects_older(self):
        self.cfg["filters"]["max_days_since_post"] = 30
        self.cfg["filters"]["strict_weekly_activity"] = False
        profile = self.profile()
        profile["latestPosts"] = [
            {"timestamp": (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()}
        ]
        self.assertIsNone(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"])
        )
        profile["latestPosts"] = [
            {"timestamp": (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()}
        ]
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]), "inactive"
        )

    def test_five_thousand_follower_minimum_boundary(self):
        self.cfg["filters"]["min_followers"] = 5000
        profile = self.profile()
        profile["followersCount"] = 5000
        self.assertIsNone(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"])
        )
        profile["followersCount"] = 4999
        self.assertEqual(
            p.hard_filter(profile, p.metrics(profile), self.cfg["filters"]),
            "too few followers",
        )

    def test_dedup_uses_city_results_not_combined_exports_or_legacy_data(self):
        p.append_row(
            p.city_dir("delhi") / "delhi_creators.csv",
            p.CREATOR_COLUMNS,
            {"handle": "canonical"},
        )
        p.append_row(
            p.RESULTS / "combined" / "all_cities_creators.csv",
            p.CREATOR_COLUMNS,
            {"handle": "stale_export"},
        )
        p.append_row(
            p.DATA / "old" / "old_creators.csv", p.CREATOR_COLUMNS, {"handle": "legacy"}
        )
        self.assertEqual(p.read_handles("*/*_creators.csv"), {"canonical"})

    def test_export_reads_relocated_sources_and_writes_separate_results(self):
        import export_results

        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "config/config.toml").write_text(self.config_text)
        p.save_json(p.raw("delhi", "profiles"), [self.profile()])
        p.append_row(
            p.city_dir("delhi") / "delhi_creators.csv",
            p.CREATOR_COLUMNS,
            {
                "handle": "person",
                "profile_url": "https://www.instagram.com/person/",
                "followers": 7000,
                "dm_draft": "Hello",
            },
        )

        def config(path):
            cfg = copy.deepcopy(self.cfg)
            cfg["slug"] = Path(path).stem
            cfg["city"]["city"] = cfg["slug"].title()
            return cfg

        with (
            patch.object(p, "load_config", side_effect=config),
            patch("builtins.print"),
        ):
            summary = export_results.export()
        self.assertEqual(summary["shortlisted"], 1)
        self.assertTrue((p.RESULTS / "combined/all_cities_creators.csv").exists())
        self.assertTrue(
            (p.RESULTS / "combined/all_cities_discovery_audit.csv").exists()
        )
        self.assertTrue((p.DATA / "runs/latest.json").exists())
        self.assertFalse((p.DATA / "all_cities_creators.csv").exists())

    def test_legacy_hashtag_default(self):
        self.cfg["city"]["hashtags"] = ["delhivlog"]
        with patch.object(
            p,
            "run_actor",
            return_value=(
                [{"url": "post", "ownerUsername": "Person"}],
                0.01,
                "SUCCEEDED",
            ),
        ) as actor:
            p.collect(self.cfg, False)
        self.assertEqual(actor.call_args.args[0], self.cfg["apify"]["hashtag_actor"])
        self.assertEqual(p.discovery_sources(self.cfg)["person"], {"hashtag"})


if __name__ == "__main__":
    unittest.main()
