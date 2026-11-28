"""Double-dummy table and par for one deal (POST /pbn/dd).

The solving is mlBridge's DDS wrapper (CalcAllTablesPBNx with par); this
module checks the deal and turns DDS's table and par strings into plain
fields: tricks per declarer and strain, the best contract each side makes,
and par with its contracts in words.
"""

from __future__ import annotations

import re
from typing import Dict, Optional

SEATS = "NESW"
STRAINS = ("C", "D", "H", "S", "NT")
# DDSSResult's strain index: 0=S, 1=H, 2=D, 3=C, 4=NT.
_DDS_STRAIN = {"S": 0, "H": 1, "D": 2, "C": 3, "NT": 4}
# DDS par modes: 0 none, 1 both, 2 NS, 3 EW vulnerable.
VUL_MODES = {"None": 0, "Both": 1, "NS": 2, "EW": 3}
_VUL_ALIASES = {
    "": "None", "NONE": "None", "-": "None", "LOVE": "None", "O": "None",
    "BOTH": "Both", "ALL": "Both", "B": "Both",
    "NS": "NS", "N-S": "NS",
    "EW": "EW", "E-W": "EW",
}
_RANKS = "AKQJT98765432"
_PAR_CONTRACT = re.compile(r"^([NESW]{1,2}) ([1-7]+)([CDHSN])(x?)$")


def normalize_vul(vul: Optional[str]) -> str:
    key = (vul or "").strip().upper()
    if key not in _VUL_ALIASES:
        raise ValueError(f"vul must be None, NS, EW or Both, not {vul!r}")
    return _VUL_ALIASES[key]


def normalize_deal(deal: str) -> str:
    """Check a PBN deal (N:<N> <E> <S> <W>, any first seat) and return it.

    Every hand needs 13 cards, suits S.H.D.C, and the four hands the 52
    cards once each. "10" is read as T.
    """
    text = " ".join((deal or "").replace("10", "T").split())
    if len(text) < 2 or text[1] != ":" or text[0].upper() not in SEATS:
        raise ValueError("deal must start with the first seat, e.g. N:AK2.QJ3.T98.7654 ...")
    first = text[0].upper()
    hands = text[2:].strip().upper().split(" ")
    if len(hands) != 4:
        raise ValueError(f"deal needs four hands after {first}:, got {len(hands)}")
    seen = set()
    for offset, hand in enumerate(hands):
        seat = SEATS[(SEATS.index(first) + offset) % 4]
        suits = hand.split(".")
        if len(suits) != 4:
            raise ValueError(f"{seat}'s hand {hand!r} needs four suits S.H.D.C")
        count = 0
        for suit, cards in zip("SHDC", suits):
            for card in cards:
                if card not in _RANKS:
                    raise ValueError(f"{seat}'s hand has a bad card {suit}{card}")
                if (suit, card) in seen:
                    raise ValueError(f"{suit}{card} is in two hands")
                seen.add((suit, card))
                count += 1
        if count != 13:
            raise ValueError(f"{seat} holds {count} cards, not 13")
    return f"{first}:{' '.join(hands)}"


def _seats_in_words(seats: str) -> str:
    return " or ".join(seats) if len(seats) == 2 else seats


def par_contract_words(token: str) -> Optional[Dict[str, object]]:
    """One DDS par contract, e.g. "NS 23S" (2S or 3S by N or S) or "E 5Dx"."""
    match = _PAR_CONTRACT.match(token.strip())
    if not match:
        return None
    seats, levels, strain, doubled = match.groups()
    strain = "NT" if strain == "N" else strain
    names = [f"{level}{strain}{'x' if doubled else ''}" for level in levels]
    return {
        "contracts": names,
        "declarers": list(seats),
        "doubled": bool(doubled),
        "text": f"{' or '.join(names)} by {_seats_in_words(seats)}",
    }


def par_side(par_contracts: str) -> Dict[str, object]:
    """DDS's "NS:NS 6N" or "EW:N 4S,S 4H" read into words; raw kept."""
    _, _, body = par_contracts.partition(":")
    pieces = [piece for piece in body.split(",") if piece.strip()]
    read = [par_contract_words(piece) for piece in pieces]
    if not pieces:
        return {"raw": par_contracts, "contracts": [], "text": "pass out"}
    if any(item is None for item in read):
        return {"raw": par_contracts, "contracts": [], "text": body.strip()}
    return {
        "raw": par_contracts,
        "contracts": read,
        "text": "; ".join(item["text"] for item in read),
    }


