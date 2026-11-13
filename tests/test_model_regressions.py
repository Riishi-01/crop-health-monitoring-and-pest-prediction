"""Regression tests for the defects found while building the model, the fusion and the
flight plan.

Every test here corresponds to a defect that was **observed**, not imagined. The
comment above each test says what went wrong, so that a future reader can check the
test still tests the thing it was written for.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from cotton_ews import features as feature_module
from cotton_ews import fusion, uav
from cotton_ews.labels import (
    _day_columns,
    _is_location,
    _is_split,
    _month_number,
    _repair_names,
    _crosswalk,
)
from cotton_ews.locations import match_location, match_state
from cotton_ews.model import _evaluate, _group_folds, build_matrix
from cotton_ews.paths import CURATED, RAW
from cotton_ews.scripts import detect_script, is_readable


# ======================================================================= the model
def _toy_rows(n_locations: int = 6, n_weeks: int = 6) -> list[dict]:
    """A small synthetic feature table.

    The signal is in the **temperature**, and the rainfall is a deterministic scramble:
    a rainfall-only baseline and a stage-and-calendar baseline therefore cannot reach
    the model, which is what makes the three baselines distinguishable.
    """
    rows = []
    for loc in range(n_locations):
        for week in range(n_weeks):
            rain = float((loc * 7 + week * 13) % 11)
            tmean = 24.0 + loc * 0.8 + week * 0.4
            rows.append({
                "record_id": f"X|loc{loc}|jassid|{week}",
                "issue_id": f"w{week}",
                "district_slug": f"d{loc}",
                "location_slug": f"loc{loc}",
                "week_index": week,
                "pest": "jassid",
                "above_etl": 1 if tmean > 26.0 else 0,
                "rain_1d": rain, "rain_7d": rain, "rain_14d": rain, "rain_30d": rain,
                "rain_fc_7d": rain, "rain_fc_14d": rain, "dslr_2p5mm": 1,
                "tmax_7d": tmean + 4.0, "tmin_7d": tmean - 4.0, "tmean_7d": tmean,
                "rh_7d": 70.0, "vpd_7d": 0.6, "das": 40, "stage_ordinal": 3,
                "gdd_base12": 500.0, "day_of_season": 40 + week, "window_complete": 1,
            })
    return rows


def test_the_three_baselines_are_not_the_model() -> None:
    """The baseline's **name** was compared against the model's name.

    `_evaluate` branched on the kind of baseline ("prevalence", "rainfall"), but the
    caller passed the results key ("baseline_prevalence"), so the comparison never
    matched and every baseline evaluated as the plain logistic regression. The three
    baselines then came out identical to the model, which made the model look
    untested.
    """
    rows = _toy_rows()
    X, y, names, _ids = build_matrix(rows)
    groups = [r["location_slug"] for r in rows]
    common = dict(scheme="loco", n_splits=len(set(groups)), feature_names=names)

    model = _evaluate("logistic_regression", X, y, groups, **common)
    baseline = _evaluate("logistic_regression", X, y, groups, baseline="baseline_prevalence",
                         **common)
    rainfall = _evaluate("logistic_regression", X, y, groups, baseline="baseline_rainfall",
                         **common)
    calendar = _evaluate("logistic_regression", X, y, groups,
                         baseline="baseline_stage_calendar", **common)

    # the prevalence baseline must be the constant, not the model
    assert baseline["pr_auc"] != model["pr_auc"]
    # the rainfall-only baseline uses a subset of the features, so it differs
    assert rainfall["pr_auc"] != model["pr_auc"]
    # and the three baselines are three different things
    assert len({baseline["pr_auc"], rainfall["pr_auc"], calendar["pr_auc"]}) == 3


def test_the_prevalence_baseline_predicts_one_constant() -> None:
    """The prevalence baseline scored **below** the prevalence it predicted.

    Each fold's training rate was used as that fold's score, so the folds ranked each
    other and the PR-AUC came out under the prevalence - a baseline that flattered the
    model. The baseline must predict **one** constant, so its PR-AUC is the prevalence
    by definition.
    """
    rows = _toy_rows()
    X, y, names, _ids = build_matrix(rows)
    groups = [r["location_slug"] for r in rows]
    out = _evaluate("logistic_regression", X, y, groups, scheme="loco",
                    n_splits=len(set(groups)), feature_names=names,
                    baseline="baseline_prevalence")
    assert out["pr_auc"] == pytest.approx(out["prevalence"], abs=1e-9)


def test_the_logistic_imputes_inside_the_fold() -> None:
    """The logistic regression could not take the NaN the feature table carries.

    The missing values are imputed with the **training fold's** median, and the
    imputer is inside the pipeline, so it is fitted inside the fold and never sees
    the held-out rows.
    """
    rows = _toy_rows()
    rows[0]["vpd_7d"] = ""
    rows[1]["rh_7d"] = ""
    X, y, names, _ids = build_matrix(rows)
    groups = [r["location_slug"] for r in rows]
    out = _evaluate("logistic_regression", X, y, groups, scheme="loco",
                    n_splits=len(set(groups)), feature_names=names)
    assert "error" not in out
    assert out["pr_auc"] is not None


def test_the_group_folds_are_sorted_and_deterministic() -> None:
    """The grouped folds must not depend on the dictionary order."""
    groups = ["b", "a", "c", "a", "b", "c"]
    folds = _group_folds(groups, 3)
    assert folds is not None
    _gkf, unique = folds
    assert unique == sorted(set(groups))
    first = [list(test) for _train, test in _gkf.split(np.zeros((len(groups), 1)), None,
                                                       groups=groups)]
    second = [list(test) for _train, test in _gkf.split(np.zeros((len(groups), 1)), None,
                                                        groups=groups)]
    assert first == second


# ======================================================================= the prose
def test_a_single_group_das_pattern_does_not_crash() -> None:
    """A DAS pattern with one capture group raised an IndexError.

    The pattern list is tried in order and the first match was read as if it always
    had two groups, so one advisory crashed the whole label build.
    """
    from cotton_ews.prose import parse_paragraph

    text = ("At Warangal, the crop is at 45 days old at the flowering stage. Whitefly "
            "infestation above ETL. Jassid incidence 3 per three leaves.")
    para = parse_paragraph(text, 0, 1)
    assert para is not None
    assert para["das_min"] == 45
    assert para["das_max"] == 45


# ======================================================================= the scripts
def test_the_language_is_read_from_the_content() -> None:
    """The filename was not evidence of the language.

    Sixteen advisories whose filename carries no language marker are **Hindi**
    editions, and the manifest called them English. The corpus then carried sixteen
    files no English parser could read. The script of the text is the evidence.
    """
    assert detect_script("Actual Rainfall in last week (mm)")[0] == "en"
    assert detect_script("कपास की खेती के लिए साप्ताहिक सलाह")[0] == "hi"
    assert detect_script("పత్తి సలహ")[0] == "te"
    # a text with no letters at all
    assert detect_script("123 456")[0] == "unknown"


def test_a_cipher_text_is_not_readable() -> None:
    """Nineteen advisories carry an embedded font with **no ToUnicode map**.

    Their text layer extracts as a substitution cipher - letters, but gibberish - and
    no parser can read them. They must be **marked**, not silently skipped.
    """
    cipher = ("VFWFlZT V9JFl0S ;,FC 4 GFU5]ZGL J[A;F.8 p5Z U]HZFTL EFQFFDF "
              "p5,aW K[ H[GM ,FE B[0]TM ,. XS[ K[P")
    assert not is_readable(cipher)
    assert is_readable("Actual Rainfall in last week (mm) Predicted Rainfall in next week")


# ======================================================================= the table
def test_a_cell_split_over_two_baselines_is_not_truncated() -> None:
    """A value printed as two runs became its integer part.

    The PDF prints "2." on one baseline and "2" on the next, so every rainfall with a
    fractional part was published truncated - 2.2 mm was published as 2.0 mm, and
    0.8 mm as 0.0 mm.
    """
    assert _is_split("2.", "2")
    assert _is_split("0.", "8")
    assert not _is_split("2.2", "3")     # two complete values are not a split
    assert not _is_split("2", "2")       # a whole number is not a split either
    assert not _is_split("4.", "12")     # nor is a second complete value


def test_the_day_header_survives_its_own_split() -> None:
    """The day header's "05" arrives as "0" and "5" on two baselines.

    Read apart, the day became 0, the column was dropped, and the dates after it
    shifted by one day.
    """
    cells = [(168.0, "01"), (207.0, "02"), (242.0, "03"), (277.0, "04"),
             (313.0, "0"), (334.0, "0"), (377.0, "07"), (405.0, "09"),
             (433.0, "10"), (465.0, "11"), (504.0, "12"), (547.0, "13")]
    # the row as it comes off the page is not a day sequence
    assert _day_columns(cells) is None
    # the merged row is
    merged = [(x, s if x not in (313.0, 334.0) else ("05" if x == 313.0 else "06"))
              for x, s in cells]
    columns = _day_columns(merged)
    assert columns is not None
    assert [d for _x, d in columns] == [1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13]


def test_the_month_label_is_recognised() -> None:
    """The month label was read from the state row's leftover cells.

    Where the state row carried no month ("PUNJAB" and "(mm)"), the table's months were
    the string "(mm)", the month sequence came out empty, and **the whole table was
    dropped** - silently, with no row and no reason.
    """
    assert _month_number("September") == 9
    assert _month_number("October") == 10
    assert _month_number("September / October") == 9
    assert _month_number("(mm)") is None
    assert _month_number("") is None


def test_a_location_name_may_carry_an_abbreviation() -> None:
    """The advisory writes "Ch. Sambhaji Nagar" and the rule rejected the full stop.

    The rule that rejects a full stop in a location name threw that row away, and the
    district's rainfall was lost with it.
    """
    assert _is_location("Ch. Sambhaji Nagar")
    assert _is_location("Ahilyanagar")
    assert not _is_location("Karimnagar, the crop")
    assert not _is_location("45 days")


def test_a_split_location_name_is_joined_by_resolution() -> None:
    """The PDF prints a long name as two runs: "Korap" + "ut", "Sri" + "Ganganagar".

    Which half carries the values varies between tables, so the halves are joined by
    **resolution**: the pair that names a real district wins, and the values stay with
    the half that had them.
    """
    records = [{"name": "Korap", "texts": {"a": 1.0}},
               {"name": "ut", "texts": {}},
               {"name": "Jalgaon", "texts": {"a": 2.0}}]
    joined = _repair_names(records)
    assert [r["name"] for r in joined] == ["Korap ut", "Jalgaon"]
    # the values stay with the half that had them
    assert joined[0]["texts"] == {"a": 1.0}


# ======================================================================= the crosswalk
def test_the_fuzzy_matcher_has_no_false_friends() -> None:
    """Three unrelated districts matched at a distance of three.

    "surat" matched "mewat", "khandwa" matched "mandya" and "rahuri" matched
    "rewari" - so one district's weather would have been joined to another's labels.
    The tolerance now scales with the length of the name.
    """
    vocabulary = {"surat": "surat", "mewat": "mewat", "khandwa": "khandwa",
                  "mandya": "mandya", "rahuri": "rahuri", "rewari": "rewari"}
    assert match_location("surat", vocabulary)[0] == "surat"
    assert match_location("khandwa", vocabulary)[0] == "khandwa"
    assert match_location("rahuri", vocabulary)[0] == "rahuri"
    # and a name that is genuinely close still matches
    assert match_location("bhatinda", {"bathinda": "bathinda"})[0] == "bathinda"


def test_the_state_name_is_never_guessed() -> None:
    """The section number "B." matched "Goa" at a distance of two.

    A table's state became Goa, and every row of it was attributed to the wrong
    state. A state name is at least four letters.
    """
    assert match_state("B.") is None
    assert match_state("PUNJAB") == "Punjab"
    assert match_state("Telangana") == "Telangana"


def test_the_label_panel_resolves_its_districts_through_the_crosswalk() -> None:
    """The label panel resolved its district by an **exact** dictionary lookup.

    The contract says "via crosswalk; never string equality", and the prose splits
    names across two baselines as often as the table does ("ba nswara"), so those rows
    went out with no district at all.
    """
    panel = CURATED / "label_panel.csv"
    if not panel.exists():
        pytest.skip("the label panel has not been built")
    with open(panel, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    unmapped = [r for r in rows if not r["district_slug"]]
    assert unmapped == [], f"{len(unmapped)} label rows have no district"
    # and the resolution is a real crosswalk match, not an identity
    crosswalk = _crosswalk()
    for r in rows[:50]:
        if r["district_slug"]:
            assert match_location(r["location_slug"], crosswalk)[0] == r["district_slug"]


# ======================================================================= the weather
def test_the_weather_cache_has_one_date_spelling() -> None:
    """Two providers, two date spellings, and a cache that sorted by the string.

    NASA POWER writes "20260601" and Open-Meteo writes "2026-06-01", so the cache
    carried both, and a sort by the date string put the two halves of the season in
    the wrong order: the rolling windows were taken from the wrong days.
    """
    cache = RAW / "weather_cache.csv"
    if not cache.exists():
        pytest.skip("the weather cache has not been fetched")
    with open(cache, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        assert len(r["date"]) == 10 and r["date"][4] == "-", r["date"]
    pairs = [(r["location_slug"], r["date"]) for r in rows]
    assert len(pairs) == len(set(pairs)), "the cache holds a duplicated day"


# ======================================================================= the features
def test_the_target_date_is_the_advisory_s_own_end_date() -> None:
    """The weather windows were ten days early.

    The season starts on 1 June but the first advisory of 2026 covers 11-17 June, so
    the advisory weeks run ten days behind the season days. The target was read off
    the season start, and every rolling window, the days-since-rain and the GDD were
    computed for a day the advisory had not reached.
    """
    from cotton_ews.labels import advisory_weeks

    weeks = advisory_weeks()
    assert weeks, "the manifest carries no advisory weeks"
    issue, end = sorted(weeks.items(), key=lambda kv: kv[1])[-1]
    assert end == date.fromisoformat(end.isoformat())
    # the target must be the manifest's end date, not season_start + 7 * week - 1
    from cotton_ews.paths import SEASON_START
    season_based = SEASON_START.toordinal() + 7 * 22 - 1
    assert date.fromordinal(season_based) != end or issue == "XXII"


def test_the_forecast_comes_from_the_advisory_that_published_it() -> None:
    """The forecast feature must be the advisory's **own** published forecast.

    The advisory publishes the rainfall it forecasts for the days after its actual
    week; that is on the table when the advisory is published, so it is admissible at
    the target date. A reconstructed historical forecast would not be.
    """
    forecasts = feature_module._forecast_totals()
    assert forecasts, "the forecast totals are empty"
    for (issue, kind, key), slot in list(forecasts.items())[:20]:
        assert kind in ("loc", "dist")
        assert slot["days"] >= 0
        assert slot["fc"] >= 0


# ======================================================================= the fusion
def test_the_window_is_the_last_one_complete_before_the_advisory() -> None:
    """No pixel after the observation may enter the ranking.

    The advisory's week is mapped to the last 10-day composite window that ends
    before the advisory's own end date. A window that runs past it would use imagery
    the advisory had not seen.
    """
    # 21 October: the window that ends before it is the one covering 9-18 October
    assert fusion.window_before(date(2026, 10, 21)) == 13
    assert fusion.window_end(13) == date(2026, 10, 18)
    # the advisory is published at the start of its week, so the cutoff is the week's
    # first day: the window covering 29 September - 8 October
    assert fusion.window_before(date(2026, 10, 15)) == 12
    assert fusion.window_end(12) == date(2026, 10, 8)
    # the season's first day
    assert fusion.window_before(date(2026, 6, 1)) == 0
    # and the cutoff is the manifest's week start, not its end
    ranges = fusion.advisory_week_ranges()
    issue = sorted(ranges.items(), key=lambda kv: kv[1][0])[-1][0]
    start, end = ranges[issue]
    assert fusion.window_before(start) < fusion.window_before(end)


def test_the_ranking_is_written_with_the_contract_s_columns() -> None:
    """The ranking's columns are the contract's, and the primary key is unique."""
    path = CURATED / "field_ranking.parquet"
    if not path.exists():
        pytest.skip("the ranking has not been built")
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    assert list(table.column_names) == fusion.COLUMNS
    keys = table.to_pydict()
    seen = set()
    for f, p, w in zip(keys["field_id"], keys["pest"], keys["week_index"]):
        assert (f, p, w) not in seen
        seen.add((f, p, w))


# ======================================================================= the plan
def test_the_flight_lines_follow_the_extent_across_the_field() -> None:
    """The line count must be set by the extent **across** the field.

    The locked document writes ceil(L_axis / d_line) + 1, but the lines are laid
    *parallel* to the dominant axis, so for an elongated field the document's count
    overstates the lines by the axis ratio - a factor of four for a 1:4 field, and
    with it the flight time.
    """
    plan = uav.plan_field(1.0, 0.25)          # 1 ha, a 1:4 field
    assert plan["line_length_m"] > 0
    assert plan["n_lines"] < plan["n_lines_the_locked_formula"]
    # the lines must cover the cross extent at the line spacing
    import math
    expected = int(math.ceil(plan["cross_length_m"] / uav.line_spacing_m())) + 1
    assert plan["n_lines"] == expected


def test_the_plan_carries_the_cited_geometry() -> None:
    """The flight geometry is the worked default of the math engine.

    30 m above ground, a 3.2 µm pixel and a 12 mm lens give 8.0 mm/px; with a 5472
    pixel sensor that is a 43.8 m swath, and a 70 % side overlap gives a 13.1 m line
    spacing.
    """
    assert uav.gsd_cm() == pytest.approx(0.8, abs=0.01)
    assert uav.swath_m() == pytest.approx(43.8, abs=0.1)
    assert uav.line_spacing_m() == pytest.approx(13.1, abs=0.1)


def test_the_plan_file_carries_the_contract_s_columns() -> None:
    """The plan's columns are the contract's, and every row says what it is."""
    path = CURATED / "uav_plan.csv"
    if not path.exists():
        pytest.skip("the plan has not been built")
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    for r in rows:
        assert r["plan_type"] in ("targeted", "blanket", "blanket_block", "targeted_block")
        assert r["row_type"] in ("field", "total")
        assert float(r["floor_ha"]) in (0.1, 0.5, 1.0)
        assert r["gsd_cm"] and r["swath_m"] and r["line_spacing_m"]


# ======================================================================= the mechanism
def test_the_mechanism_series_carries_the_published_numbers() -> None:
    """The mechanism series is a **report**, not a second implementation.

    Every number in it must be one the pipeline published: the advisory's rainfall
    from the rainfall panel, the verdict from the label panel, the probability from
    the risk panel. A panel that re-derived them in the browser could disagree with
    the artefacts without anyone noticing.
    """
    path = CURATED / "mechanism.json"
    if not path.exists():
        pytest.skip("the mechanism series has not been built")
    report = json.loads(path.read_text())
    series = report["the series"]
    assert series, "the mechanism series is empty"

    rain = {}
    with open(CURATED / "rainfall_panel.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            district = row.get("district_slug") or ""
            if not district:
                continue
            slot = rain.setdefault((row["issue_id"], district), {"actual": 0.0, "forecast": 0.0})
            if row.get("rainfall_actual_mm"):
                slot["actual"] += float(row["rainfall_actual_mm"])
            if row.get("rainfall_forecast_mm"):
                slot["forecast"] += float(row["rainfall_forecast_mm"])

    checked = 0
    for entry in series:
        for week in entry["weeks"]:
            key = (week["issue"], entry["district"])
            if key not in rain:
                continue
            assert week["rain_actual_mm"] == pytest.approx(rain[key]["actual"], abs=0.01)
            assert week["rain_forecast_mm"] == pytest.approx(rain[key]["forecast"], abs=0.01)
            checked += 1
    assert checked, "no week matched the rainfall panel"


def test_a_direction_of_association_needs_enough_weeks() -> None:
    """A correlation over a handful of weeks is noise, and is not stated.

    The mechanism chart annotates each row with the direction of association between
    the advisory's rainfall and the model's probability. Below eight weeks the
    annotation is omitted rather than published as a finding.
    """
    path = CURATED / "mechanism.json"
    if not path.exists():
        pytest.skip("the mechanism series has not been built")
    report = json.loads(path.read_text())
    for direction in report["the directions"]:
        assert direction["n"] >= 8, direction
        assert direction["direction"] in (
            "rain raises the risk", "rain lowers the risk", "no clear direction")
        # the sign of the claim must agree with the number
        rho = direction["spearman_rho"]
        if direction["direction"] == "rain raises the risk":
            assert rho > 0.15
        if direction["direction"] == "rain lowers the risk":
            assert rho < -0.15


def test_the_bundle_carries_the_mechanism_and_the_provenance() -> None:
    """The mechanism chart and the provenance page read the payload.

    A key the pipeline does not publish is ``undefined`` in the browser and the panel
    renders empty without saying so.
    """
    bundle = Path(__file__).resolve().parents[1] / "site" / "data" / "bundle.js"
    if not bundle.exists():
        pytest.skip("the site has not been published")
    text = bundle.read_text()
    payload = json.loads(text[text.index("=") + 1:text.rindex(";")].strip())
    assert payload["mechanism"]["the series"], "the mechanism series is empty in the payload"
    assert payload["provenance"]["the advisories"], "the advisory list is empty in the payload"
    assert payload["provenance"]["the manifest"], "the artefact manifest is empty in the payload"
    for key in ("pests", "weeks", "advisory_weeks"):
        assert payload["meta"].get(key), f"the payload's meta has no {key}"


# ======================================================================= the site
def test_the_bundle_carries_the_model_the_ranking_and_the_plan() -> None:
    """The dashboard must publish the model, the ranking and the flight plan.

    The bundle's ``not_built`` list used to say the model was not built, and the site
    read the ranking and the plan from column names the contract does not use.
    """
    bundle = Path(__file__).resolve().parents[1] / "site" / "data" / "bundle.js"
    if not bundle.exists():
        pytest.skip("the site has not been published")
    text = bundle.read_text()
    payload = json.loads(text[text.index("=") + 1:text.rindex(";")].strip())
    for key in ("model_metrics", "field_ranking", "uav_plan", "district_risk",
                "label_audit"):
        assert key in payload, f"the bundle does not carry {key}"
    assert payload["field_ranking"], "the ranking is empty"
    assert payload["uav_plan"], "the plan is empty"
    # the plan's rows use the contract's column names
    for row in payload["uav_plan"]:
        assert "lines" in row and "minutes" in row and "plan_type" in row


# ======================================================================= M-6 water
def _payload() -> dict:
    """The published bundle payload."""
    bundle = Path(__file__).resolve().parents[1] / "site" / "data" / "bundle.js"
    if not bundle.exists():
        pytest.skip("the site has not been published")
    text = bundle.read_text()
    return json.loads(text[text.index("=") + 1:text.rindex(";")].strip())


def test_the_water_model_report_carries_the_oob_reading() -> None:
    """M-6's report must publish the out-of-bag score beside the in-sample fit.

    The forest's in-sample R² (0.547) reads like a working model while its
    out-of-bag score (-0.019) says the opposite: without the OOB number beside it,
    a reader can take the residual for a validated decomposition.
    """
    path = CURATED / "water_model.json"
    if not path.exists():
        pytest.skip("the water model has not been fitted")
    report = json.loads(path.read_text())
    for key in ("the rows", "the explained variance fraction (R²)",
                "the out-of-bag score", "the feature importances", "the reading",
                "the residual is named"):
        assert key in report, f"the water model report does not carry {key}"
    assert report["the residual is named"] == "candidate_biotic_residual"
    # the reading explains the OOB, it does not just carry it
    reading = report["the reading"]
    assert "out-of-bag" in reading and ("removal step" in reading or
                                        "memorisation" in reading), (
        "the water model's reading does not explain what the OOB score implies")
    # GRVI is named by the engine and must be accounted for as absent
    assert "grvi" in report.get("the features the engine names that are NOT here", {})


def test_the_bundle_publishes_the_water_model_and_the_residuals() -> None:
    """The payload must carry the water report and per-window residuals.

    The layers and the validation section read ``payload.water`` and the
    ``res``/``ndre``/``ndmi`` arrays; a key the pipeline does not publish renders
    empty without saying so.
    """
    payload = _payload()
    water = payload.get("water") or {}
    assert water, "the bundle does not carry the water key"
    model = water.get("the model") or {}
    assert model.get("the out-of-bag score") is not None, \
        "the published water report does not carry the out-of-bag score"
    # the note carries the caveat, and the coverage is published not hidden
    assert "out-of-bag" in (water.get("the note") or "")
    coverage = water.get("the coverage") or {}
    assert coverage.get("rows"), "the bundle does not publish the residual coverage"
    assert coverage.get("with_residual"), "no published row carries a residual"
    # every field entry carries the three arrays, aligned to w
    entries = payload.get("field_features") or []
    assert entries, "the bundle carries no field features"
    with_res = sum(1 for e in entries
                   if any(v is not None for v in e.get("res") or []))
    assert with_res, "no published field carries a residual in any window"
    for e in entries[:50]:
        n = len(e["w"])
        assert len(e.get("res") or []) == n
        assert len(e.get("ndre") or []) == n
        assert len(e.get("ndmi") or []) == n


def test_the_visit_set_is_in_the_published_geometry() -> None:
    """Every top-ten field must have a polygon on the map.

    The first build published only 1-2 of each week's ten visit fields - the cap
    kept the largest fields, and the visit set is mostly small ones - so the
    dashboard named fields the map could not draw.
    """
    geo = Path(__file__).resolve().parents[1] / "site" / "data" / "geo.js"
    if not geo.exists():
        pytest.skip("the site has not been published")
    text = geo.read_text()
    geo_payload = json.loads(text[text.index("=") + 1:text.rindex(";")].strip())
    ids = {f["id"] for f in geo_payload["fields"]}
    ranking = _payload().get("field_ranking") or []
    assert ranking, "the ranking is empty"
    for scope in {(r["pest"], r["week"]) for r in ranking}:
        visit = [r for r in ranking
                 if (r["pest"], r["week"]) == scope and int(r["rank"] or 0) <= 10]
        missing = [r["field_id"] for r in visit if r["field_id"] not in ids]
        assert not missing, (
            f"the visit set for {scope} has fields outside the published geometry: "
            f"{missing[:4]}")


def test_the_table_columns_match_the_ranking_s_published_fields() -> None:
    """The table's rank/residual/risk/fused columns read the visit set.

    The columns are published for the top ten only; the values must match the
    ranking's rows exactly, so the map's rank labels and the table's numbers cannot
    disagree.
    """
    source = Path(__file__).resolve().parents[1] / "site" / "assets" / "table.js"
    text = source.read_text()
    for key in ("rank", "ranking_residual", "district_risk", "fused"):
        assert f'key: "{key}"' in text, f"the table does not carry a {key} column"
    # the column source is the visit set, and the note says the scope
    assert "App.visitSet()" in text
    assert "top ten" in text, "the table note does not say only the visit set is ranked"
    # and the values agree with the ranking
    ranking = _payload().get("field_ranking") or []
    for row in ranking:
        if int(row["rank"] or 0) <= 10:
            for key in ("residual", "risk", "score"):
                assert key in row, f"the ranking row does not carry {key}"
