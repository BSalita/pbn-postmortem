import unittest
from unittest.mock import patch

import pbn_postmortem_api_server as api


class FrameResolutionTests(unittest.TestCase):
    def test_bbo_url_generates_then_returns_frame(self):
        url = "https://www.bridgebase.com/tools/handviewer.html?lin=pn|A,B,C,D|md|3S|"
        meta = {"key": "handviewer-abc", "url": url}
        frame = object()
        with patch.object(api, "_generate_isolated", return_value=meta) as gen:
            with patch.object(api.service, "load_postmortem", return_value=(frame, meta)) as load:
                loaded, loaded_meta = api._frame(url=url)
                self.assertIs(loaded, frame)
                self.assertEqual(loaded_meta["key"], "handviewer-abc")
                gen.assert_called_once_with(url)
                load.assert_called_once_with("handviewer-abc")

    def test_cache_key_loads_without_generate(self):
        sentinel = (object(), {"key": "handviewer-deadbeef"})
        with patch.object(api, "_generate_isolated") as gen:
            with patch.object(api.service, "load_postmortem", return_value=sentinel) as load:
                self.assertIs(api._frame(key="handviewer-deadbeef"), sentinel)
                load.assert_called_once_with("handviewer-deadbeef")
                gen.assert_not_called()

    def test_generate_isolated_raises_on_nonzero_exit(self):
        completed = type("P", (), {"returncode": 1, "stderr": "boom", "stdout": ""})()
        with patch.object(api.subprocess, "run", return_value=completed):
            with self.assertRaises(RuntimeError) as ctx:
                api._generate_isolated("https://example.com/game.pbn")
            self.assertIn("boom", str(ctx.exception))


class FakeClaimChecker:
    def __init__(self, supported=True, error=None):
        self.supported = supported
        self.error = error
        self.calls = []

    def claim_supported(self):
        return self.supported

    def check_claim(self, deal, strain, declarer, plays, **kwargs):
        self.calls.append((deal, strain, declarer, plays, kwargs))
        if self.error:
            raise ValueError(self.error)
        return {"verdict": "valid", "tricks_won": 5, "tricks_left": 5, "nodes": 705}


class ClaimTests(unittest.TestCase):
    DEAL = "N:AQ... ..32. 32... K4..."

    def _post(self, checker, **fields):
        body = {"deal": self.DEAL, "strain": "NT", "declarer": "s", **fields}
        with patch.object(api, "_claim_checker", return_value=checker):
            return api.claim(api.ClaimRequest(**body))

    def test_claim_passes_the_play_and_returns_the_verdict(self):
        checker = FakeClaimChecker()
        result = self._post(checker, plays="HQ HJ", total_tricks=7, claimer="w")
        self.assertEqual(result["verdict"], "valid")
        self.assertEqual((result["declarer"], result["claimer"], result["plays"]), ("S", "W", 2))
        deal, strain, declarer, plays, kwargs = checker.calls[0]
        self.assertEqual(plays, ["HQ", "HJ"])
        self.assertEqual(kwargs["total_tricks"], 7)
        self.assertEqual(kwargs["claimer"], "w")

    def test_claim_accepts_a_list_of_cards(self):
        checker = FakeClaimChecker()
        self._post(checker, plays=["SA", "S2"])
        self.assertEqual(checker.calls[0][3], ["SA", "S2"])

    def test_bad_input_is_422(self):
        with self.assertRaises(api.HTTPException) as ctx:
            self._post(FakeClaimChecker(error="CheckClaimPBN error -98"))
        self.assertEqual(ctx.exception.status_code, 422)
        with self.assertRaises(api.HTTPException) as ctx:
            self._post(FakeClaimChecker(), budget=0)
        self.assertEqual(ctx.exception.status_code, 422)

    def test_a_library_without_claims_is_503(self):
        with self.assertRaises(api.HTTPException) as ctx:
            self._post(FakeClaimChecker(supported=False))
        self.assertEqual(ctx.exception.status_code, 503)



DEAL = "N:KJ3.T2.AKQJ96.96 AT72.Q863.8.K532 Q9.AKJ5.753.AQJ7 8654.974.T42.T84"
# DDS order: strain S, H, D, C, NT; hand N, E, S, W.
TABLE = [[9, 3, 9, 3], [11, 2, 11, 2], [12, 0, 12, 0], [11, 2, 10, 2], [12, 0, 12, 0]]