def _score_ns(par_score: str) -> Optional[int]:
    """DDS "NS 420" / "NS -100" / "EW 420" -> the score for North-South."""
    side, _, value = par_score.strip().partition(" ")
    try:
        score = int(value)
    except ValueError:
        return None
    return score if side == "NS" else -score


def build_result(deal: str, vul: str, dealer: Optional[str], table, par: dict) -> dict:
    """The response for one deal from its DDSSResult table and DDS par."""
    tricks = {
        seat: {strain: int(table[_DDS_STRAIN[strain], SEATS.index(seat)]) for strain in STRAINS}
        for seat in SEATS
    }
    best = {}
    for side in ("NS", "EW"):
        row = {}
        for strain in STRAINS:
            seat = max(side, key=lambda s: tricks[s][strain])
            taken = tricks[seat][strain]
            row[strain] = {
                "tricks": taken,
                "declarer": seat if tricks[side[0]][strain] != tricks[side[1]][strain] else side,
                "makes": f"{taken - 6}{strain}" if taken >= 7 else None,
            }
        best[side] = row
    scores = par.get("par_score") or []
    contracts = par.get("par_contracts") or []
    # DDS gives par twice: when North-South bid first, and when East-West do.
    # They differ only when both sides can reach the same level; the dealer's
    # side bids first.
    par_ns_first = {
        "score_ns": _score_ns(scores[0]) if scores else None,
        **par_side(contracts[0] if contracts else ""),
    }
    par_ew_first = {
        "score_ns": _score_ns(scores[1]) if len(scores) > 1 else None,
        **par_side(contracts[1] if len(contracts) > 1 else ""),
    }
    same = (par_ns_first["score_ns"], par_ns_first["text"]) == (
        par_ew_first["score_ns"], par_ew_first["text"])
    if dealer:
        chosen = par_ns_first if dealer in "NS" else par_ew_first
    else:
        chosen = par_ns_first if same else None
    out = {
        "deal": deal,
        "vul": vul,
        "dealer": dealer,
        "tricks": tricks,
        "best": best,
        "par": chosen,
    }
    if not same:
        out["par_when_ns_bid_first"] = par_ns_first
        out["par_when_ew_bid_first"] = par_ew_first
    out["summary"] = _summary(best, chosen, par_ns_first, par_ew_first)
    return out


def _makes_words(row: dict) -> str:
    order = sorted(
        (cell for cell in row.values() if cell["makes"]),
        key=lambda cell: (-int(cell["makes"][0]), STRAINS[::-1].index(cell["makes"][1:])),
    )
    return ", ".join(cell["makes"] for cell in order) or "nothing"


def _par_words(par: dict) -> str:
    score = par["score_ns"]
    if not score:
        return f"par {par['text']}, 0"
    side = "N-S" if score > 0 else "E-W"
    return f"par {par['text']}, {side} +{abs(score)}"


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _summary(best: dict, chosen: Optional[dict], ns_first: dict, ew_first: dict) -> str:
    text = f"N-S make {_makes_words(best['NS'])}; E-W make {_makes_words(best['EW'])}."
    if chosen:
        return f"{text} {_upper_first(_par_words(chosen))}."
    return (f"{text} {_upper_first(_par_words(ns_first))} when N-S bid first; "
            f"{_par_words(ew_first)} when E-W bid first.")


def solve(deal: str, vul: Optional[str] = None, dealer: Optional[str] = None, dds=None) -> dict:
    """DD table and par for one deal; dds is mlBridge.dds_ddss (or a fake)."""
    deal = normalize_deal(deal)
    vul = normalize_vul(vul)
    if dealer is not None:
        dealer = dealer.strip().upper()
        if dealer not in SEATS:
            raise ValueError(f"dealer must be N, E, S or W, not {dealer!r}")
    result = dds.get_par_results([deal], mode=VUL_MODES[vul])[0]
    return build_result(deal, vul, dealer, result["dd"], result)
