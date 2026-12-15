from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from openpyxl import load_workbook

from utils.calculations import comeback_table, gameweek_leaderboard, longest_winning_streaks, simulate_season
from utils.data_loader import _build_podium_table, load_dashboard_data
from views import common, comparison, cumulative, gameweek, notable, overview
from views.records import _gameweek_records


def test_comeback_table_computes_points_recovered():
    scores = pd.DataFrame([
        {"manager": "A", "gameweek": 1, "cumulative_points": 60},
        {"manager": "B", "gameweek": 1, "cumulative_points": 40},
        {"manager": "A", "gameweek": 2, "cumulative_points": 100},
        {"manager": "B", "gameweek": 2, "cumulative_points": 110},
    ])

    result = comeback_table(scores).set_index("manager")

    assert not result.isna().any().any()
    assert result.loc["B", "initial_deficit"] == 20
    assert result.loc["B", "latest_deficit"] == 0
    assert result.loc["B", "points_recovered"] == 20
    assert result.loc["A", "points_recovered"] == -10
    assert result.loc["B", "previous_deficit"] == 20
    assert result.loc["B", "total_recovered"] == 20


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("path", [ROOT / "FPL Points.xlsx", ROOT / "data" / "FPL Points.xlsx"])
def test_points_workbook_has_sort_filters_and_cached_totals(path):
    workbook = load_workbook(path)
    sheet = workbook.active
    assert sheet["A1"].value == "Manager"
    assert sheet.auto_filter.ref == f"A1:AN{sheet.max_row}"
    assert sheet["AN2"].data_type == "f"
    cached = load_workbook(path, data_only=True)
    assert isinstance(cached.active["AN2"].value, (int, float))


def test_manager_options_follow_current_total_points(monkeypatch):
    data = SimpleNamespace(stats=pd.DataFrame([
        {"manager": "Z", "total_points": 100},
        {"manager": "B", "total_points": 120},
        {"manager": "A", "total_points": 120},
    ]))
    monkeypatch.setattr(common.st, "radio", lambda *args, **kwargs: "Choose managers")
    captured = {}
    def select(label, options, default, key):
        captured.update(options=options, default=default)
        return default
    monkeypatch.setattr(common.st, "multiselect", select)

    assert common.manager_filter(data, "test") == ["A", "B"]
    assert captured == {"options": ["A", "B", "Z"], "default": ["A", "B"]}
    data.stats.loc[data.stats["manager"] == "Z", "total_points"] = 130
    assert common.ranked_managers(data) == ["Z", "A", "B"]


def test_notable_page_shows_total_above_average_weeks(monkeypatch):
    scores = pd.DataFrame([
        {"manager": manager, "gameweek": week, "podium_points": points,
         "league_position": 1 if manager == "A" else 2, "cumulative_points": points}
        for week, a, b in [(1, 60, 40), (2, 40, 60), (3, 70, 30)]
        for manager, points in [("A", a), ("B", b)]
    ])
    stats = pd.DataFrame([
        {"manager": "A", "total_points": 170, "gameweek_wins": 2, "appearances": 2, "above_average_weeks": 2},
        {"manager": "B", "total_points": 130, "gameweek_wins": 1, "appearances": 1, "above_average_weeks": 1},
    ])
    data = SimpleNamespace(scores=scores, stats=stats, managers=["B", "A"], completed_gameweeks=[1, 2, 3])
    cards = []

    class CardsRendered(Exception):
        pass

    def capture(items):
        cards.extend(items)
        raise CardsRendered

    monkeypatch.setattr(notable, "heading", lambda *args: None)
    monkeypatch.setattr(notable.st, "selectbox", lambda label, options, **kwargs: options[0])
    monkeypatch.setattr(notable, "metric_cards", capture)
    with pytest.raises(CardsRendered):
        notable.render(data)
    assert ("Above-average Gameweeks", "2", "total weeks") in cards


