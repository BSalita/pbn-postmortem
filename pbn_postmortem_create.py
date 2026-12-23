"""Headless PBN/LIN load and augmentation (library create layer).

Only the FastAPI server imports this. Streamlit and MortyBridgeMCP reach
generate through POST /pbn/generate.
"""

from __future__ import annotations

import ipaddress
import json
import pathlib
import re
import socket
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import polars as pl
from endplay.parsers import lin, pbn
from endplay.types import Board

import pbn_postmortem_service as service

_APP_DIR = pathlib.Path(__file__).resolve().parent
_LIN_BODY_MARKERS = ('pn|', 'md|', 'qx|', 'vg|', 'mb|', 'sv|', 'ah|')
_FETCH_SCHEMES = ('http', 'https')
DEFAULT_SD_SAMPLES = 10
RECOMMENDED_BOARD_MAX = 100
# Audit 2026-12-03 P1: the service reads only http(s) on public addresses (also a ?linurl= target and
# every redirect), at most MAX_SOURCE_BYTES, at most MAX_BOARDS boards (an error, not a warning); a value without a scheme must
# name a sample file that sits beside this module (the app's default game). No file://, no paths.
MAX_SOURCE_BYTES = 2_000_000
MAX_BOARDS = 400                # the default sample game has 320
MAX_REDIRECTS = 5
FETCH_TIMEOUT_S = 20


def _ensure_mlbridge_on_path() -> None:
    for path in (_APP_DIR, _APP_DIR.parent, _APP_DIR.parent.parent):
        if (path / 'mlBridge').is_dir():
            text = str(path)
            if text not in sys.path:
                sys.path.append(text)
            return
    raise FileNotFoundError(
        f"mlBridge not found next to {_APP_DIR}, {_APP_DIR.parent}, or {_APP_DIR.parent.parent}"
    )


def _first_query_value(query: str, *names: str) -> Optional[str]:
    if not query:
        return None
    qs = parse_qs(query, keep_blank_values=True)
    for name in names:
        values = qs.get(name)
        if values and str(values[0]).strip():
            return values[0]
    return None


def looks_like_lin_body(text: str) -> bool:
    if not text or '|' not in text:
        return False
    lowered = text.lstrip().lower()
    return any(marker in lowered for marker in _LIN_BODY_MARKERS)


def lin_payload_from_url(url: str) -> Optional[str]:
    """Return the LIN document embedded in ?lin= , or None."""
    value = _first_query_value(urlparse(url).query, 'lin')
    if value and looks_like_lin_body(value):
        return value
    return None


def lin_fetch_url_from_url(url: str) -> Optional[str]:
    """Return a LIN file URL from ?linurl= or from ?lin= pointing at a file."""
    parsed = urlparse(url)
    linurl = _first_query_value(parsed.query, 'linurl')
    if linurl:
        return linurl.strip()
    value = _first_query_value(parsed.query, 'lin')
    if not value or looks_like_lin_body(value):
        return None
    stripped = value.strip()
    if stripped.lower().endswith('.lin') or stripped.startswith(('http://', 'https://', 'file://')):
        return stripped
    return None


def looks_like_source_url(value: Optional[str]) -> bool:
    """True when value is a PBN/LIN path or a BBO Hand Viewer / linfetch URL.

    Cache keys such as ``handviewer-deadbeef`` are not source URLs.
    """
    value = (value or '').strip()
    if not value:
        return False
    lower = value.lower()
    if lower.startswith(('http://', 'https://', 'file://')):
        return True
    if 'lin=' in lower or 'linurl=' in lower:
        return True
    if 'linfetch' in lower:
        return True
    return lower.endswith(('.pbn', '.lin'))


def source_url_from_key_or_url(
    key: Optional[str] = None,
    url: Optional[str] = None,
) -> Optional[str]:
    """Prefer ``url``, else ``key``, when either is a fetchable source."""
    for value in (url, key):
        if looks_like_source_url(value):
            return value.strip()
    return None


def is_lin_fetch_url(url: str) -> bool:
    """BBO vugraph/webutil linfetch endpoints return a LIN document."""
    path = urlparse(url).path.lower()
    return 'linfetch' in path


