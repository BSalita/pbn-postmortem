"""Without a player "we" are North-South; a board that East-West declared is not one of ours."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

import pbn_postmortem_service as service
import postmortem_pbn_streamlit as page

FLAGS = ['Boards_I_Played', 'Boards_We_Played', 'Our_Boards', 'Boards_I_Declared', 'Boards_Partner_Declared', 'Boards_We_Declared', 'Boards_Opponent_Declared']
WANTED = {'N': (True, True, True, True, False, True, False), 'S': (True, True, True, False, True, True, False),
          'E': (True, True, True, False, False, False, True), 'W': (True, True, True, False, False, False, True),
          None: (True, True, True, False, False, False, False)}


def game():
    """Four contracts that made what they were expected to make, one by each player, and a passed-out board."""
    return pl.DataFrame({'Board': [1, 2, 3, 4, 5], 'Contract': ['3NN', '3NE', '3NS', '3NW', 'PASS'], 'Declarer_Direction': ['N', 'E', 'S', 'W', None],
                         'Score_NS': [400, -400, 400, -400, 0], 'EV_Score_Declarer': [400.0, 400.0, 400.0, 400.0, None],
                         'EV_Max_Declarer': [400.0, 400.0, 400.0, 400.0, None], **{f'Player_ID_{seat}': [f'0_{seat}'] * 5 for seat in 'NESW'}})


class WhoDeclaredTests(unittest.TestCase):
    def check(self, df):
        self.assertEqual({row[0]: row[1:] for row in df.select('Declarer_Direction', *FLAGS).iter_rows()}, WANTED)

    def test_the_page(self):
        self.check(page.filter_dataframe(game(), None, None, 'unknown player', 'unknown partner'))

    def test_the_service_also_for_a_game_saved_with_every_flag_set(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(service, 'CACHE_DIR', pathlib.Path(folder.name)):
            service.save_augmented_df_to_cache(game().with_columns(pl.lit(True).alias(flag) for flag in FLAGS), 'https://example.com/old.pbn')
            self.check(service.load_postmortem('https://example.com/old.pbn')[0])

    def test_their_good_result_is_not_our_bad_one(self):
        favorites = json.loads((pathlib.Path(page.__file__).parent / 'default.favorites.json').read_text(encoding='utf-8'))
        sql = favorites['SelectBoxes']['Vetted_Prompts']['Boards_We_Underperformed_EV']['prompts'][0]['sql'].replace('{Pair_Direction}', 'NS')
        df = page.filter_dataframe(game(), None, None, 'unknown player', 'unknown partner')
        where = sql[sql.index('WHERE'):]
        self.assertEqual(service.run_sql(df, f'SELECT Board FROM self {where}')['rows'], [])


if __name__ == '__main__':
    unittest.main()