class FakeTable:
    def __getitem__(self, cell):
        strain, hand = cell
        return TABLE[strain][hand]


class FakeDds:
    DDSS_AVAILABLE = True

    def __init__(self, scores=("NS 990", "EW -990"), contracts=("NS:NS 6N", "EW:NS 6N")):
        self.scores, self.contracts, self.calls = list(scores), list(contracts), []

    def get_par_results(self, deals, mode=0):
        self.calls.append((deals, mode))
        return [{"dd": FakeTable(), "par_score": self.scores, "par_contracts": self.contracts}]


class DoubleDummyTests(unittest.TestCase):
    def _post(self, dds, **fields):
        body = {"deal": DEAL, **fields}
        with patch.object(api, "_claim_checker", return_value=dds):
            return api.double_dummy_table(api.DoubleDummyRequest(**body))

    def test_table_best_contracts_and_par(self):
        dds = FakeDds()
        result = self._post(dds, vul="ns", dealer="e")
        self.assertEqual(dds.calls, [([DEAL], 2)])
        self.assertEqual(result["tricks"]["N"], {"C": 11, "D": 12, "H": 11, "S": 9, "NT": 12})
        self.assertEqual(result["best"]["NS"]["C"], {"tricks": 11, "declarer": "N", "makes": "5C"})
        self.assertEqual(result["best"]["NS"]["NT"]["declarer"], "NS")
        self.assertIsNone(result["best"]["EW"]["S"]["makes"])
        self.assertEqual((result["vul"], result["dealer"]), ("NS", "E"))
        self.assertEqual(result["par"]["score_ns"], 990)
        self.assertEqual(result["par"]["text"], "6NT by N or S")
        self.assertNotIn("par_when_ns_bid_first", result)
        self.assertEqual(result["summary"],
                         "N-S make 6NT, 6D, 5H, 5C, 3S; E-W make nothing. Par 6NT by N or S, N-S +990.")

    def test_par_that_depends_on_who_bids_first(self):
        dds = FakeDds(scores=("NS 110", "EW 100"), contracts=("NS:NS 23H,N 3S", "EW:EW 4Sx"))
        result = self._post(dds)
        self.assertIsNone(result["par"])
        first = result["par_when_ns_bid_first"]
        self.assertEqual(first["text"], "2H or 3H by N or S; 3S by N")
        self.assertEqual(result["par_when_ew_bid_first"]["score_ns"], -100)
        self.assertTrue(result["par_when_ew_bid_first"]["contracts"][0]["doubled"])
        self.assertIn("when E-W bid first", result["summary"])
        self.assertEqual(self._post(FakeDds(scores=("NS 110", "EW 100"), contracts=("NS:NS 3H", "EW:EW 4Sx")),
                                    dealer="W")["par"]["text"], "4Sx by E or W")

    def test_bad_deals_are_422(self):
        for deal in ("KJ3.T2.AKQJ96.96 AT72.Q863.8.K532 Q9.AKJ5.753.AQJ7 8654.974.T42.T84",
                     DEAL.replace("KJ3", "KJ2"), DEAL.replace("AT72", "AT7"), DEAL.replace("8654", "8Z54")):
            with self.assertRaises(api.HTTPException) as ctx:
                self._post(FakeDds(), deal=deal)
            self.assertEqual(ctx.exception.status_code, 422, deal)
        with self.assertRaises(api.HTTPException) as ctx:
            self._post(FakeDds(), vul="N")
        self.assertEqual(ctx.exception.status_code, 422)

    def test_ten_and_lower_case_are_read(self):
        dds = FakeDds()
        self._post(dds, deal=DEAL.replace("T2", "102").lower())
        self.assertEqual(dds.calls[0][0], [DEAL])

    def test_no_library_is_503(self):
        with patch.object(api, "_claim_checker", side_effect=OSError("no dll")):
            with self.assertRaises(api.HTTPException) as ctx:
                api.double_dummy_table(api.DoubleDummyRequest(deal=DEAL))
        self.assertEqual(ctx.exception.status_code, 503)

if __name__ == "__main__":
    unittest.main()