def input_suffix(url: str) -> str:
    """File suffix of a local path or of the URL path (ignores query string)."""
    parsed = urlparse(url)
    if parsed.scheme in _FETCH_SCHEMES:
        return pathlib.Path(parsed.path).suffix.lower()
    return pathlib.Path(url).suffix.lower()


def display_path_for_source(url: str, suffix: str) -> pathlib.Path:
    """Filesystem-safe stem used as the boards-dict key / cache display name."""
    if not suffix.startswith('.'):
        suffix = '.' + suffix
    parsed = urlparse(url)
    if parsed.scheme in ('http', 'https'):
        stem = pathlib.Path(parsed.path).stem or 'source'
        return pathlib.Path(stem + suffix)
    path = pathlib.Path(url)
    if path.suffix.lower() != suffix:
        return path.with_suffix(suffix)
    return path


def _check_public_host(host: Optional[str]) -> None:
    """Refuse loopback, private, link-local, CGNAT/tailnet and other non-global addresses."""
    if not host:
        raise ValueError("The URL has no host.")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError(f"Cannot resolve host {host}.") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split('%')[0])
        if not address.is_global:
            raise ValueError(f"{host} is not a public address; only public http(s) URLs are read.")


def _public_url(url: str) -> str:
    """The address exactly as requests will open it, once its host is checked.

    urlparse and requests read a backslash, a control character or a user name in an address differently, so such
    an address is refused.
    """
    import requests

    if '\\' in url or any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("The URL has characters that are not allowed.")
    if urlparse(url).scheme not in _FETCH_SCHEMES:
        raise ValueError("Only http(s) URLs are read.")
    try:
        url = requests.Request('GET', url).prepare().url
    except requests.RequestException as exc:
        raise ValueError(f"The URL cannot be read: {exc}") from exc
    parsed = urlparse(url)
    if '@' in parsed.netloc:
        raise ValueError("A URL with a user name is not read.")
    _check_public_host(parsed.hostname)
    return url


def _fetch_remote(url: str) -> str:
    import requests

    for _hop in range(MAX_REDIRECTS + 1):
        url = _public_url(url)
        with requests.get(url, stream=True, timeout=FETCH_TIMEOUT_S, allow_redirects=False) as response:
            if response.is_redirect or response.is_permanent_redirect:
                url = urljoin(url, response.headers.get('Location', ''))
                continue
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                data.extend(chunk)
                if len(data) > MAX_SOURCE_BYTES:
                    raise ValueError(f"The file is larger than {MAX_SOURCE_BYTES // 1_000_000} MB.")
            return data.decode(response.encoding or 'utf-8', errors='replace')
    raise ValueError(f"More than {MAX_REDIRECTS} redirects.")


def sample_file(value: str) -> Optional[pathlib.Path]:
    """A bare file name of a .pbn/.lin sample beside this module, else None."""
    value = (value or '').strip()
    if not value or urlparse(value).scheme or pathlib.PurePath(value).name != value:
        return None
    if '/' in value or '\\' in value or pathlib.Path(value).suffix.lower() not in ('.pbn', '.lin'):
        return None
    path = _APP_DIR / value
    return path if path.is_file() else None


def _read_text(url: str) -> str:
    """Read a source: a public http(s) URL, or a sample file beside the app by bare name."""
    url = (url or '').strip()
    if urlparse(url).scheme in _FETCH_SCHEMES:
        return _fetch_remote(url)
    sample = sample_file(url)
    if sample is None:
        raise ValueError("Only public http(s) URLs (or a BBO Hand Viewer URL with ?lin=) are read.")
    return sample.read_text(encoding='utf-8')


_RESULT_OR_CONTRACT = re.compile(r'^[ \t]*\[(Result|Contract)\s+"([^"]*)"\]', re.IGNORECASE | re.MULTILINE)


