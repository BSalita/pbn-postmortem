"""A saved game answers for the sample count that it was built with, not for the one that is asked."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

import pbn_postmortem_api_server as api
import pbn_postmortem_create as create
import pbn_postmortem_service as service

URL = "https://example.com/hands/game.pbn"


class SampleCountTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.built = []

        def augment(df, sd_samples=None, **settings):
            self.built.append(sd_samples)
            return pl.DataFrame({"Board": [1], "Contract": ["PASS"], "Declarer_Direction": pl.Series([None], dtype=pl.String)})

        for patcher in (
            patch.object(service, "CACHE_DIR", pathlib.Path(folder.name)),
            patch.object(create, "load_boards_from_source", lambda url: ([None], url, "pbn")),
            patch.object(create, "boards_to_mlbridge_df", lambda boards, url: None),
            patch.object(create, "augment_boards_df", augment),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, count):
        return create.generate_postmortem(URL, sd_samples=count)[1]["sd_samples"]

    def test_another_count_is_built_once(self):
        self.assertEqual([self.ask(2), self.ask(2), self.ask(50), self.ask(50)], [2, 2, 50, 50])
        self.assertEqual(self.built, [2, 50])

    def test_questions_about_the_game_take_what_is_saved(self):
        self.ask(50)
        with patch.object(api.subprocess, "run", side_effect=AssertionError("nothing to build")):
            self.assertEqual(api._frame(url=URL)[1]["sd_samples"], 50)

    def test_a_game_saved_without_its_count_passes_for_the_default_only(self):
        self.ask(create.DEFAULT_SD_SAMPLES)
        for note in service.CACHE_DIR.glob("df-*.json"):
            note.write_text(json.dumps({"url": URL}), encoding="utf-8")
        self.assertIsNone(self.ask(create.DEFAULT_SD_SAMPLES))
        self.assertEqual(self.ask(50), 50)
        self.assertEqual(self.built, [create.DEFAULT_SD_SAMPLES, 50])


if __name__ == "__main__":
    unittest.main()
