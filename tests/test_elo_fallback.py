"""A blank pregame Elo is filled only from CFBD's own chain, and only from the past (cfdb-wtc-R-2601).

`own_features.fill_missing_elo` fills a BLANK pregame Elo on an FBS-vs-FBS game with the same team's
postgame Elo from its most recent completed FBS-vs-FBS game of the same season, kicked off earlier.

Every fixture here puts a FORBIDDEN source beside the allowed one, carrying a DIFFERENT value — a
later game, last season, an FCS game — so a fallback that reads the wrong game returns the wrong
number rather than the right one by coincidence. No warehouse, no scikit-learn: runs in CI.
"""
import numpy as np
import pandas as pd

from modeling import own_features as of

T0 = pd.Timestamp("2026-09-05 18:00", tz="UTC")


def _game(gid, season, week, home, away, home_pre, home_post, away_pre=1500.0, away_post=1500.0,
          played=True, home_cls="fbs", away_cls="fbs"):
    return {"game_id": gid, "season": season, "week": week,
            "start_date": T0 + pd.Timedelta(weeks=week - 1) + pd.DateOffset(years=season - 2026),
            "home_team": home, "away_team": away, "home_classification": home_cls, "away_classification": away_cls,
            "home_points": 24.0 if played else np.nan, "away_points": 17.0 if played else np.nan,
            "home_pregame_elo": home_pre, "home_postgame_elo": home_post if played else np.nan,
            "away_pregame_elo": away_pre, "away_postgame_elo": away_post if played else np.nan}


def _frame(*rows):
    return pd.DataFrame(list(rows))


def _filled(games, gid, side="home"):
    out, fills = of.fill_missing_elo(games)
    return out.set_index("game_id").loc[gid, f"{side}_pregame_elo"], fills


def test_a_blank_is_filled_from_the_latest_earlier_fbs_game():
    """The Mountain West Championship case: Week 14 blank, Week 13 postgame 1725."""
    games = _frame(_game(1, 2026, 12, "NM", "X", 1688, 1679),
                   _game(2, 2026, 13, "NM", "Y", 1679, 1725),
                   _game(3, 2026, 14, "NM", "NDSU", np.nan, None, away_pre=np.nan, played=False),
                   _game(4, 2026, 13, "Z", "NDSU", 1300, 1331, away_pre=1608, away_post=1601))
    out, fills = of.fill_missing_elo(games)
    row = out.set_index("game_id").loc[3]
    assert (row["home_pregame_elo"], row["away_pregame_elo"]) == (1725, 1601)
    assert sorted(zip(fills["team"], fills["elo"], fills["source_game_id"])) == [("NDSU", 1601, 4), ("NM", 1725, 2)]
    assert set(fills["game_id"]) == {3}


def test_a_later_game_is_never_the_source():
    """STAGED BREAK (a), cfdb-wtc-R-2601: merge_asof `direction="nearest"` reads the Week 15 game
    (postgame 9999, one week AFTER) and THIS test goes RED. With only a later game, the blank stays."""
    games = _frame(_game(1, 2026, 10, "A", "X", 1500, 1510),
                   _game(2, 2026, 12, "A", "Y", np.nan, 1530),
                   _game(3, 2026, 13, "A", "Z", 1530, 9999))
    value, _ = _filled(games, 2)
    assert value == 1510
    only_later = _frame(_game(2, 2026, 12, "A", "Y", np.nan, 1530), _game(3, 2026, 12 + 1, "A", "Z", 1530, 9999))
    value, fills = _filled(only_later, 2)
    assert np.isnan(value) and fills.empty


def test_last_season_is_never_the_source():
    """STAGED BREAK (b), cfdb-wtc-R-2601: dropping `season` from merge_asof's `by` lets 2025's final
    postgame (2400) fill a 2026 Week 1 blank, and THIS test goes RED. CFBD regresses between
    seasons, so last season's number is the wrong one."""
    games = _frame(_game(1, 2025, 15, "A", "X", 2380, 2400),
                   _game(2, 2026, 1, "A", "Y", np.nan, None, played=False))
    value, fills = _filled(games, 2)
    assert np.isnan(value) and fills.empty


def test_an_fcs_game_is_never_the_source():
    """STAGED BREAK (c), cfdb-wtc-R-2601: removing the FBS-vs-FBS filter from `_elo_chain` lets the
    Week 11 FCS game's separate figure (1094) fill the blank, and THIS test goes RED. The chain
    skips it: the right source is the Week 10 FBS game (1268)."""
    games = _frame(_game(1, 2026, 10, "A", "X", 1269, 1268),
                   _game(2, 2026, 11, "A", "FCS U", 1094, 1094, away_pre=np.nan, away_post=np.nan, away_cls="fcs"),
                   _game(3, 2026, 12, "A", "Y", np.nan, None, played=False))
    value, fills = _filled(games, 3)
    assert value == 1268 and list(fills["source_game_id"]) == [1]
    fcs_only = _frame(games.iloc[1].to_dict(), games.iloc[2].to_dict())
    value, fills = _filled(fcs_only, 3)
    assert np.isnan(value) and fills.empty


def test_a_published_elo_is_never_overwritten():
    """STAGED BREAK (d), cfdb-wtc-R-2601: filling every FBS row instead of only the blank ones
    replaces CFBD's 1555 with the chain's 1510, and THIS test goes RED. The fill report is empty."""
    games = _frame(_game(1, 2026, 10, "A", "X", 1500, 1510),
                   _game(2, 2026, 12, "A", "Y", 1555, None, played=False))
    value, fills = _filled(games, 2)
    assert value == 1555 and fills.empty


def test_a_blank_on_a_game_against_an_fcs_team_is_left_alone():
    """Not on the chain, not a target the model scores — so not ours to invent."""
    games = _frame(_game(1, 2026, 10, "A", "X", 1500, 1510),
                   _game(2, 2026, 12, "A", "FCS U", np.nan, None, away_pre=np.nan, played=False, away_cls="fcs"))
    value, fills = _filled(games, 2)
    assert np.isnan(value) and fills.empty


def test_a_frame_without_postgame_elo_is_returned_unchanged():
    """Older callers and fixtures carry pregame Elo only; a blank there stays blank for refuse_nulls."""
    games = _frame(_game(1, 2026, 10, "A", "X", 1500, 1510), _game(2, 2026, 12, "A", "Y", np.nan, None, played=False))
    games = games.drop(columns=["home_postgame_elo", "away_postgame_elo"])
    out, fills = of.fill_missing_elo(games)
    assert out["home_pregame_elo"].isna().sum() == 1 and fills.empty
