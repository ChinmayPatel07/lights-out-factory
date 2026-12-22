"""The dashboard in a real browser."""
import pytest
from playwright.sync_api import expect, sync_playwright

from v_client import OPS

SUMMARY = ["day", "open-exposures", "overdue", "exploited-open", "risk"]
FIELD = {"day": "day", "open-exposures": "open_exposures", "overdue": "overdue",
         "exploited-open": "exploited_open", "risk": "risk"}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        made = p.chromium.launch()
        yield made
        made.close()


@pytest.fixture
def page(browser, api):
    context = browser.new_context()
    made = context.new_page()
    made.seen, made.errors = [], []
    made.on("request", lambda r: made.seen.append(r.url))
    made.on("pageerror", lambda e: made.errors.append(str(e)))
    made.set_default_timeout(5000)
    made.goto(api.base + "/dashboard")
    yield made
    assert all(u.startswith((api.base, "data:")) for u in made.seen), made.seen
    assert not made.errors, made.errors
    context.close()


def t(page, name):
    return page.get_by_test_id(name)


def populate(api, day=0, many=True):
    api.reset(deployments=[(f"d{i}", f"t{1 + i % 2}", 3, list(range(7))) for i in (1, 2, 3)])
    for package, versions in (("wren/libz", ["1.0.0", "1.1.0"]), ("heron/libz", ["2.0", "2.1"]),
                              ("plain/libz", ["1.0.0"]), ("crane/libq", ["1.0-1", "1.0-2"])):
        for v in versions:
            assert api.release(package, v).status == 201
    api.advisory("W1", "wren/libz", [(None, "1.1.0")], severity=95)
    api.advisory("H1", "heron/libz", [(None, "2.1")], severity=20)
    api.advisory("C1", "crane/libq", [(None, "1.0-2")], severity=20)
    for i in range(70 if many else 1):
        api.advisory(f"P{i:02}", "plain/libz", [(None, None)], severity=30)
    api.scan("d1", {"wren/libz": "1.0.0+x", "plain/libz": "1.0.0"})
    api.scan("d2", {"heron/libz": "2.0.0", "crane/libq": "0:1.0-1"})
    api.exploited("H1", 0)
    if day:
        api.release("other", "1.0.0", day)


def open_with(page, token=OPS):
    t(page, "dashboard-token").fill(token)
    t(page, "dashboard-open").click()


def state_of(row):
    return "exploited" if row["exploited"] else "overdue" if row["overdue"] else "open"


def shows(page, api, ecosystem=""):
    """The page agrees with the API: summary, and the first 50 rows of the filter in order."""
    summary = api.summary()
    for name in SUMMARY:
        expect(t(page, f"summary-{name}")).to_have_text(str(summary[FIELD[name]]))
    query = "?limit=50" + (f"&ecosystem={ecosystem}" if ecosystem else "")
    rows = api.get("/exposures" + query).body["exposures"]
    ids = [f"exposure-{r['deployment_id']}/{r['advisory_id']}" for r in rows]
    expect(t(page, "exposures").locator(":scope > *")).to_have_count(len(ids))
    got = t(page, "exposures").locator(":scope > *").evaluate_all(
        "els => els.map(e => e.getAttribute('data-testid'))")
    assert got == ids
    for row, rid in zip(rows, ids):
        cells = {"package": f"{row['ecosystem']} {row['package']}", "version": row["version"],
                 "due": str(row["fix_by"]), "state": state_of(row)}
        for suffix, text in cells.items():
            cell = t(page, f"{rid}-{suffix}")
            assert cell.inner_text().strip() == text, (rid, suffix)
            assert cell.is_visible(), (rid, suffix)


def nothing_shown(page):
    assert page.locator('[data-testid^="summary-"]:visible').count() == 0
    assert page.locator('[data-testid^="exposure-"]:visible').count() == 0


def refused(page):
    expect(t(page, "dashboard-error")).to_be_visible()
    assert t(page, "dashboard-error").inner_text().strip()
    nothing_shown(page)


