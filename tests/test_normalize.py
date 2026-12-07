from indialens.mandi.normalize import normalize_record, parse_date, per_kg, resolve_commodity


def test_normalizes_current_resource_fields():
    rec = normalize_record({"state": " Kerala ", "district": "Ernakulam", "market": "Aluva",
                            "commodity": "Tomato", "variety": "Local", "grade": "FAQ",
                            "arrival_date": "07/11/2026", "min_price": "2,000", "max_price": "3000",
                            "modal_price": "2500"})
    assert rec["state"] == "Kerala"
    assert rec["arrival_date"] == "2026-11-07"
    assert rec["min_price"] == 2000.0 and rec["modal_price"] == 2500.0


def test_normalizes_variety_wise_resource_fields():
    """The other data.gov.in mandi resource uses Title_Case and XML-escaped spaces."""
    rec = normalize_record({"State": "Kerala", "District": "Kollam", "Market": "Kollam",
                            "Commodity": "Onion", "Variety": "Big", "Grade": "FAQ",
                            "Arrival_Date": "2026-11-07", "Min_x0020_Price": "3000",
                            "Max_x0020_Price": "3600", "Modal_x0020_Price": "3300"})
    assert rec["commodity"] == "Onion" and rec["modal_price"] == 3300.0


def test_rejects_unusable_rows():
    base = {"state": "Kerala", "district": "X", "market": "X", "commodity": "Tomato", "arrival_date": "01/11/2026"}
    assert normalize_record({**base, "modal_price": "0"}) is None          # not reported
    assert normalize_record({**base, "modal_price": "NR"}) is None         # not a number
    assert normalize_record({**base, "modal_price": "100", "arrival_date": "31/12/2999"}) is None  # future
    assert normalize_record({**base, "modal_price": "100", "market": ""}) is None


def test_dates_and_units():
    assert parse_date("5/1/2026") == "2026-01-05"
    assert parse_date("garbage") is None
    assert per_kg(2650) == 26.5


def test_resolves_names_in_many_languages():
    known = ["Tomato", "Onion", "Onion Green", "Bhindi(Ladies Finger)", "Tapioca"]
    assert resolve_commodity("thakkali", known)[0] == "Tomato"
    assert resolve_commodity("തക്കാളി", known)[0] == "Tomato"       # Malayalam
    assert resolve_commodity("टमाटर", known)[0] == "Tomato"          # Hindi
    assert resolve_commodity("ladies finger", known)[0] == "Bhindi(Ladies Finger)"
    assert resolve_commodity("kappa", known)[0] == "Tapioca"
    assert resolve_commodity("tomatoe", known)[0] == "Tomato"        # typo -> fuzzy match
    assert resolve_commodity("pyaz", known) == ["Onion", "Onion Green"]  # best first, alternatives after
    assert resolve_commodity("xyzzy", known) == []


def test_alias_works_on_empty_database():
    """Fresh install: no known names yet, but the alias still gives a name to fetch live."""
    assert resolve_commodity("thakkali", []) == ["Tomato"]
