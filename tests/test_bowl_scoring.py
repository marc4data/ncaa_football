"""Bowl and playoff games are scored as the week AFTER the regular season (2026-12-10).

CFBD numbers the whole postseason as week 1. Every feature is point-in-time on `week`, so a bowl
labelled week 1 sees no in-season game at all — a silent wrong answer rather than a crash. These
tests pin the relabel, and pin that the point-in-time rule then sees the whole regular season.
"""
import pandas as pd

from modeling import own_features as of
from modeling import weekly


def _game(gid, season, week, start, home="A", away="B", points=(21, 14)):
    return {"game_id": gid, "season": season, "week": week, "start_date": pd.Timestamp(start, tz="UTC"),
            "home_team": home, "away_team": away, "home_points": points[0], "away_points": points[1]}


REGULAR = pd.DataFrame([
    _game(1, 2026, 14, "2026-11-28"),
    _game(2, 2026, 15, "2026-12-05"),          # conference championship
    _game(3, 2025, 15, "2025-12-06"),          # last season: must not set this season's label
])
BOWLS = pd.DataFrame([
    _game(10, 2026, 1, "2026-12-19", points=(None, None)),
    _game(11, 2026, 1, "2027-01-01", points=(None, None)),
    _game(12, 2025, 1, "2025-12-20", points=(None, None)),   # another season: never appended
])


def test_bowls_are_labelled_the_week_after_the_last_regular_week():
    out = weekly.postseason_as_next_week(REGULAR, BOWLS, 2026)
    bowls = out[out["season_type"] == "postseason"]
    assert sorted(bowls["game_id"]) == [10, 11]
    assert set(bowls["week"]) == {16}, "a bowl labelled week 1 would see no in-season games"
    assert set(bowls["cfbd_week"]) == {1}, "the export must still say what CFBD calls the game"
    assert set(out.loc[out["season_type"] == "regular", "game_id"]) == {1, 2, 3}


def test_a_bowl_sees_the_whole_regular_season_and_nothing_after_its_kickoff():
    """The consequence, through the real point-in-time rule rather than the label alone."""
    games = weekly.postseason_as_next_week(REGULAR, BOWLS, 2026)
    prior = of.inputs_before({"games": games}, 2026, 16)["games"]
    assert set(prior["game_id"]) == {1, 2}


def test_the_postseason_query_differs_from_the_regular_one_only_in_season_type():
    assert weekly.POSTSEASON_GAMES_SQL == of.QUERIES["games"].replace("'regular'", "'postseason'")
    assert "'regular'" not in weekly.POSTSEASON_GAMES_SQL


def test_the_postseason_export_has_its_own_filename():
    assert weekly.output_name(2026, 1, "postseason") == "cfdb_wtc_c1_own_2026_postseason.csv"
    assert weekly.output_name(2026, 14) == "cfdb_wtc_c1_own_2026_week14.csv"


def test_season_type_survives_coerce():
    """`coerce` makes every non-text column numeric; `season_type` is text and must stay so."""
    games = weekly.postseason_as_next_week(REGULAR, BOWLS, 2026)
    out = of.coerce({"games": games})["games"]
    assert set(out["season_type"]) == {"regular", "postseason"}