def _load_pbn(file_data: str) -> List[Board]:
    """endplay reads a missing result as 0 tricks and a missing contract as a board that was passed out. Here such a
    board gets no_result = True, or no contract."""
    def repeated(match):
        # Under another name endplay keeps the words of the file as they are. A contract "?" would lose the dealer.
        name, value = match[1].title(), match[2].strip()
        return f'[Given{name} "{value}"]\n[{name} "{"" if value == "?" else value}"]'

    boards = pbn.loads(_RESULT_OR_CONTRACT.sub(repeated, file_data))
    for board in boards:
        result, contract = (board.info.pop(name, '').strip() for name in ('GivenResult', 'GivenContract'))
        if 'ScoreTable' in board.info:
            continue        # results of many tables, in their own columns
        board.no_result = result in ('', '?')
        if contract in ('', '?'):
            board.contract = None
    return boards


def _parse_boards(file_data: str, kind: str, source: str) -> List[Board]:
    try:
        boards = lin.loads(file_data) if kind == 'lin' else _load_pbn(file_data)
    except Exception as exc:
        raise ValueError(f"Error parsing {kind.upper()} data from {source}: {exc}") from exc
    if not boards:
        raise ValueError(f"{source} has no boards.")
    if len(boards) > MAX_BOARDS:
        raise ValueError(f"{source} has {len(boards)} boards; at most {MAX_BOARDS} are read.")
    return boards


def load_boards_from_source(url: str) -> Tuple[List[Board], pathlib.Path, str]:
    """Load endplay boards from a PBN/LIN file or a BBO Hand Viewer URL."""
    url = (url or '').strip()
    if not url:
        raise ValueError("A PBN, LIN, or BBO Hand Viewer URL is required.")

    lin_text = lin_payload_from_url(url)
    if lin_text:
        path_url = display_path_for_source(url, '.lin')
        return _parse_boards(lin_text, 'lin', url), path_url, 'lin'

    lin_remote = lin_fetch_url_from_url(url)
    if lin_remote:
        path_url = display_path_for_source(lin_remote, '.lin')
        try:
            file_data = _read_text(lin_remote)
        except Exception as exc:
            raise ValueError(f"Error opening or reading {lin_remote}: {exc}") from exc
        return _parse_boards(file_data, 'lin', lin_remote), path_url, 'lin'

    if is_lin_fetch_url(url):
        path_url = display_path_for_source(url, '.lin')
        try:
            file_data = _read_text(url)
        except Exception as exc:
            raise ValueError(f"Error opening or reading {url}: {exc}") from exc
        return _parse_boards(file_data, 'lin', url), path_url, 'lin'

    suffix = input_suffix(url)
    if suffix not in ('.pbn', '.lin'):
        if suffix in ('.html', '.htm', '') and ('lin=' in url.lower() or 'linurl=' in url.lower()):
            raise ValueError(
                "Could not find LIN data in the URL. For BBO Hand Viewer use "
                "?lin=<lin body> or ?linurl=<lin file url>."
            )
        raise ValueError(
            f"Unsupported file type: {suffix or pathlib.Path(url).suffix}. "
            "Use a .pbn/.lin file or a BBO Hand Viewer URL with ?lin= or ?linurl=."
        )
    kind = suffix.lstrip('.')
    try:
        file_data = _read_text(url)
    except Exception as exc:
        raise ValueError(f"Error opening or reading {url}: {exc}") from exc
    path_url = display_path_for_source(url, suffix)
    return _parse_boards(file_data, kind, url), path_url, kind


def boards_to_mlbridge_df(boards: List[Board], path_url: pathlib.Path) -> pl.DataFrame:
    _ensure_mlbridge_on_path()
    from mlBridge import mlBridgeEndplayLib

    for seat in ('North', 'East', 'South', 'West'):
        if not any(seat in board.info for board in boards):     # a file without player names
            for board in boards:
                board.info[seat] = ''
    df = mlBridgeEndplayLib.endplay_boards_to_df({path_url: boards})
    df = mlBridgeEndplayLib.convert_endplay_df_to_mlBridge_df(df)
    if any(getattr(board, 'no_result', False) for board in boards) and df.height == len(boards):
        unknown = pl.Series([getattr(board, 'no_result', False) for board in boards]) & (pl.Series(df['Contract']) != 'PASS')
        df = df.with_columns(pl.when(unknown).then(None).otherwise(pl.col(name)).alias(name) for name in ('Result', 'Tricks', 'Score'))
    return df


