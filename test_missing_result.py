"""A PBN file that doesn't say how a board ended: no tricks and no score, instead of 0 tricks or a pass-out."""
import contextlib
import io
import pathlib
import unittest

import pbn_postmortem_create as create

NAMES = '[West "W"]\n[North "N"]\n[East "E"]\n[South "S"]\n'


def board(number, tags, names=NAMES):
    return (f'[Event "test"]\n[Date "2026.01.01"]\n[Board "{number}"]\n{names}[Dealer "E"]\n[Vulnerable "None"]\n'
            f'[Deal "N:AJ54.KJ95.A86.53 QT63.Q6.KQT94.J6 82.74.J5.AKT9872 K97.AT832.732.Q4"]\n{tags}\n')


def read(*boards):
    with contextlib.redirect_stdout(io.StringIO()):
        return create.boards_to_mlbridge_df(create._parse_boards('\n'.join(boards), 'pbn', 'test'), pathlib.Path('test.pbn'))


class MissingResultTests(unittest.TestCase):
    def test_what_each_board_says(self):
        cases = {
            '[Declarer "S"]\n[Contract "3NT"]\n[Result "9"]\n': ('3NS', 9, 0, 400),
            '[Declarer "S"]\n[Contract "3NT"]\n[Result "?"]\n': ('3NS', None, None, None),
            '[Declarer "S"]\n[Contract "3NT"]\n[Result ""]\n': ('3NS', None, None, None),
            '[Declarer "S"]\n[Contract "3NT"]\n': ('3NS', None, None, None),
            '[Declarer ""]\n[Contract ""]\n[Result ""]\n': ('PASS', None, None, None),
            '[Declarer "?"]\n[Contract "?"]\n[Result "?"]\n': ('PASS', None, None, None),
            '[Declarer ""]\n[Contract "Pass"]\n[Result ""]\n': ('PASS', None, None, 0),
        }
        df = read(*(board(i, tags) for i, tags in enumerate(cases, 1)))
        self.assertEqual(df.select('Contract', 'Tricks', 'Result', 'Score').rows(), list(cases.values()))
        self.assertEqual(df['Dealer'].to_list(), ['E'] * len(cases))
        for tags, wanted in cases.items():      # and each one as the only board of a file
            self.assertEqual(read(board(1, tags)).select('Contract', 'Tricks', 'Result', 'Score').rows(), [wanted], tags)

    def test_a_file_without_player_names(self):
        df = read(board(1, '[Declarer "S"]\n[Contract "3NT"]\n[Result "9"]\n', names=''))
        self.assertEqual(df.select('Contract', 'Tricks', 'Player_Name_N', 'Player_Name_E').rows(), [('3NS', 9, '', '')])

    def test_the_auction_before_the_result_is_kept(self):
        df = read(board(1, '[Declarer "S"]\n[Auction "E"]\nPass 1C Pass 3NT\nAP\n[Contract "3NT"]\n[Result "10"]\n'))
        self.assertEqual((df['Tricks'][0], df['bid_type'][0].len()), (10, 7))


if __name__ == '__main__':
    unittest.main()