def test_nothing_before_opening(page, api):
    populate(api)
    nothing_shown(page)
    expect(t(page, "dashboard-error")).to_be_hidden()
    values = t(page, "exposures-ecosystem").locator("option").evaluate_all(
        "o => o.map(x => x.value)")
    assert values == ["", "plain", "wren", "heron", "crane"]
    assert t(page, "exposures-ecosystem").evaluate("e => e.tagName") == "SELECT"


@pytest.mark.parametrize("token", ["", "nope", "tok-t1", "feed-tok", "scan-tok", "é€ ü", "a b"])
def test_other_tokens_show_an_error_and_no_fleet(page, api, token):
    populate(api)
    open_with(page, token)
    refused(page)


def test_open_filter_refresh(page, api):
    populate(api)
    open_with(page)
    shows(page, api)
    expect(t(page, "dashboard-error")).to_be_hidden()
    for ecosystem in ("wren", "heron", "crane", "plain", ""):
        t(page, "exposures-ecosystem").select_option(ecosystem)
        shows(page, api, ecosystem)
    t(page, "exposures-ecosystem").select_option("heron")
    shows(page, api, "heron")
    assert api.scan("d3", {"heron/libz": "2.0"}, 50).status == 200
    api.release("later", "1.0.0", 200)
    t(page, "dashboard-token").fill("typed-but-not-opened")  # D-15: the opened token is kept
    t(page, "dashboard-refresh").click()
    shows(page, api, "heron")
    assert t(page, "exposures-ecosystem").input_value() == "heron"


def test_large_numbers_stay_exact(page, api):
    populate(api, many=False)
    day = 10 ** 30 + 7
    assert api.scan("d3", {"wren/libz": "1.0.0"}, day).status == 200
    open_with(page)
    shows(page, api)
    expect(t(page, "summary-day")).to_have_text(str(day))
    expect(t(page, "exposure-d3/W1-due")).to_have_text(str(day + 7))


def test_a_failed_open_clears_the_fleet_and_a_good_one_clears_the_error(page, api):
    populate(api)
    open_with(page)
    shows(page, api)
    open_with(page, "tok-t1")
    refused(page)
    open_with(page)
    expect(t(page, "dashboard-error")).to_be_hidden()
    shows(page, api)


def test_refresh_after_the_token_stopped_working(page, api):
    populate(api)
    open_with(page)
    shows(page, api)
    api.reset()  # same ops token: an empty fleet
    t(page, "dashboard-refresh").click()
    shows(page, api)
    expect(t(page, "exposures").locator(":scope > *")).to_have_count(0)


def test_a_slow_earlier_answer_does_not_win(page, api):
    populate(api)
    open_with(page)
    shows(page, api)
    held = []
    page.route("**/exposures?*ecosystem=wren*", lambda route: held.append(route))
    t(page, "exposures-ecosystem").select_option("wren")
    page.wait_for_timeout(300)
    t(page, "exposures-ecosystem").select_option("heron")
    shows(page, api, "heron")
    assert held, "the wren request was not made"
    for route in held:
        route.continue_()
    page.wait_for_timeout(600)
    shows(page, api, "heron")


def test_keyboard_and_narrow_screen(page, api):
    populate(api)
    page.set_viewport_size({"width": 360, "height": 740})
    reached = []
    for _ in range(12):
        page.keyboard.press("Tab")
        reached.append(page.evaluate("document.activeElement.getAttribute('data-testid')"))
        if reached[-1] == "dashboard-token":
            page.keyboard.type(OPS)
        if reached[-1] == "dashboard-open":
            page.keyboard.press("Enter")
            break
    assert "dashboard-token" in reached and "dashboard-open" in reached, reached
    shows(page, api)
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= 360, f"page is {wide}px wide on a 360px screen"
    page.screenshot(path="/Users/chinmaysmac/band-work/checks/verifier/dashboard-narrow.png", full_page=False)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.screenshot(path="/Users/chinmaysmac/band-work/checks/verifier/dashboard-wide.png", full_page=False)