def augment_boards_df(
    df: pl.DataFrame,
    sd_samples: int = DEFAULT_SD_SAMPLES,
    progress: Optional[Any] = None,
    lock_func: Optional[Callable[..., pl.DataFrame]] = None,
) -> pl.DataFrame:
    _ensure_mlbridge_on_path()
    from mlBridge.mlBridgeAugmentLib import AllAugmentations

    sd_samples = max(1, min(int(sd_samples), 1000))
    augmenter = AllAugmentations(
        df,
        None,
        sd_productions=sd_samples,
        progress=progress,
        lock_func=lock_func,
    )
    df, _hrs = augmenter.perform_all_augmentations()
    return df


def saved_postmortem(url: str, sd_samples: Optional[int] = None) -> Optional[Tuple[pl.DataFrame, Dict[str, Any]]]:
    """(df, meta) of a source that was built before, read from its file; None when there is none. Solves nothing.

    sd_samples: only one that was built with this sample count. A game saved without a note of its count passes
    for the default, which nearly every game is built with; meta says None for it.
    """
    try:
        df, meta = service.load_postmortem(service.url_to_cache_key(url))
    except FileNotFoundError:
        return None
    if sd_samples is not None and sd_samples != (meta['sd_samples'] or DEFAULT_SD_SAMPLES):
        return None
    return df, {
        **meta,
        'cached': True,
        'query_hint': (
            'Pass this key, or the same URL, to /pbn/boards, /pbn/sql, or /pbn/schema.'
        ),
    }


def generate_postmortem(
    url: str,
    *,
    sd_samples: int = DEFAULT_SD_SAMPLES,
    force: bool = False,
    progress: Optional[Any] = None,
    lock_func: Optional[Callable[..., pl.DataFrame]] = None,
) -> Tuple[pl.DataFrame, Dict[str, Any]]:
    """Load, augment, and cache one PBN/LIN/Hand Viewer source. Returns (df, meta)."""
    url = (url or '').strip()
    if not url:
        raise ValueError("A PBN, LIN, or BBO Hand Viewer URL is required.")
    sd_samples = max(1, min(int(sd_samples), 1000))
    key = service.url_to_cache_key(url)
    saved = None if force else saved_postmortem(url, sd_samples)
    if saved is not None:
        return saved

    boards, path_url, kind = load_boards_from_source(url)
    warning = None
    if len(boards) > RECOMMENDED_BOARD_MAX:
        warning = (
            f"{url} has {len(boards)} boards. More than {RECOMMENDED_BOARD_MAX} "
            "boards may result in instability."
        )
    df = boards_to_mlbridge_df(boards, path_url)
    df = augment_boards_df(df, sd_samples=sd_samples, progress=progress, lock_func=lock_func)
    df = service.apply_default_board_flags(df)
    service.save_augmented_df_to_cache(df, url, sd_samples)
    _df, meta = service.load_postmortem(key)
    meta = {
        **meta,
        'cached': False,
        'kind': kind,
        'sd_samples': sd_samples,
        'board_count': df.height,
        'query_hint': (
            'Pass this key, or the same URL, to /pbn/boards, /pbn/sql, or /pbn/schema.'
        ),
    }
    if warning:
        meta['warning'] = warning
    return df, meta


def _cli(argv: Optional[List[str]] = None) -> int:
    """Write generate() meta JSON to --meta-out. Used by the API subprocess."""
    import argparse

    parser = argparse.ArgumentParser(description="Generate a postmortem-pbn cache entry.")
    parser.add_argument("url")
    parser.add_argument("--sd-samples", type=int, default=DEFAULT_SD_SAMPLES)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--meta-out", required=True)
    args = parser.parse_args(argv)
    _df, meta = generate_postmortem(
        args.url, sd_samples=args.sd_samples, force=args.force
    )
    pathlib.Path(args.meta_out).write_text(json.dumps(meta), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