def test_title_race_chart_shows_weekly_adjusted_points(monkeypatch):
    scores = pd.DataFrame([
        {"manager": "A", "gameweek": 1, "adjusted_gw_points": 30, "cumulative_points": 30},
        {"manager": "A", "gameweek": 2, "adjusted_gw_points": 45, "cumulative_points": 75},
        {"manager": "B", "gameweek": 1, "adjusted_gw_points": 35, "cumulative_points": 35},
        {"manager": "B", "gameweek": 2, "adjusted_gw_points": 50, "cumulative_points": 85},
    ])

    class Column:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class ChartRendered(Exception):
        pass

    figures = []
    def capture(fig):
        figures.append(fig)
        raise ChartRendered

    monkeypatch.setattr(cumulative, "heading", lambda *args: None)
    monkeypatch.setattr(cumulative, "manager_filter", lambda *args: ["A"])
    monkeypatch.setattr(cumulative.st, "columns", lambda *args: (Column(), Column()))
    monkeypatch.setattr(cumulative, "render_chart", capture)
    with pytest.raises(ChartRendered):
        cumulative.render(SimpleNamespace(scores=scores))
    assert list(figures[0].data[0].y) == [30, 45]
    assert figures[0].data[0].name == "A"


@pytest.mark.parametrize(("points", "expected"), [
    ([90, 110], "14.1%"),
    ([0, 0], "—"),
    ([100, float("nan")], "—"),
    ([100], "—"),
])
def test_gameweek_centre_shows_selected_week_cv(monkeypatch, points, expected):
    scores = pd.DataFrame([
        {"manager": f"Manager {index}", "gameweek": week, "podium_points": value}
        for week, values in [(1, [10, 10]), (2, points)]
        for index, value in enumerate(values)
    ])
    cards = []

    class CardsRendered(Exception):
        pass

    def capture_cards(items):
        cards.extend(items)
        raise CardsRendered

    monkeypatch.setattr(gameweek, "heading", lambda *args: None)
    monkeypatch.setattr(gameweek, "selected_week", lambda *args: 2)
    monkeypatch.setattr(gameweek, "metric_cards", capture_cards)
    with pytest.raises(CardsRendered):
        gameweek.render(SimpleNamespace(scores=scores))

    assert ("Coefficient of variation", expected, None) in cards


def test_gameweek_records_use_weekly_means_and_lowest_relative_spread():
    scores = pd.DataFrame([
        {"gameweek": week, "podium_points": points}
        for week, points_list in [
            (1, [80, 40]), (2, [90, 70]), (3, [20, 20]), (4, [90, 70]), (5, [80, 40])
        ]
        for points in points_list
    ])

    assert _gameweek_records(scores) == (
        "GW2, GW4 - 80.0 points average",
        "GW3 - 20.0 points average",
        "GW3 - 0.0% CV",
        "GW1, GW5 - 47.1% CV",
    )


def test_gameweek_records_exclude_incomplete_and_undefined_cv():
    scores = pd.DataFrame([
        {"gameweek": 1, "podium_points": 100},
        {"gameweek": 1, "podium_points": float("nan")},
        {"gameweek": 2, "podium_points": 0},
        {"gameweek": 2, "podium_points": 0},
    ])

    assert _gameweek_records(scores) == (
        "GW2 - 0.0 points average",
        "GW2 - 0.0 points average",
        "—",
        "—",
    )


def test_most_competitive_gameweek_uses_relative_not_absolute_spread():
    scores = pd.DataFrame([
        {"gameweek": 1, "podium_points": 40},
        {"gameweek": 1, "podium_points": 60},
        {"gameweek": 2, "podium_points": 90},
        {"gameweek": 2, "podium_points": 110},
    ])

    assert _gameweek_records(scores)[2] == "GW2 - 14.1% CV"
    assert _gameweek_records(scores)[3] == "GW1 - 28.3% CV"


