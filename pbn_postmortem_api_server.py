"""First-party REST API for cached postmortem-pbn dataframes."""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading

import duckdb
from datetime import datetime, timezone
from typing import List, Optional, Union

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

import pbn_double_dummy as double_dummy
import pbn_postmortem_create as create
import pbn_postmortem_service as service


app = FastAPI(title="postmortem-pbn API", version="1.0.0")


class SqlRequest(BaseModel):
    sql: str
    key: Optional[str] = None
    url: Optional[str] = None
    limit: int = 500


class BoardsRequest(BaseModel):
    key: Optional[str] = None
    url: Optional[str] = None
    columns: Optional[str] = None
    limit: int = 100


class SchemaRequest(BaseModel):
    key: Optional[str] = None
    url: Optional[str] = None
    pattern: Optional[str] = None
    limit: int = 200


class GenerateRequest(BaseModel):
    url: str
    sd_samples: int = 10
    force: bool = False


class ClaimRequest(BaseModel):
    """A claim: the deal at the start of play, the play so far, and the claim."""

    deal: str
    strain: str
    declarer: str
    plays: Union[List[str], str] = []
    claimer: Optional[str] = None
    total_tricks: Optional[int] = None
    leader: Optional[str] = None
    budget: int = 2_000_000


class DoubleDummyRequest(BaseModel):
    """One deal: PBN N:<N> <E> <S> <W>; vul None, NS, EW or Both; dealer optional."""

    deal: str
    vul: Optional[str] = "None"
    dealer: Optional[str] = None


# DDS keeps solver memory per thread; one table at a time.
_dd_lock = threading.Lock()


# A claim checks in milliseconds; the hardest valid ones need millions of
# nodes. Beyond this a request could hold a worker for minutes.
_MAX_CLAIM_BUDGET = 20_000_000


def _run(callable_, /, *args, **kwargs):
    try:
        return callable_(*args, **kwargs)
    except (FileNotFoundError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except duckdb.Error as exc:     # audit 2026-12-03 P7: was a bare HTTP 500
        raise HTTPException(status_code=422, detail=f"SQL error: {exc}") from exc


_GENERATE_TIMEOUT_S = 600


def _generate_isolated(
    url: str, sd_samples: Optional[int] = None, force: bool = False
) -> dict:
    """The game's description. A saved game is read here; a new one is built in a child process, so that a
    native crash of the solver cannot kill uvicorn. Without sd_samples a saved game of any count will do."""
    url = (url or "").strip()
    if sd_samples is not None:
        sd_samples = max(1, min(int(sd_samples), 1000))
    saved = None if force else create.saved_postmortem(url, sd_samples)
    if saved is not None:
        return saved[1]
    if sd_samples is None:
        sd_samples = create.DEFAULT_SD_SAMPLES
    here = pathlib.Path(__file__).resolve().parent
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as handle:
        meta_path = pathlib.Path(handle.name)
    try:
        command = [
            sys.executable,
            str(here / "pbn_postmortem_create.py"),
            url,
            "--sd-samples",
            str(sd_samples),
            "--meta-out",
            str(meta_path),
        ]
        if force:
            command.append("--force")
        try:
            proc = subprocess.run(
                command,
                cwd=str(here),
                capture_output=True,
                text=True,
                timeout=_GENERATE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"Generate timed out after {_GENERATE_TIMEOUT_S}s for {url}"
            ) from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            # The child's last line names the reason ("ValueError: Only public http(s) URLs ..."): a caller
            # gets that as 422, not the traceback as a bare 500 (audit 2026-12-03 P7).
            last = next((line.strip() for line in reversed(detail.splitlines()) if line.strip()), "")
            reason = re.match(r"^(?:\w+\.)*(ValueError|FileNotFoundError|KeyError): (.+)$", last)
            if reason:
                raise ValueError(reason.group(2))
            raise RuntimeError(detail[-4000:] if len(detail) > 4000 else detail)
        return json.loads(meta_path.read_text(encoding="utf-8"))
    finally:
        meta_path.unlink(missing_ok=True)


def _frame(key: Optional[str] = None, url: Optional[str] = None):
    """Load a cached game, or generate when key/url is a PBN/LIN/BBO source."""
    source = create.source_url_from_key_or_url(key, url)
    if source:
        meta = _generate_isolated(source)
        return service.load_postmortem(meta.get("key"))
    return service.load_postmortem((key or url or None))


@app.get("/health")
def health() -> dict:
    info = _run(service.dataset_info)
    return {"status": "ok", "service": "postmortem-pbn-api", **info}


@app.get("/pbn/dataset-info")
def dataset_info() -> dict:
    return _run(service.dataset_info)


@app.get("/pbn/games")
def games(limit: int = Query(100, ge=1, le=500)) -> dict:
    rows = _run(service.list_cached_postmortems)[:limit]
    return {"games": rows, "count": len(rows)}


def _board_payload(key: Optional[str], url: Optional[str], columns: Optional[str], limit: int) -> dict:
    frame, meta = _run(_frame, key, url)
    selected = [column.strip() for column in columns.split(",")] if columns else None
    return _run(service.board_results, frame, meta, columns=selected, limit=limit)


@app.get("/pbn/boards")
def boards_get(
    key: Optional[str] = Query(None),
    columns: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=5000),
) -> dict:
    return _board_payload(key, None, columns, limit)


