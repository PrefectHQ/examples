"""No API calls or model downloads. Test Dagster with a tiny stand-in for search."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from trial_policy.components.policy_index_component import make_definitions
from trial_policy.experiment import change_policy, refresh, verify
from trial_policy.policy import HANDOFF, TRIAL, extract, snapshot, support, valid
from trial_policy.replay import render

import dagster as dg

RESULTS = Path(__file__).resolve().parents[1] / "results"


def vectors(texts):
    return [[1, 0] if "trial" in text else [0, 1] for text in texts]


class PipelineTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.defs = make_definitions(self.root, vectors)
        self.index = self.root / "index.json"
        change_policy(self.root, "original", 21)

    def test_binding_to_source_and_unrelated_pages(self):
        source = snapshot(self.root)
        docs = extract(source, False)
        self.assertTrue(valid(source, docs))
        self.assertFalse(valid(source, extract(source, True)))
        self.assertFalse(
            valid(source, {**docs, TRIAL: docs[TRIAL].replace("21", "14")})
        )
        self.assertFalse(valid(source, {**docs, TRIAL: docs[TRIAL] + " Or 12 days."}))
        del docs["invitations.md"]
        self.assertFalse(valid(source, docs))

    def test_publication_stops_and_old_copy_survives(self):
        refresh(self.defs)
        old = self.index.read_bytes()
        change_policy(self.root, "new", 9)
        fault = self.root / "first_paragraph_only"
        fault.touch()
        result = refresh(self.defs)
        self.assertFalse(result["run_success"])
        self.assertEqual(result["check"], "Failed")
        self.assertEqual(result["check_metadata"]["source_days"], 9)
        self.assertIsNone(result["check_metadata"]["candidate_days"])
        self.assertNotIn("search_index", result["materialized"])
        self.assertEqual(self.index.read_bytes(), old)
        fault.unlink()
        self.assertTrue(refresh(self.defs)["run_success"])
        self.assertNotEqual(self.index.read_bytes(), old)
        chat = Mock(return_value=("example response", {}))
        answer = support(self.root, True, vectors, chat)
        self.assertIn("9 days", answer["passage"])
        self.assertEqual(answer["citation"], "trial.md@new")
        chat.assert_called_once()

    def test_changed_content_with_same_version_label_skips_both_models(self):
        refresh(self.defs)
        change_policy(self.root, "original", 9)
        embed, chat = Mock(), Mock()
        answer = support(self.root, True, embed, chat)
        self.assertEqual(answer["answer"], HANDOFF)
        self.assertIsNone(answer["passage"])
        self.assertFalse(answer["model_called"])
        embed.assert_not_called()
        chat.assert_not_called()

    def test_sensor_skips_unchanged_copy(self):
        refresh(self.defs)
        with dg.build_sensor_context() as context:
            tick = self.defs.resolve_sensor_def("policy_changed").evaluate_tick(context)
        self.assertFalse(tick.run_requests)


class RecordingTest(unittest.TestCase):
    def setUp(self):
        self.trace = json.loads((RESULTS / "trace.json").read_text(encoding="utf-8"))

    def test_saved_evidence(self):
        self.assertEqual(verify(self.trace), [])
        for row in self.trace["records"]:
            if row["model_called"]:
                self.assertEqual(max(row["scores"], key=row["scores"].get), TRIAL)
                self.assertIn(row["passage"], row["messages"][1]["content"])
                self.assertEqual(row["completion"]["model"], "claude-opus-5-5")
        self.trace["records"][2]["answer"] = "14 days [trial.md@v2]"
        self.assertIn("blocked answer duration", verify(self.trace))

    def test_offline_html_matches_record_and_escapes_text(self):
        html = render(self.trace)
        self.assertEqual(html, (RESULTS / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(html.count("<article "), 5)
        self.assertNotIn("<script src=", html)
        self.trace["records"][0]["answer"] = "<script>example</script>"
        self.assertIn("&lt;script&gt;example&lt;/script&gt;", render(self.trace))