def test_supplied_workbooks_load_and_reconcile():
    data = load_dashboard_data(ROOT / "data" / "FPL Points.xlsx", ROOT / "data" / "FPL Chips.xlsx")

    assert len(data.managers) == 14
    assert data.completed_gameweeks == list(range(1, 10))
    assert not data.validation
    utibe_gw7 = data.scores.query("manager == 'Utibe' and gameweek == 7").iloc[0]
    assert utibe_gw7["adjusted_gw_points"] == 73
    assert utibe_gw7["podium_points"] + utibe_gw7["chip_bonus"] == 73
    assert data.scores["gameweek"].max() == 9
    assert data.scores.groupby("manager")["adjusted_gw_points"].sum().max() == 606


def test_tied_first_receives_full_win_and_points():
    scores = pd.DataFrame([
        {"manager": "A", "gameweek": 1, "podium_points": 80},
        {"manager": "B", "gameweek": 1, "podium_points": 80},
        {"manager": "C", "gameweek": 1, "podium_points": 70},
        {"manager": "D", "gameweek": 1, "podium_points": 60},
    ])
    podium = _build_podium_table(scores, ["A", "B", "C", "D"]).set_index("manager")

    for manager in ["A", "B"]:
        assert podium.loc[manager, ["podium_points", "wins", "seconds", "thirds", "appearances"]].tolist() == [3, 1, 0, 0, 1]
    assert podium.loc["C", "podium_points"] == 1
    assert podium.loc["C", "thirds"] == 1
    assert podium.loc["D", "appearances"] == 0


@pytest.mark.parametrize(("points", "expected"), [
    ([100, 90, 90, 80], [(3, 1, 0, 0, 1), (2, 0, 1, 0, 1), (2, 0, 1, 0, 1), (0, 0, 0, 0, 0)]),
    ([100, 90, 80, 80], [(3, 1, 0, 0, 1), (2, 0, 1, 0, 1), (1, 0, 0, 1, 1), (1, 0, 0, 1, 1)]),
    ([100, 100, 100, 100], [(3, 1, 0, 0, 1)] * 4),
])
def test_tied_podium_finishes_get_full_credit(points, expected):
    managers = ["A", "B", "C", "D"]
    scores = pd.DataFrame([
        {"manager": manager, "gameweek": 1, "podium_points": points_value}
        for manager, points_value in zip(managers, points)
    ])
    podium = _build_podium_table(scores, managers).set_index("manager")

    for manager, values in zip(managers, expected):
        assert tuple(podium.loc[manager, ["podium_points", "wins", "seconds", "thirds", "appearances"]]) == values


def test_winning_streaks_break_on_non_wins():
    scores = pd.DataFrame([
        {"manager": "A", "gameweek": 1, "podium_points": 90},
        {"manager": "A", "gameweek": 2, "podium_points": 80},
        {"manager": "A", "gameweek": 3, "podium_points": 95},
        {"manager": "B", "gameweek": 1, "podium_points": 70},
        {"manager": "B", "gameweek": 2, "podium_points": 85},
        {"manager": "B", "gameweek": 3, "podium_points": 70},
    ])
    streaks = longest_winning_streaks(scores).set_index("manager")

    assert streaks.loc["A", "longest_winning_streak"] == 1
    assert streaks.loc["B", "longest_winning_streak"] == 1


def test_simulation_has_probabilities_summing_to_one():
    scores = pd.DataFrame([
        {"manager": manager, "gameweek": week, "adjusted_gw_points": points, "cumulative_points": points * week}
        for manager, base in [("A", 60), ("B", 55)]
        for week, points in [(1, base), (2, base + 2)]
    ])
    result = simulate_season(scores, simulations=500, seed=7)

    assert abs(result["title_probability"].sum() - 100) < 1e-9
    assert (result["top_three_probability"] == 100).all()