@app.post("/pbn/boards")
def boards_post(request: BoardsRequest) -> dict:
    return _board_payload(request.key, request.url, request.columns, request.limit)


@app.post("/pbn/sql")
def sql(request: SqlRequest) -> dict:
    frame, meta = _run(_frame, request.key, request.url)
    result = _run(service.run_sql, frame, request.sql, limit=request.limit)
    result["meta"] = meta
    return result


@app.get("/pbn/schema")
def schema_get(
    key: Optional[str] = Query(None),
    pattern: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=5000),
) -> dict:
    frame, _meta = _run(_frame, key, None)
    return _run(service.schema_columns, frame, pattern=pattern, limit=limit)


@app.post("/pbn/schema")
def schema_post(request: SchemaRequest) -> dict:
    frame, _meta = _run(_frame, request.key, request.url)
    return _run(service.schema_columns, frame, pattern=request.pattern, limit=request.limit)


@app.get("/pbn/parquet")
def parquet(key: Optional[str] = Query(None)) -> Response:
    frame, meta = _run(service.load_postmortem, key)
    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    filename = meta.get("cache_file") or "postmortem-pbn.parquet"
    return Response(
        content=buffer.getvalue(),
        media_type="application/vnd.apache.parquet",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@app.post("/pbn/generate")
def generate(request: GenerateRequest) -> dict:
    try:
        return _generate_isolated(
            request.url,
            sd_samples=request.sd_samples,
            force=request.force,
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _claim_checker():
    """mlBridge's DDS wrapper, imported on first use (it loads the library)."""
    create._ensure_mlbridge_on_path()
    from mlBridge import dds_ddss

    return dds_ddss


@app.post("/pbn/claim")
def claim(request: ClaimRequest) -> dict:
    """Whether a claim holds however the cards the claimer cannot see lie.

    The claimer sees their own hand and dummy; the other two may be split any
    way consistent with the play and are played by an adversary. Without
    total_tricks, the largest valid claim. Totals count tricks already won.
    """
    plays = request.plays.split() if isinstance(request.plays, str) else request.plays
    if not 1 <= request.budget <= _MAX_CLAIM_BUDGET:
        raise HTTPException(
            status_code=422, detail=f"budget must be 1 .. {_MAX_CLAIM_BUDGET:,} nodes"
        )
    try:
        checker = _claim_checker()
    except (ImportError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"claim checker unavailable: {exc}") from exc
    if not checker.claim_supported():
        raise HTTPException(
            status_code=503,
            detail="the loaded DDS library has no claim checker (CheckClaimPBN)",
        )
    try:
        result = checker.check_claim(
            request.deal,
            request.strain,
            request.declarer,
            plays,
            claimer=request.claimer,
            total_tricks=request.total_tricks,
            leader=request.leader,
            budget=request.budget,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    claimer = (request.claimer or request.declarer).strip().upper()
    return {
        "deal": request.deal,
        "strain": request.strain,
        "declarer": request.declarer.strip().upper(),
        "claimer": claimer,
        "plays": len(plays),
        "total_tricks": request.total_tricks,
        **result,
        "model": (
            "Valid only if it holds however the cards the claimer cannot see lie: "
            "the claimer sees their hand and dummy; a defender's claim must work "
            "whatever partner holds and plays. undecided = budget ran out; treat as "
            "rejected, as BBO does."
        ),
    }


@app.post("/pbn/dd")
def double_dummy_table(request: DoubleDummyRequest) -> dict:
    """Double-dummy tricks for every declarer and strain, and par.

    tricks[seat][strain]; best[side][strain] with the declarer and the
    contract that makes; par (score for North-South and the contracts),
    chosen by the dealer's side when it matters; summary in words.
    """
    try:
        dds = _claim_checker()
    except (ImportError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"double-dummy library unavailable: {exc}") from exc
    if not getattr(dds, "DDSS_AVAILABLE", True):
        raise HTTPException(status_code=503, detail="the double-dummy library is not loaded")
    try:
        deal = double_dummy.normalize_deal(request.deal)
        with _dd_lock:
            return double_dummy.solve(deal, request.vul, request.dealer, dds=dds)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PBN_POSTMORTEM_API_PORT", "8520"))
    print(
        f"[postmortem-pbn-api] start {datetime.now(timezone.utc).isoformat()} port={port}",
        flush=True,
    )
    uvicorn.run(app, host="0.0.0.0", port=port, timeout_keep_alive=600)
