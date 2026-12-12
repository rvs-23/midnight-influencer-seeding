"""Media evidence, recovery and discovery tests; no network calls."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pipeline as p
import review_creators as m


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "config/cities").mkdir(parents=True)
        shutil.copy2(p.ROOT / "config/config.toml", self.root / "config/config.toml")
        shutil.copy2(
            p.ROOT / "config/cities/delhi.toml", self.root / "config/cities/delhi.toml"
        )
        for name, value in [
            ("ROOT", self.root),
            ("DATA", self.root / "data"),
            ("RESULTS", self.root / "data/results"),
            ("LOGS", self.root / "logs"),
        ]:
            context = patch.object(p, name, value)
            context.start()
            self.addCleanup(context.stop)
        self.cfg = p.load_config(str(self.root / "config/cities/delhi.toml"))
        self.profile = {
            "username": "person",
            "followersCount": 7000,
            "postsCount": 10,
            "private": False,
            "biography": "Delhi creator, open to gifting",
            "latestPosts": [{"timestamp": datetime.now(timezone.utc).isoformat()}],
        }
        p.save_json(p.raw("delhi", "profiles"), [self.profile])
        self.urls = [
            "https://www.instagram.com/reel/one/",
            "https://www.instagram.com/reel/two/",
        ]

    def assessment(self):
        evidence = [
            {
                "criterion": field,
                "reel_url": self.urls[0],
                "timestamp_seconds": 1,
                "observation": "Observed in supplied clip",
            }
            for field in [
                "vocal",
                "language",
                "locality",
                "naturalness",
                "integration",
                "presentation",
                "content_fit",
                "individual_creator",
            ]
        ]
        evidence.append(
            {
                "criterion": "locality",
                "reel_url": self.urls[1],
                "timestamp_seconds": 2,
                "observation": "Another local example",
            }
        )
        return m.MediaAssessment(
            vocal="yes",
            content_fit="yes",
            individual_creator="yes",
            spoken_languages=["Hindi"],
            creator_types=["lifestyle", "travel"],
            locality="yes",
            naturalness="yes",
            integration="yes",
            presentation="yes",
            safety="clear",
            evidence=evidence,
            uncertainties=["Audience demographics not available"],
        )

    def test_unsupported_claims_and_languages_become_unknown(self):
        value = self.assessment()
        value.evidence = []
        grounded = m.ground(value, {self.urls[0]: 10})
        self.assertEqual(grounded.vocal, "unknown")
        self.assertEqual(grounded.spoken_languages, ["unknown"])
        self.assertEqual(grounded.naturalness, "unknown")

    def test_wrong_urls_and_out_of_clip_timestamps_are_discarded(self):
        value = self.assessment()
        value.evidence = [
            m.Evidence(
                criterion="vocal",
                reel_url="https://example.org/fake",
                timestamp_seconds=1,
                observation="fake",
            ),
            m.Evidence(
                criterion="locality",
                reel_url=self.urls[0],
                timestamp_seconds=99,
                observation="outside clip",
            ),
        ]
        grounded = m.ground(value, {self.urls[0]: 10})
        self.assertEqual(grounded.evidence, [])
        self.assertEqual(grounded.locality, "unknown")

    def test_match_requires_multiple_reels_locality_language_and_positive_evidence(
        self,
    ):
        value = self.assessment()
        row = {"bio_locality_signal": "delhi"}
        settings = self.cfg["media_review"]
        self.assertEqual(m.decision(value, row, settings, 2), "media_supported")
        self.assertEqual(m.decision(value, row, settings, 1), "needs_review")
        self.assertEqual(
            m.decision(value, {"bio_locality_signal": ""}, settings, 2), "needs_review"
        )
        value.content_fit = "unknown"
        self.assertEqual(m.decision(value, row, settings, 2), "needs_review")
        value.content_fit = "yes"
        value.individual_creator = "no"
        self.assertEqual(m.decision(value, row, settings, 2), "needs_review")
        value.individual_creator = "yes"
        value.spoken_languages = ["Assamese"]
        self.assertEqual(m.decision(value, row, settings, 2), "needs_review")

    def test_a_safety_rejection_needs_grounded_evidence(self):
        value = self.assessment()
        value.safety = "reject"
        grounded = m.ground(value, {u: 10 for u in self.urls})
        self.assertEqual(grounded.safety, "unknown")
        value.evidence.append(
            m.Evidence(
                criterion="safety",
                reel_url=self.urls[0],
                timestamp_seconds=1,
                observation="Explicit gambling promotion",
            )
        )
        grounded = m.ground(value, {u: 10 for u in self.urls})
        self.assertEqual(
            m.decision(
                grounded, {"bio_locality_signal": "delhi"}, self.cfg["media_review"], 2
            ),
            "rejected_media",
        )

    def test_public_media_url_guard(self):
        self.assertTrue(
            m.allowed_media_url("https://scontent.cdninstagram.com/video.mp4")
        )
        self.assertTrue(m.allowed_media_url("https://video.xx.fbcdn.net/v.mp4"))
        for url in [
            "http://scontent.cdninstagram.com/v",
            "https://cdninstagram.com.evil.example/v",
            "https://127.0.0.1/v",
            "file:///etc/passwd",
            "https://secret@cdninstagram.com/v",
        ]:
            self.assertFalse(m.allowed_media_url(url), url)

    def test_missing_media_never_calls_model_and_remains_review(self):
        row = {"city": "delhi", "handle": "person", "bio_locality_signal": "delhi"}
        with patch.object(m, "gemini") as model:
            result = m.analyze(row, self.cfg, {}, False)
        model.assert_not_called()
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["reviewed_reels"], 0)
        self.assertEqual(result["spoken_languages"], "unknown")

    def test_cache_survives_ranking_weight_changes_without_paid_reanalysis(self):
        path = self.root / "clip.mp4"
        path.write_bytes(b"cached clip")
        index = {
            "person": [
                {
                    "url": url,
                    "videoUrl": "https://scontent.cdninstagram.com/v.mp4",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
                for url in self.urls
            ]
        }
        row = {"city": "delhi", "handle": "person", "bio_locality_signal": "delhi"}
        with (
            patch.object(m, "clip", return_value=(path, 10)),
            patch.object(
                m, "gemini", return_value=(self.assessment(), "tested-model")
            ) as model,
        ):
            first = m.analyze(row, self.cfg, index, False)
            self.cfg["ranking"]["vocal_weight"] += 5
            second = m.analyze(row, self.cfg, index, False)
        model.assert_called_once()
        self.assertEqual(first["status"], "media_supported")
        self.assertEqual(second["ranking_score"], first["ranking_score"] + 5)
        self.assertEqual(second["model"], "tested-model")

    def test_content_and_locality_rejections_can_be_reconsidered_without_promotion(
        self,
    ):
        p.append_row(
            p.city_dir("delhi") / "delhi_rejected.csv",
            p.REJECTED_COLUMNS,
            {"handle": "person", "reason": "content fit: No talking in captions"},
        )
        rows = m.queue("delhi", self.cfg, {})
        self.assertEqual(rows[0]["source_group"], "reconsider_text_rejection")
        self.assertEqual(rows[0]["status"], "needs_review")
        self.assertFalse((p.city_dir("delhi") / "delhi_creators.csv").exists())

    def test_expansion_requires_seed_approval_or_explicit_provisional_flag(self):
        (self.root / "config/seeds").mkdir()
        (self.root / "config/seeds/approved_creators.csv").write_text(
            "city,handle,approved,notes\n"
        )
        p.append_row(
            p.city_dir("delhi") / "delhi_creators.csv",
            p.CREATOR_COLUMNS,
            {"handle": "person"},
        )
        index = {
            "person": [
                {"url": self.urls[0], "coauthorProducers": [{"username": "newcreator"}]}
            ]
        }
        with (
            patch.object(m, "media_index", return_value=index),
            patch("builtins.print"),
        ):
            m.expand_seeds(["delhi"])
            self.assertEqual(
                m.read_csv(m.review_dir("delhi") / "seed_expansion.csv"), []
            )
            m.expand_seeds(["delhi"], True, True)
        rows = m.read_csv(m.review_dir("delhi") / "provisional_seed_expansion.csv")
        self.assertEqual(rows[0]["seed_approval"], "provisional")
        self.assertEqual(
            p.load_json(p.raw("delhi", "discoveries"))[0]["handle"], "newcreator"
        )

    def test_sparse_captions_do_not_prove_content_rejection(self):
        self.assertFalse(p.explicit_text_mismatch(self.profile, self.cfg))
        self.profile["latestPosts"] = [
            {"caption": "#adventure Weekend travel vlog"} for _ in range(4)
        ]
        self.assertFalse(p.explicit_text_mismatch(self.profile, self.cfg))
        self.profile["latestPosts"] = [
            {"caption": "#ad Paid partnership"} for _ in range(4)
        ]
        self.assertTrue(p.explicit_text_mismatch(self.profile, self.cfg))
        self.profile["latestPosts"] = [
            {"caption": "#ad One collaboration"},
            {"caption": "My morning routine"},
            {"caption": "A day with friends"},
        ]
        self.assertFalse(p.explicit_text_mismatch(self.profile, self.cfg))

    def test_separate_query_modes_and_explicit_file_override(self):
        self.cfg["city"]["profile_keywords"] = ["Delhi creator"]
        self.cfg["city"]["reel_keywords"] = ["Delhi what I eat in a day"]
        self.assertEqual(
            p.discovery_queries(self.cfg, "keywords"),
            {"user": ["Delhi creator"], "popular": ["Delhi what I eat in a day"]},
        )
        path = self.root / "keywords.txt"
        path.write_text("custom query\n")
        self.assertEqual(
            p.discovery_queries(self.cfg, "keywords", str(path)),
            {"user": ["custom query"], "popular": ["custom query"]},
        )

    def test_provider_quota_pauses_bulk_instead_of_repeating_requests(self):
        self.cfg["media_review"]["workers"] = 1
        rows = [{"city": "delhi", "handle": "one"}, {"city": "delhi", "handle": "two"}]
        result = {
            **rows[0],
            "status": "needs_review",
            "reviewed_reels": 0,
            "provider_error": True,
            "uncertainties": "HTTP 429 quota exhausted",
            "human_approved": "",
        }
        with (
            patch.object(m, "media_index", return_value={}),
            patch.object(m, "queue", return_value=rows),
            patch.object(p, "load_config", return_value=self.cfg),
            patch.object(m, "analyze", return_value=result) as analyze,
            patch("builtins.print"),
        ):
            m.review(["delhi"], 0, False)
        analyze.assert_called_once()

    def test_report_includes_unreviewed_queue_without_claiming_media_support(self):
        with patch("builtins.print"):
            summary = m.report(["delhi"])
        self.assertEqual(summary["cities"]["delhi"]["with_media_assessment"], 0)
        rows = m.read_csv(m.review_dir("delhi") / "needs_review.csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["vocal"], "unknown")
        self.assertEqual(m.read_csv(m.review_dir("delhi") / "media_supported.csv"), [])
        self.assertEqual(
            m.read_csv(p.RESULTS / "evidence/combined/founder_approved.csv"), []
        )

    def test_calibration_edits_survive_prepare_and_are_used_for_explicit_approval(self):
        path = p.RESULTS / "calibration/founder_review.csv"
        m.write_csv(
            path,
            [
                "city",
                "handle",
                "founder_decision",
                "voice_checked",
                "quality_checked",
                "reason",
            ],
            [
                {
                    "city": "delhi",
                    "handle": "person",
                    "founder_decision": "approved",
                    "voice_checked": "yes",
                    "quality_checked": "yes",
                    "reason": "Founder checked actual videos",
                }
            ],
        )
        with patch("builtins.print"):
            m.prepare(["delhi"])
            m.report(["delhi"])
        self.assertEqual(m.read_csv(path)[0]["reason"], "Founder checked actual videos")
        self.assertEqual(
            m.read_csv(p.RESULTS / "evidence/combined/founder_approved.csv")[0][
                "handle"
            ],
            "person",
        )

    def test_media_sample_requires_recent_dated_unpinned_reels(self):
        from datetime import timedelta

        settings = self.cfg["media_review"]
        base = {
            "url": self.urls[0],
            "videoUrl": "https://scontent.cdninstagram.com/v.mp4",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self.assertEqual(len(m.eligible_reels([base], settings)), 1)
        self.assertEqual(m.eligible_reels([{**base, "isPinned": True}], settings), [])
        self.assertEqual(m.eligible_reels([{**base, "timestamp": None}], settings), [])
        self.assertEqual(
            m.eligible_reels(
                [
                    {
                        **base,
                        "timestamp": (
                            datetime.now(timezone.utc) - timedelta(days=180)
                        ).isoformat(),
                    }
                ],
                settings,
            ),
            [],
        )

    def test_median_reel_views_ignores_pinned_and_missing_values(self):
        profile = {
            **self.profile,
            "latestPosts": [
                {"videoPlayCount": 100},
                {"videoPlayCount": 200},
                {"videoPlayCount": 1000000, "isPinned": True},
                {},
            ],
        }
        self.assertEqual(p.metrics(profile)["median_reel_views"], 150)
        self.assertEqual(p.metrics(self.profile)["median_reel_views"], "")


if __name__ == "__main__":
    unittest.main()