def test_simulated_tied_title_is_shared():
    scores = pd.DataFrame([
        {"manager": manager, "gameweek": 38, "adjusted_gw_points": 50, "cumulative_points": 100}
        for manager in ["A", "B"]
    ])
    result = simulate_season(scores, simulations=20, seed=3).set_index("manager")

    assert result.loc["A", "title_probability"] == 50
    assert result.loc["B", "title_probability"] == 50


def _load_with_chips(tmp_path, monkeypatch, points, chips):
    points_path = tmp_path / "points.xlsx"
    chips_path = tmp_path / "chips.xlsx"
    points_path.touch()
    chips_path.touch()
    monkeypatch.setattr(pd, "read_excel", lambda path, engine=None: points if "points.xlsx" in str(path) else chips)
    return load_dashboard_data(points_path, chips_path)


def _chip_frame(**overrides):
    base = {
        "Manager": ["A", "B"],
        "Triple Cap 1 Used": ["N/A", "N/A"],
        "Triple Cap GW Actual Points": ["N/A", "N/A"],
        "Bench Boost 1 Used": ["N/A", "N/A"],
        "Bench Boost 1 Points": ["N/A", "N/A"],
        "Triple Cap 2 Used": ["N/A", "N/A"],
        "Triple Cap 2 Points": ["N/A", "N/A"],
        "Bench Boost 2 Used": ["N/A", "N/A"],
        "Bench Boost 2 Points": ["N/A", "N/A"],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def test_chip_points_are_extra_points_excluded_from_podium(tmp_path, monkeypatch):
    points = pd.DataFrame({"Manager": ["A", "B"], "GW 1": [75, 60], "GW 2": [70, 50], "Total": [145, 110]})
    chips = _chip_frame(**{
        "Triple Cap 1 Used": ["GW1", "N/A"], "Triple Cap GW Actual Points": [25, "N/A"],
        "Bench Boost 1 Used": ["GW2", "N/A"], "Bench Boost 1 Points": [8, "N/A"],
    })

    data = _load_with_chips(tmp_path, monkeypatch, points, chips)

    assert not data.validation
    gw1 = data.scores.query("manager == 'A' and gameweek == 1").iloc[0]
    assert (gw1["podium_points"], gw1["chip_bonus"], gw1["adjusted_gw_points"]) == (50, 25, 75)
    gw2 = data.scores.query("manager == 'A' and gameweek == 2").iloc[0]
    assert (gw2["podium_points"], gw2["chip_bonus"], gw2["adjusted_gw_points"]) == (62, 8, 70)
    assert data.scores.query("manager == 'A'")["cumulative_points"].max() == 145


def test_notable_weekly_chart_uses_selected_manager_and_podium_ranks(tmp_path, monkeypatch):
    points = pd.DataFrame({
        "Manager": ["A", "B"], "GW 1": [75, 60], "GW 2": [60, 60], "GW 3": [55, 70],
        "Total": [190, 190],
    })
    chips = _chip_frame(**{
        "Triple Cap 1 Used": ["GW1", "N/A"], "Triple Cap GW Actual Points": [25, "N/A"],
        "Bench Boost 1 Used": ["GW3", "N/A"], "Bench Boost 1 Points": ["N/A", "N/A"],
    })
    data = _load_with_chips(tmp_path, monkeypatch, points, chips)
    events = []
    monkeypatch.setattr(notable, "heading", lambda *args: None)
    monkeypatch.setattr(notable, "metric_cards", lambda *args: None)
    monkeypatch.setattr(notable, "render_chart", lambda fig, *args: events.append(("chart", fig)))
    monkeypatch.setattr(notable.st, "selectbox", lambda *args, **kwargs: "A")
    monkeypatch.setattr(notable.st, "markdown", lambda text, **kwargs: events.append(("heading", text)))
    monkeypatch.setattr(notable.st, "dataframe", lambda frame, **kwargs: events.append(("table", frame)))
    monkeypatch.setattr(notable.st, "caption", lambda *args: None)
    monkeypatch.setattr(notable.st, "success", lambda *args: None)

    notable.render(data)

    assert [event[0] for event in events[:6]] == ["chart", "heading", "chart", "heading", "chart", "heading"]
    assert events[3][1] == "#### Cumulative league position"
    assert events[5][1] == "#### Every manager's highlights"
    fig = events[2][1]
    assert len(fig.data) == 1
    assert list(fig.data[0].x) == [1, 2, 3]
    assert list(fig.data[0].y) == [2, 1, None]
    assert list(fig.data[0].customdata) == ["2nd", "1st", None]
    assert list(fig.layout.yaxis.range) == [2.5, 0.5]
    cumulative_fig = events[4][1]
    assert list(cumulative_fig.data[0].x) == [1, 2, 3]
    assert list(cumulative_fig.data[0].y) == [1, 1, 1]
    assert list(cumulative_fig.data[0].customdata) == ["1st", "1st", "1st"]
    assert list(cumulative_fig.layout.yaxis.range) == [2.5, 0.5]


@pytest.mark.parametrize(("position", "expected"), [
    (1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"),
    (11, "11th"), (12, "12th"), (13, "13th"),
    (21, "21st"), (22, "22nd"), (23, "23rd"), (111, "111th"),
])
def test_gameweek_position_ordinal_suffix(position, expected):
    assert notable._ordinal(position) == expected


@pytest.mark.parametrize("view", [overview, comparison])
def test_standings_tables_show_chip_inclusive_average(tmp_path, monkeypatch, view):
    points = pd.DataFrame({"Manager": ["A", "B"], "GW 1": [75, 60], "GW 2": [70, 50], "Total": [145, 110]})
    chips = _chip_frame(**{
        "Triple Cap 1 Used": ["GW1", "N/A"], "Triple Cap GW Actual Points": [25, "N/A"],
        "Bench Boost 1 Used": ["GW2", "N/A"], "Bench Boost 1 Points": [8, "N/A"],
    })
    data = _load_with_chips(tmp_path, monkeypatch, points, chips)
    assert data.stats.set_index("manager").loc["A", "average_points"] == 56

    class TableRendered(Exception):
        pass

    class Column:
        def markdown(self, *args, **kwargs):
            pass

    tables = []
    def capture(table, **kwargs):
        tables.append(table.data if isinstance(table, pd.io.formats.style.Styler) else table)
        raise TableRendered

    monkeypatch.setattr(view, "heading", lambda *args: None)
    monkeypatch.setattr(view.st, "dataframe", capture)
    if view is overview:
        monkeypatch.setattr(view, "metric_cards", lambda *args: None)
        monkeypatch.setattr(view.st, "columns", lambda *args: [Column(), Column(), Column()])
    else:
        monkeypatch.setattr(view.st, "multiselect", lambda *args, **kwargs: ["A", "B"])
    with pytest.raises(TableRendered):
        view.render(data)
    column = "Average points" if view is overview else "Average"
    result = tables[0].set_index("Manager")
    assert result.loc["A", column] == 72.5
    assert result.loc["B", column] == 55


def test_missing_chip_points_are_flagged(tmp_path, monkeypatch):
    points = pd.DataFrame({"Manager": ["A", "B"], "GW 1": [50, 60], "Total": [50, 60]})
    chips = _chip_frame(**{"Bench Boost 1 Used": ["GW1", "N/A"], "Bench Boost 1 Points": ["N/A", "N/A"]})

    data = _load_with_chips(tmp_path, monkeypatch, points, chips)

    assert any("missing its extra chip points" in notice for notice in data.validation)
    unresolved = data.scores.query("manager == 'A' and gameweek == 1").iloc[0]
    assert pd.isna(unresolved["podium_points"])
    assert unresolved["adjusted_gw_points"] == 50
    assert data.stats.set_index("manager").loc["A", "adjusted_average_points"] == 50

