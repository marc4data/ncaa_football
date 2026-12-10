"""In-season weekly refreshes.

Two cadences, both driven by the cadence buckets in `src/endpoints.py` rather than by a
second list that could drift from it:

  Sunday  — results refresh. Bucket C2 (immutable once a week completes) for the week just
            played *and* the one before it, because stat corrections land late; plus bucket
            C1 (ratings, cumulative stats), which revises retroactively and is re-pulled
            whole.
  Tuesday — pre-game refresh. Bucket D (lines, pre-game win probability) for the upcoming
            week, plus C1 again, since polls and ratings publish early in the week.

Both force a re-fetch. The params match earlier requests by design — that is what makes
them refreshes — so the manifest's skip-if-present logic is deliberately bypassed here,
and staging's latest-file-per-params rule collapses the overlap.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from . import ingest
from .endpoints import (
    BY_PATH,
    BUCKET_IMMUTABLE_WK, BUCKET_PREGAME, BUCKET_REVISIONIST, PER_GAME, REGISTRY, SEASON,
    SEASON_TYPE, SEASON_WEEK,
)
from .snapshot import _calendar, current_week


def week_window(season: str, now: Optional[datetime] = None,
                include_prior: bool = True) -> List[Dict[str, str]]:
    """The week in play, plus the one before it — the weeks whose data can still change."""
    now = now or datetime.now(timezone.utc)
    target = current_week(season, now)
    if target is None:
        return []

    window = [target]
    if include_prior:
        calendar = sorted(_calendar(season), key=lambda e: e["startDate"])
        for i, entry in enumerate(calendar):
            same = (str(entry["week"]) == target["week"]
                    and entry["seasonType"] == target["seasonType"])
            if same and i > 0:
                prior = calendar[i - 1]
                window.insert(0, {"year": str(prior["season"]), "week": str(prior["week"]),
                                  "seasonType": prior["seasonType"]})
            if same:
                break
    return window


def _requests_for_bucket(bucket: str, season: str,
                         weeks: List[Dict[str, str]]) -> List[tuple]:
    """Expand a cadence bucket into concrete requests for this refresh."""
    out: List[tuple] = []
    for endpoint in REGISTRY:
        if endpoint.bucket != bucket:
            continue

        # PER-GAME FAN-OUT IN THE WEEKLY PATH, FOR CORRECTNESS RATHER THAN VOLUME.
        #
        # PER_GAME endpoints are opt-in and excluded from the sweep, so `include` is False
        # and the check below would skip them. /plays/stats is the exception: it is per-game
        # not because a season-scoped call would be large but because ANY call broader than
        # one game is truncated at 2,000 records, so a week-scoped weekly refresh would keep
        # landing an arbitrary 11% sample forever.
        #
        # The marker is opt-in per endpoint rather than blanket for PER_GAME, deliberately —
        # and ALL THREE PER_GAME ENDPOINTS ARE NOW IN, each for its own measured reason rather
        # than by relaxing the rule.
        #
        # plays/stats is in because anything wider is WRONG: a scope broader than one game is
        # truncated at 2,000 records, so a week-scoped refresh would land an arbitrary 11%
        # sample forever.
        #
        # game/box/advanced is in as of R-697. It was backfill-only on volume grounds until the
        # volume was measured against what it buys: it is the ONLY per-game participation share
        # in the warehouse, A107 built serving objects on it, and the one-off backfill never
        # asked about the current season — 0.0% coverage against 99.2% and 100% for the two
        # finished ones.
        #
        # metrics/wp is in as of R-716, AND A108 DELIBERATELY LEFT IT OUT ONE ROUND EARLIER, on
        # the grounds that it had "no reader and no request behind it". Both halves of that were
        # true and both stopped being true: Marc asked to rank games on lead changes and win
        # probability swings (R-709), and A114 measured every one of those columns NULL for all
        # seven games he named. The condition A108 named as the thing that would change the
        # answer is exactly the condition that arrived.
        #
        # ⚠️ SO THE NOTE NO LONGER GUARDS A LIST, IT EXPLAINS ONE. What keeps a fourth endpoint
        # from arriving by accident is test_the_weekly_per_game_set_is_exactly_these_three,
        # which pins the membership exactly and has to be edited on purpose.
        #
        # Measured on a two-week window, each addition costs one call per completed game:
        # 139 -> 239 for game/box/advanced, and 239 -> 339 for metrics/wp. Each DOUBLES nothing
        # and adds a flat ~100, because all three fan out over the same completed games.
        #
        # Scoped to the weeks in play, so a Sunday refresh asks about ~60 games rather than
        # re-fetching the whole season.
        if endpoint.strategy == PER_GAME:
            if not endpoint.extra.get("weekly_per_game"):
                continue
            from .backfill import completed_game_ids
            id_param = endpoint.extra.get("id_param", "id")
            for game_id in completed_game_ids(season, weeks=weeks):
                out.append((endpoint.path, {id_param: game_id}))
            continue

        if not endpoint.include:
            continue

        # 🚨 THE BUCKET DECIDES CADENCE. IT MUST NOT ALSO DECIDE SCOPE. R-656 / R-658.
        #
        # This branch runs BEFORE the strategy branches below, so for these two buckets it
        # overrides whatever the endpoint declared about how it is scoped. The old comment
        # here read "every endpoint in these buckets accepts an optional `week`, so scope
        # them all to the affected weeks" — true about the API and wrong about the intent.
        # ⚠️ ACCEPTING a `week` parameter is not the same as WANTING to be asked one week at
        # a time.
        #
        # What that cost, measured 2026-09-11: `/games` carries the kickoff time, and it sat
        # in BUCKET_HISTORICAL where no weekly refresh reaches it at all — 1,293 of the 2,053
        # games in the 2026 regular season, 63%, held a kickoff last fetched on 2026-08-15.
        # 🚨 AND THE OBVIOUS FIX WOULD HAVE MADE IT WORSE. Moving `/games` to BUCKET_PREGAME
        # without this opt-out lands it here, and `pregame_refresh` passes
        # `include_prior=False`, so `weeks` is THE CURRENT WEEK ALONE — one request, narrower
        # than the two `scores_refresh` already manages. The round would have shipped, every
        # DAG would have reported success, and 63% of the season would still be stale.
        #
        # ⚠️ R-658: `games/media` WAS ALREADY IN THAT TRAP. Its registry comment says it was
        # moved out of BUCKET_HISTORICAL because broadcast assignments are "announced roughly
        # twelve days ahead and change up to game week" — but it landed here, week-scoped to
        # the current week, so a game twelve days out was never in the request. Measured on
        # raw_games_media for 2026: fetched for weeks 1 and 2 only, plus a single whole-season
        # pull on 2026-08-21. The fix moved the endpoint and left the defect.
        #
        # ✅ SO THE OPT-OUT IS PER ENDPOINT, NOT PER BUCKET, AND THAT IS THE POINT. The three
        # other BUCKET_PREGAME endpoints are also declared SEASON_TYPE — `lines` and
        # `metrics/wp/pregame` among them — so "just respect the declared strategy" would
        # widen two SNAPSHOT endpoints to a whole season on every run. That is a quota change
        # nobody asked for, and it would be this change shipping a second decision. The flag
        # names exactly the endpoints whose freshness is a whole-season question.
        #
        # Same shape as `weekly_per_game` above: the registry is where fetch behaviour is
        # declared, and a marker there is visible in `python -m src.backfill --list`.
        if (bucket in (BUCKET_IMMUTABLE_WK, BUCKET_PREGAME)
                and not endpoint.extra.get("weekly_whole_season")):
            for week in weeks:
                out.append((endpoint.path, dict(week)))
        elif endpoint.strategy == SEASON_TYPE:
            # Both season types, not just `regular`. The weeks in play carry their own
            # seasonType, but these endpoints are season-scoped and so must be asked for
            # each — otherwise every bowl and playoff game would be invisible to the
            # weekly refresh from December onward, while the DAG still reported success.
            #
            # 🚨 2026-12-10: AND FOR THE WHOLE-SEASON SCHEDULE ENDPOINTS, POSTSEASON ALWAYS.
            # "The week in play decides" was right for ratings and cumulative stats and wrong
            # for the SCHEDULE. Bowl and playoff matchups are published in early December,
            # while the calendar still says the week in play is `regular` — and CFBD's own
            # calendar files the entire bowl season as ONE postseason week starting the
            # Saturday after the last regular week. So from Selection Sunday to that Saturday,
            # no refresh asked for the postseason at all. Measured: raw.raw_games held 2026
            # postseason exactly once, fetched 2026-08-15 when CFBD had nothing, while the
            # regular payload was re-fetched 17 times; srv_game carried 0 postseason rows
            # for 2026 against 54 and 86 for 2024 and 2025.
            #
            # Scoped to `weekly_whole_season` (games, games/media) — the endpoints whose
            # freshness is already a whole-season question. Ratings and stats keep the
            # week-decides rule (test_regular_season_weeks_do_not_request_postseason). Cost:
            # two calls per pregame run; an empty postseason in September is a normal 200.
            season_types = {w["seasonType"] for w in weeks} | {"regular"}
            if endpoint.extra.get("weekly_whole_season"):
                season_types.add("postseason")
            for season_type in sorted(season_types):
                out.append((endpoint.path, {"year": season, "seasonType": season_type}))
        elif endpoint.strategy == SEASON:
            out.append((endpoint.path, {"year": season}))
        elif endpoint.strategy == SEASON_WEEK:
            for week in weeks:
                out.append((endpoint.path, dict(week)))
    return out


# How far back a 200 still counts as "this run already got that one".
#
# 📊 SIZED FROM THE TWO CADENCES IT HAS TO SEPARATE, not picked. Airflow retries are minutes
# apart; weekly runs are seven days apart. Six hours is far larger than any retry chain and far
# smaller than any legitimate re-fetch, so it cannot mask either.
RETRY_WINDOW_HOURS = 6


def _run(requests: List[tuple], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Fetch each request, collecting failures rather than stopping at the first.

    🚨 A185 (cfdb-main-R-1860 / cfdb-main-R-1916). A RETRY RE-ISSUES ONLY WHAT IS STILL MISSING.
    Last Sunday this task ran three times, 522 requests each, because ONE request failed in the
    first attempt and one in the third — and the retry re-asked for all 522 to recover one. That
    is what produced the 429, and the weekend was discarded anyway.

    ✅ Every response already lands as a file and the manifest records its params, status and
    timestamp, so "did this attempt's predecessor already get this one?" is a question the raw
    layer can answer for free. A request with a 200 inside `RETRY_WINDOW_HOURS` is skipped.

    ⚠️ **THE LOUD-FAILURE RULE IS UNCHANGED FOR THE SPINE, AND THAT IS STILL THE POINT —
    *retry less, never fail quieter*.** A spine failure still raises, so nothing downstream
    publishes on a partial refresh of the things everything else hangs off.

    🚨 **A249 (cfdb-main-R-3471) NARROWED *WHAT* FAILS AND CHANGED NOTHING ABOUT *WHETHER IT IS
    LOUD*, WHICH IS THE WHOLE OF MARC'S "A".** 📊 Every SCHEDULED `cfbd_results_refresh` failed
    three Sundays running — 09-13, 09-20, 09-27 — on ONE `game/box/advanced` payload out of
    ~477, with a different transient status each week (429, 503, 500) and the same endpoint
    every time. **476 good payloads never loaded**, `load → dbt_run → dbt_test → publish →
    heartbeat` all went `upstream_failed`, and a human re-ran it by hand twice.

    ⚠️ **AN OPTIONAL FAILURE IS RECORDED, NOT SWALLOWED:** it lands in `failed_optional` and in
    `optional_failures`, and the gap it leaves is watched by `unadvanced` in
    `deploy/cfdb_heartbeat.sh`. **An endpoint may only be marked optional if such a watcher
    exists** — see `Endpoint.optional`. Without one this would trade a loud weekly failure for
    a silent data gap, which is strictly worse.

    🚨 AND THE SKIP IS KEYED ON A **200 WITHIN THE WINDOW**, NOT ON `manifest.exists()`, which
    ignores `status_code` — keying on that would skip exactly the requests that failed.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=RETRY_WINDOW_HOURS)

    fetched, touched, skipped = 0, set(), 0
    spine_failures, optional_failures = [], []
    for endpoint, params in requests:
        endpoint_key = endpoint.replace("/", "_")
        if ingest.manifest.succeeded_since(endpoint_key, params, cutoff):
            # An earlier attempt of this same run already has it. Its raw file is on disk and
            # `load_endpoint` reads the directory, so nothing downstream loses the payload.
            skipped += 1
            touched.add(endpoint_key)
            continue
        resp = ingest.fetch(endpoint, params)
        touched.add(endpoint_key)
        if resp.status_code == 200:
            fetched += 1
        else:
            line = f"{endpoint} {params} -> {resp.status_code}"
            registered = BY_PATH.get(endpoint)
            # ⚠️ AN UNKNOWN PATH IS SPINE. `BY_PATH` is the registry and a request whose
            # endpoint is not in it is not an endpoint anyone classified — treating it as
            # optional would make "I do not recognise this" the quiet branch.
            if registered is not None and registered.optional:
                optional_failures.append(line)
            else:
                spine_failures.append(line)

    failures = spine_failures + optional_failures
    summary = {"requests": len(requests), "fetched": fetched, "skipped": skipped,
               "failed": len(failures),
               # 🚨 A249 (cfdb-main-R-3471). TWO COUNTS, NOT ONE. A single `failed` hides the
               # one that matters: "three optional payloads missing" and "the games endpoint is
               # down" are different facts and a caller reading one number cannot tell them
               # apart.
               "failed_spine": len(spine_failures),
               "failed_optional": len(optional_failures),
               "endpoints": sorted(touched)}
    if failures:
        summary["failures"] = failures
    if optional_failures:
        summary["optional_failures"] = optional_failures
    if spine_failures:
        # Loud: a partial refresh of the SPINE must not read as a success.
        raise RuntimeError(
            f"{len(spine_failures)} of {len(requests)} requests failed "
            f"({skipped} already had a 200 from an earlier attempt and were not re-asked): "
            f"{spine_failures[:5]}")
    return summary


def results_refresh(season: Optional[str] = None,
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """Sunday: what just happened, plus everything that revises because of it."""
    now = now or datetime.now(timezone.utc)
    season = season or str(now.year)
    weeks = week_window(season, now, include_prior=True)
    if not weeks:
        return {"status": "skipped", "reason": f"no active week in {season}", "requests": 0}

    requests = (_requests_for_bucket(BUCKET_IMMUTABLE_WK, season, weeks)
                + _requests_for_bucket(BUCKET_REVISIONIST, season, weeks))
    return {"status": "ok", "weeks": weeks, **_run(requests)}


def scores_refresh(season: Optional[str] = None,
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """The game spine only: who played, what the score was, is it final.

    THIS IS THE CHEAP ONE, and being cheap is what makes it frequent. A full
    results_refresh is 31 requests — plays, drives, box scores, PPA, ratings — and running
    that every few hours through a season would cost roughly half the monthly quota to
    re-fetch data that does not change between Saturday night and Sunday morning.

    The Scores page needs one thing to stop lying: /games. That is TWO requests for the
    weeks in play, so this can run on a fine cadence and the heavy refresh can stay weekly.

    Why it matters for the opening weekend specifically: cfbd_midweek_results fires at 12:00
    UTC on Thursday, ten hours BEFORE Thursday's 22:00 kickoffs, and the next results run is
    Sunday. Without this, the twenty games of 27 August sit on the site marked "scheduled"
    until Sunday the 30th — and Scores is the most-visited surface on any sports site during
    a game week.

    Safe to run mid-slate, which is the property that lets it be frequent. CFBD reports
    `completed: false` for a game in progress, so a live game stays out of the completed set
    rather than being recorded as final at whatever the score was when we asked.
    """
    now = now or datetime.now(timezone.utc)
    season = season or str(now.year)
    weeks = week_window(season, now, include_prior=True)
    if not weeks:
        return {"status": "skipped", "reason": f"no active week in {season}", "requests": 0}

    requests = [("games", dict(week)) for week in weeks]
    return {"status": "ok", "weeks": weeks, **_run(requests)}


def pregame_refresh(season: Optional[str] = None,
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """Tuesday: what's expected to happen next, and the ratings that inform it."""
    now = now or datetime.now(timezone.utc)
    season = season or str(now.year)
    weeks = week_window(season, now, include_prior=False)
    if not weeks:
        return {"status": "skipped", "reason": f"no upcoming week in {season}", "requests": 0}

    requests = (_requests_for_bucket(BUCKET_PREGAME, season, weeks)
                + _requests_for_bucket(BUCKET_REVISIONIST, season, weeks))
    return {"status": "ok", "weeks": weeks, **_run(requests)}
