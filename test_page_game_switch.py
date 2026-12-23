"""The page answers from the game that is open, never from the one before it."""
import unittest
from unittest.mock import patch

import polars as pl

import postmortem_pbn_streamlit as page
import test_page_sql_own_tables as sql_checks


class SessionState(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


def game(boards):
    n = len(boards)
    return pl.DataFrame({'Board': boards, 'Contract': ['3NN'] * n, 'Declarer_Direction': ['N'] * n,
                         **{f'Player_ID_{seat}': ['?'] * n for seat in 'NESW'}})


class GameSwitchTests(unittest.TestCase):
    def setUp(self):
        self.state = SessionState(single_dummy_sample_count=10, show_sql_query=False)
        self.games = {'first.pbn': game([1, 2, 3]), 'second.pbn': game([7, 8])}
        for patcher in (
            patch.object(page.st, 'session_state', self.state),
            patch.object(page, 'sync_url_params_from_state'),
            patch.object(page.streamlitlib, 'render_report_status_caption'),
            patch.object(page.streamlitlib, 'ShowDataFrameTable'),
            patch.object(page.pbn_api, 'generate', lambda url, **settings: {'key': url}),
            patch.object(page.pbn_api, 'postmortem_dataframe', self.games.__getitem__),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def open(self, url):
        self.state.create_sidebar_text_input_url_key = url
        page.change_game_state()

    def boards(self):
        """Read once as a report table and once as the visitor's SQL."""
        app = object.__new__(page.PostmortemPbn)
        answers = [app.ShowDataFrameTable(None, 'report', query='SELECT Board FROM self ORDER BY Board'),
                   page.ShowDataFrameTable(None, 'sql', query='SELECT Board FROM self ORDER BY Board')]
        self.assertEqual(answers[0]['Board'].to_list(), answers[1]['Board'].to_list())
        return answers[0]['Board'].to_list()

    def test_each_game_shows_its_own_boards(self):
        self.open('first.pbn')
        self.assertEqual(self.boards(), [1, 2, 3])
        self.open('second.pbn')
        self.assertEqual(self.boards(), [7, 8])
        self.open('first.pbn')
        self.assertEqual(self.boards(), [1, 2, 3])

    def test_an_address_that_cannot_be_read_closes_the_game_before(self):
        self.open('first.pbn')
        self.assertIsNotNone(self.state.session_id)     # the report is written only while there is one
        with patch.object(page.pbn_api, 'generate', side_effect=page.pbn_api.PbnApiClientError('no such file')):
            self.open('wrong.pbn')
        self.assertIsNone(self.state.session_id)
        self.assertIsNone(self.state.df)
        self.assertNotIn('con', self.state)
        self.assertIn('no such file', self.state.load_error)        # and the reason stays on the page
        self.open('second.pbn')
        self.assertEqual((self.boards(), self.state.load_error), ([7, 8], None))

    def test_a_load_that_is_stopped_shows_no_other_game(self):
        self.open('first.pbn')
        with patch.object(page.pbn_api, 'generate', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.open('second.pbn')
        self.assertEqual((self.state.session_id, self.state.df), (None, None))
        self.assertIn('Click Go', self.state.load_error)

    def test_the_connection_is_locked_after_every_switch(self):
        def locked():
            connection = self.state.con
            sql_checks.PageSqlTests('test_connection_opened_by_the_page_class').check(lambda: connection)

        self.open('first.pbn')
        locked()
        self.open('second.pbn')
        locked()


if __name__ == '__main__':
    unittest.main()
