"""A saved game is answered from its file; the separate program with the solver starts only for a new game."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

import pbn_postmortem_api_server as api
import pbn_postmortem_create as create
import pbn_postmortem_service as service

URL = "https://example.com/hands/saved.pbn"


class SavedGameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.started = []

        def program(command, **settings):
            self.started.append(command)
            pathlib.Path(command[command.index("--meta-out") + 1]).write_text(json.dumps({"key": "built"}), encoding="utf-8")
            return type("Done", (), {"returncode": 0, "stderr": "", "stdout": ""})()

        for patcher in (
            patch.object(service, "CACHE_DIR", pathlib.Path(folder.name)),
            patch.object(api.subprocess, "run", program),
            patch.object(create, "augment_boards_df", side_effect=AssertionError("the solver must not run in the service")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        service.save_augmented_df_to_cache(pl.DataFrame({"Board": [1, 2], "Contract": ["3NN", "PASS"]}), URL)

    def test_a_saved_game_starts_no_program(self):
        answer = api.generate(api.GenerateRequest(url=f"  {URL} "))
        self.assertEqual((answer["key"], answer["cached"], answer["board_count"]), (service.url_to_cache_key(URL), True, 2))
        self.assertEqual(answer, create.generate_postmortem(URL)[1])        # what the program itself would say
        rows = api.boards_post(api.BoardsRequest(url=URL, columns="Board"))["rows"]
        self.assertEqual(rows, [{"Board": 1}, {"Board": 2}])
        self.assertEqual(self.started, [])

    def test_a_new_game_and_a_forced_one_start_it(self):
        self.assertEqual(api.generate(api.GenerateRequest(url="https://example.com/hands/new.pbn")), {"key": "built"})
        api.generate(api.GenerateRequest(url=URL, force=True))
        self.assertEqual([command[2] for command in self.started], ["https://example.com/hands/new.pbn", URL])

    def test_a_file_that_is_gone_starts_the_program_and_not_the_solver_here(self):
        for file in service.CACHE_DIR.glob("df-*"):
            file.unlink()
        self.assertEqual(api.generate(api.GenerateRequest(url=URL)), {"key": "built"})
        self.assertEqual(len(self.started), 1)


if __name__ == "__main__":
    unittest.main()
