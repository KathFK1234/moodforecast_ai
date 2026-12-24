"""Tests of the page in a real browser, under its real security headers.

Run from backend/ with: pytest browser_tests -q
The API is answered here, so these need no network, except the /docs test, which
loads Swagger UI from its CDN (skipped when that can't be reached). BROWSER_CHANNEL=chrome
uses an installed Chrome instead of Playwright's Chromium.
"""

import base64
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
import pytest
from playwright.sync_api import Page, expect, sync_playwright

BACKEND = Path(__file__).resolve().parents[1]
SUBSCRIBED = {"email": "amina@example.com", "location": "Nairobi, KE", "activity": None}


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    """The real app, on a free port, with a throwaway database."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path_factory.mktemp('db') / 'test.db'}"}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=BACKEND, env=env
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{url}/health").close()
                break
            except OSError:
                time.sleep(0.1)
        yield url
    finally:
        server.terminate()
        server.wait()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL") or None)
        yield browser
        browser.close()


@pytest.fixture(params=[390, 1280], ids=["phone", "desktop"])
def page(request, browser):
    """A page that fails the test on any script error, with the API answered here."""
    context = browser.new_context(viewport={"width": request.param, "height": 800})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/**", lambda route: route.abort())
    page.route("**/api/alerts", lambda route: route.fulfill(json={"available": True}))
    page.route("**/api/unsubscribe-link", lambda route: route.fulfill(status=202, json={"status": "sent_if_subscribed"}))
    page.route("**/api/unsubscribe/used", lambda route: route.fulfill(status=404, json={"detail": "Already used."}))
    page.route("**/api/unsubscribe/good", lambda route: route.fulfill(json={"email": SUBSCRIBED["email"], "status": "unsubscribed"}))
    page.route("**/api/confirm/good", lambda route: route.fulfill(json={**SUBSCRIBED, "status": "subscribed"}))
    page.route("**/api/subscribe", lambda route: route.fulfill(status=202, json={**SUBSCRIBED, "status": "pending", "confirmation_sent": True}))
    yield page
    context.close()
    assert errors == []


def open_page(page: Page, site: str, query: str = "") -> None:
    page.goto(f"{site}/{query}")
    # The results hold the subscribe form; these tests answer no forecast
    page.evaluate("document.getElementById('results').classList.remove('hidden')")


def test_the_page_fits_the_screen(page, site):
    open_page(page, site)
    width = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    assert width[0] <= width[1]


def test_the_font_loads_from_this_site(page, site):
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    open_page(page, site)
    assert page.evaluate("document.fonts.load(\"16px 'DM Sans'\").then((faces) => faces.length)") > 0
    assert all(url.startswith(site) for url in requests)


def test_the_form_reminds_people_about_spam(page, site):
    open_page(page, site)
    page.fill("#emailInput", SUBSCRIBED["email"])
    page.fill("#subLocationInput", "Nairobi")
    page.click("#subscribeBtn")
    expect(page.locator("#subscribeMessage")).to_contain_text("check your spam folder")


def test_the_unsubscribe_pop_up_opens_closes_and_sends_a_link(page, site):
    open_page(page, site)
    dialog = page.locator("#optOutDialog")
    
    page.click("#optOutToggle")
    expect(dialog).to_be_visible()
    expect(page.locator("#optOutEmail")).to_be_focused()
    page.click("#optOutBtn")
    expect(page.locator("#optOutMessage")).to_contain_text("Enter the email")
    
    page.fill("#optOutEmail", SUBSCRIBED["email"])
    page.click("#optOutBtn")
    expect(page.locator("#optOutMessage")).to_contain_text("spam folder")
    expect(page.locator("#optOutForm")).to_be_hidden()
    # The form's button has gone, so focus stays in the dialog, on what's left to do
    expect(page.locator("#optOutClose")).to_be_focused()
    
    page.click("#optOutClose")
    expect(dialog).to_be_hidden()
    expect(page.locator("#optOutToggle")).to_be_focused()
    
    page.click("#optOutToggle")
    expect(page.locator("#optOutForm")).to_be_visible()
    expect(page.locator("#optOutMessage")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    
    page.click("#optOutToggle")
    page.mouse.click(2, 2)
    expect(dialog).to_be_hidden()


def test_an_email_link_unsubscribes_from_the_pop_up_and_clears_the_saved_subscription(page, site):
    open_page(page, site)
    page.evaluate(
        "localStorage.setItem('moodforecast:subscription', "
        "JSON.stringify({email: 'amina@example.com', location: 'Nairobi, KE'}))"
    )
    open_page(page, site, "?unsubscribe=good")
    expect(page.locator("#optOutDialog")).to_be_visible()
    expect(page.locator("#optOutForm")).to_be_hidden()
    
    page.click("#optOutConfirm")
    expect(page.locator("#optOutMessage")).to_contain_text("has been unsubscribed")
    expect(page.locator("#optOutConfirm")).to_be_hidden()
    expect(page.locator("#optOutClose")).to_be_focused()
    assert "unsubscribe" not in page.url
    assert page.evaluate("localStorage.getItem('moodforecast:subscription')") is None


@pytest.mark.parametrize("link", ["?unsubscribe=good", "?confirm=good"])
def test_an_email_links_token_leaves_the_address_at_once(page, site, link):
    open_page(page, site, f"{link}&q=Nairobi")
    assert "good" not in page.url
    assert "q=Nairobi" in page.url
    page.keyboard.press("Escape")
    assert "good" not in page.url


def test_a_used_email_link_says_so_and_the_pop_up_recovers(page, site):
    open_page(page, site, "?unsubscribe=used")
    page.click("#optOutConfirm")
    expect(page.locator("#optOutMessage")).to_contain_text("Already used.")
    expect(page.locator("#optOutConfirm")).to_be_enabled()
    
    page.click("#optOutClose")
    page.evaluate("document.getElementById('results').classList.remove('hidden')")
    page.click("#optOutToggle")
    expect(page.locator("#optOutForm")).to_be_visible()
    expect(page.locator("#optOutConfirm")).to_be_hidden()


def test_a_confirmation_link_asks_first_then_confirms(page, site):
    open_page(page, site, "?confirm=good")
    banner = page.locator("#emailLinkBanner")
    expect(banner).to_contain_text("Start your daily MoodForecast emails?")
    
    banner.get_by_role("button").click()
    expect(banner).to_contain_text("Confirmed.")
    expect(banner).to_contain_text("spam")
    expect(banner).to_be_focused()
    assert not re.search("confirm=", page.url)


def test_a_confirmation_that_did_not_get_through_can_be_tried_again(page, site):
    # The page fixture refuses every API call it doesn't answer, like a dropped connection
    open_page(page, site, "?confirm=flaky")
    banner = page.locator("#emailLinkBanner")
    banner.get_by_role("button").click()
    expect(banner).to_contain_text("Could not reach the server")
    expect(banner.get_by_role("button")).to_be_enabled()
    
    page.route("**/api/confirm/flaky", lambda route: route.fulfill(json={**SUBSCRIBED, "status": "subscribed"}))
    banner.get_by_role("button").click()
    expect(banner).to_contain_text("Confirmed.")


def test_a_used_confirmation_link_says_so_and_offers_no_retry(page, site):
    page.route("**/api/confirm/used", lambda route: route.fulfill(status=404, json={"detail": "Already used."}))
    open_page(page, site, "?confirm=used")
    banner = page.locator("#emailLinkBanner")
    banner.get_by_role("button").click()
    expect(banner).to_contain_text("Already used.")
    expect(banner.get_by_role("button")).to_have_count(0)
    expect(banner).to_be_focused()


@pytest.mark.parametrize("link, button", [
    ("?confirm=offline", "#emailLinkBanner button"),
    ("?unsubscribe=offline", "#optOutConfirm"),
])
def test_a_button_gets_keyboard_focus_back_after_its_request(page, site, link, button):
    # The page fixture refuses these requests, like a dropped connection
    open_page(page, site, link)
    page.focus(button)
    page.keyboard.press("Enter")
    expect(page.get_by_text("Could not reach the server").first).to_be_visible()
    expect(page.locator(button)).to_be_focused()


def test_high_contrast_mode_shows_focus_and_what_is_selected(page, site):
    """Forced colors drop shadows and tints, which show both of these otherwise."""
    # Without motion, so colors are read once they have settled
    page.emulate_media(forced_colors="active", reduced_motion="reduce")
    serve_place(page, [])
    places = [{"name": name, "region": None, "country": "Kenya", "label": f"{name}, Kenya"} for name in ("Kisumu", "Kisii")]
    page.route("**/api/locations**", lambda route: route.fulfill(json=places))
    page.goto(f"{site}/")
    expect(page.locator("#pickFeedback")).to_be_visible()
    
    # The search box is outlined as a whole
    for field, outlined in [("#locationInput", ".search"), ("#activityInput", "#activityInput"),
                            ("#emailInput", "#emailInput"), ("#activitySelect", "#activitySelect")]:
        expect(page.locator(outlined)).not_to_have_css("outline-style", "solid")
        page.focus(field)
        expect(page.locator(outlined)).to_have_css("outline-style", "solid")
    
    def background(selector):
        return page.locator(selector).first.evaluate("(node) => getComputedStyle(node).backgroundColor")
    page.click("#likeButton")
    assert background("#likeButton") != background("#dislikeButton")
    assert background("#cityChips .chip.is-active") != background("#cityChips .chip:not(.is-active)")
    page.fill("#locationInput", "Kis")
    expect(page.locator(".search .suggestions li")).to_have_count(2)
    page.keyboard.press("ArrowDown")
    assert background(".search .suggestions li.is-active") != background(".search .suggestions li:not(.is-active)")


# For each [text color, box], the lowest contrast between that color and the pixels in that box of
# a screenshot taken with the text hidden. Checkers such as axe can't judge text over a gradient.
LOWEST_CONTRASTS = r"""async ([png, texts]) => {
    const image = new Image();
    image.src = 'data:image/png;base64,' + png;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    const light = (rgb) => rgb.map((v) => v / 255).map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    return texts.map(([color, box]) => {
        const text = light(color.match(/[\d.]+/g).slice(0, 3).map(Number));
        // The middle, clear of rounded corners and borders
        const pixels = context.getImageData(box.x + box.width / 4, box.y + box.height / 4, box.width / 2, box.height / 2).data;
        let lowest = 21;
        for (let i = 0; i < pixels.length; i += 4) {
            const behind = light([...pixels.slice(i, i + 3)]);
            lowest = Math.min(lowest, (Math.max(text, behind) + 0.05) / (Math.min(text, behind) + 0.05));
        }
        return lowest;
    });
}"""


def test_text_on_the_sky_is_readable_in_every_weather(page, site):
    styles = (BACKEND / "app" / "static" / "styles.css").read_text()
    themes = sorted(set(re.findall(r'data-theme="([a-z-]+)"', styles)))
    assert len(themes) == 12
    page.emulate_media(reduced_motion="reduce")
    serve_place(page, [])
    page.goto(f"{site}/")
    expect(page.locator("#locationName")).to_have_text("Nairobi, KE")
    # Hides the text and leaves its color readable
    page.evaluate("""() => document.querySelectorAll('.tagline, .brand-ai, #cityChips .chip, .footer, .footer a')
        .forEach((node) => node.style.setProperty('-webkit-text-fill-color', 'transparent'))""")
    faint = []
    
    def measure(state, nodes, skies=themes):
        nodes[0].scroll_into_view_if_needed()
        boxes = [node.bounding_box() for node in nodes]
        # Only the part of the window these take up, which is much quicker than all of it
        left, top = (int(min(box[side] for box in boxes)) for side in ("x", "y"))
        part = {"x": left, "y": top,
                "width": max(box["x"] + box["width"] for box in boxes) - left,
                "height": max(box["y"] + box["height"] for box in boxes) - top}
        texts = [
            [node.evaluate("(node) => getComputedStyle(node).color"), {**box, "x": box["x"] - left, "y": box["y"] - top}]
            for node, box in zip(nodes, boxes)
        ]
        for theme in skies:
            page.evaluate("(theme) => { document.body.dataset.theme = theme; }", theme)
            png = base64.b64encode(page.screenshot(clip=part)).decode()
            for node, contrast in zip(nodes, page.evaluate(LOWEST_CONTRASTS, [png, texts])):
                if contrast < 4.5:
                    faint.append((state, node.inner_text()[:20], theme, round(contrast, 2)))
    
    # Each city button sits on its own part of the sky, whichever is the current one
    cities = page.locator("#cityChips .chip")
    set_current = "(chips, on) => chips.forEach((chip) => chip.classList.toggle('is-active', on))"
    cities.evaluate_all(set_current, False)
    measure("plain", [page.locator(".tagline"), page.locator(".brand-ai"), *cities.all()])
    cities.evaluate_all(set_current, True)
    measure("current", cities.all())
    cities.evaluate_all(set_current, False)
    for city in cities.all():
        city.hover()
        measure("pointed at", [city], ["snow", "clear-day", "fog"])  # The brightest skies
    measure("plain", [page.locator(".footer")])
    assert faint == []


def test_the_current_city_is_marked_for_screen_readers(page, site):
    serve_place(page, [])
    page.goto(f"{site}/?q=Nairobi")
    current = page.locator("#cityChips [aria-current=true]")
    expect(current).to_have_count(1)
    expect(current).to_have_text("Nairobi")
    page.locator("#cityChips .chip", has_text="Mombasa").click()
    expect(current).to_have_count(1)
    expect(current).to_have_text("Mombasa")


def test_the_form_points_to_a_field_left_empty(page, site):
    open_page(page, site)
    page.fill("#subLocationInput", "")
    page.click("#subscribeBtn")
    expect(page.locator("#emailInput")).to_be_focused()
    expect(page.locator("#emailInput")).to_have_attribute("aria-invalid", "true")
    
    page.fill("#emailInput", SUBSCRIBED["email"])
    page.click("#subscribeBtn")
    expect(page.locator("#subLocationInput")).to_be_focused()
    expect(page.locator("#emailInput")).to_have_attribute("aria-invalid", "false")


# A place's answers, for the tests that need results on screen
WEATHER = {"temp_c": 18, "feels_like_c": 17, "condition": "Partly Cloudy", "humidity": 60, "wind_kph": 10, "is_day": True}
FORECAST = {
    "location": "Nairobi, KE", "lat": -1.29, "lon": 36.82, "weather": WEATHER, "forecast_days": 1, "ai_summary": "",
    "daily": [{
        "date": "2026-11-16", "condition": "Clear", "temp_max_c": 24, "temp_min_c": 14,
        "precipitation_chance": 10, "uv_index": 9, "sunrise": "06:20", "sunset": "18:30",
        "mood_score": 80, "mood_label": "Upbeat",
    }],
}
WELLBEING = {
    "location": "Nairobi, KE", "weather": WEATHER, "mood_score": 80, "mood_label": "Upbeat", "baseline_score": 65,
    "factors": [{"label": "Comfortable temperature", "delta": 10}], "energy_level": "High", "risk_level": "Minimal",
    "ai_summary": "Mild in Nairobi.", "recommendations": ["Take a walk."], "curiosity": [],
}
CHOICES = [
    {"name": "running", "prompt": "Go for a run", "group": "Sport and exercise", "favourite": True,
     "family": "runs, walks and workouts", "suited": True},
    {"name": "cycling", "prompt": "Ride a bike", "group": "Sport and exercise", "favourite": False,
     "family": "riding and skating", "suited": True},
    {"name": "skateboarding", "prompt": "Go skateboarding", "group": "Sport and exercise", "favourite": False,
     "family": "riding and skating", "suited": False},
    {"name": "kayaking", "prompt": "Go kayaking", "group": "On the water", "favourite": False,
     "family": "time on the water", "suited": False},
    {"name": "reading", "prompt": "Read a book", "group": "Indoors", "favourite": False,
     "family": "quiet time in", "suited": True},
]
# Math.random from a seed, so a learned pick is made the same way every run
SEEDED_RANDOM = """
(() => {
    let seed = 12345;
    Math.random = () => {
        seed = (seed + 0x6D2B79F5) | 0;
        let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
})();
"""


def pick_of(name):
    return {
        "location": "Nairobi, KE", "weather": WEATHER, "activity": name, "recognised": True, "verdict": "go",
        "headline": f"How about {name} in Nairobi?", "reasons": ["Mild and dry."], "suggestion": None,
        "curiosity": {"question": "Compare with:", "places": ["Lisbon"]},
    }


def serve_place(page, picks):
    """Answer a search for Nairobi; random picks are recorded in `picks` and answered with the chosen or a first pick."""
    page.route("**/api/forecast/**", lambda route: route.fulfill(json=FORECAST))
    page.route("**/api/wellbeing/**", lambda route: route.fulfill(json=WELLBEING))
    page.route("**/api/activities/**", lambda route: route.fulfill(json=CHOICES))
    
    def random_pick(route):
        query = dict(part.split("=", 1) for part in route.request.url.split("?", 1)[1].split("&"))
        picks.append(query)
        route.fulfill(json=pick_of(query.get("choose") or "running"))
    page.route("**/api/random-activity/**", random_pick)
    page.route("**/api/activity/**", lambda route: route.fulfill(json={**pick_of("running"), "headline": "Go on, then."}))


def test_learned_picks_stay_within_what_the_rules_allow(page, site):
    page.route("**/api/**", lambda route: route.abort())
    page.goto(f"{site}/")
    allowed = page.evaluate("""(choices) => {
        // Love everything, the ruled-out ones most of all
        choices.forEach((c) => { for (let i = 0; i < 30; i++) Learner.vote({ ...c, ctx: 'mild-dry-day' }, c.suited ? 1 : 1); });
        for (let i = 0; i < 30; i++) Learner.vote({ name: 'kayaking', family: 'time on the water', ctx: 'mild-dry-day' }, 1);
        const picked = new Set();
        for (let i = 0; i < 2000; i++) picked.add(Learner.choose(choices, 'mild-dry-day', 'running'));
        return [...picked];
    }""", CHOICES)
    assert set(allowed) <= {"cycling", "reading", None}
    assert {"cycling", "reading"} <= set(allowed)


def test_learning_does_not_trap_the_visitor_in_one_activity(page, site):
    page.route("**/api/**", lambda route: route.abort())
    page.goto(f"{site}/")
    counts = page.evaluate("""(choices) => {
        for (let i = 0; i < 50; i++) Learner.vote({ name: 'cycling', family: 'riding and skating', ctx: 'mild-dry-day' }, 1);
        // As the page does it: each "Surprise me" leaves out the pick on screen
        const counts = {};
        let shown = '';
        for (let i = 0; i < 3000; i++) {
            const chosen = Learner.choose(choices, 'mild-dry-day', shown);
            // The server's own random pick, when learning leaves it to chance
            shown = chosen || ['running', 'cycling', 'reading'].filter((n) => n !== shown)[i % 2];
            counts[chosen || 'random'] = (counts[chosen || 'random'] || 0) + 1;
        }
        return counts;
    }""", CHOICES)
    # Liked most, but never every time, and the others and the server's own random pick still come up
    assert counts["cycling"] > counts["running"]
    assert counts["cycling"] < 1600
    assert counts["running"] > 300 and counts["reading"] > 100 and counts["random"] > 250


def test_a_vote_is_kept_shown_and_can_be_forgotten(page, site):
    picks = []
    serve_place(page, picks)
    page.goto(f"{site}/")
    feedback = page.locator("#pickFeedback")
    expect(feedback).to_be_visible()
    expect(page.locator("#pickMemory")).to_be_hidden()
    
    page.click("#likeButton")
    expect(page.locator("#likeButton")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#pickThanks")).to_contain_text("more like this")
    expect(page.locator("#pickMemory")).to_be_visible()
    assert "running" in page.evaluate("localStorage.getItem('moodforecast:tastes')")
    
    # Changing one's mind replaces the vote rather than adding to it
    page.click("#dislikeButton")
    expect(page.locator("#likeButton")).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#dislikeButton")).to_have_attribute("aria-pressed", "true")
    likes, dislikes = page.evaluate("(() => { const e = Learner.evidence('running', '', 'mild-dry-day'); return [e.likes, e.dislikes]; })()")
    assert likes < 0.01 and 0.99 < dislikes < 1.01
    
    page.click("#forgetButton")
    expect(page.locator("#pickThanks")).to_contain_text("Forgotten")
    expect(page.locator("#pickMemory")).to_be_hidden()
    expect(page.locator("#likeButton")).to_be_focused()
    assert page.evaluate("localStorage.getItem('moodforecast:tastes')") is None
    
    # A question that was asked, not picked, has nothing to vote on
    page.fill("#activityInput", "Can I go for a run?")
    page.click("#activityButton")
    expect(page.locator("#activityHeadline")).to_have_text("Go on, then.")
    expect(feedback).to_be_hidden()


def test_a_learned_pick_is_asked_for_and_says_why(page, site):
    page.add_init_script(SEEDED_RANDOM)
    page.add_init_script("""localStorage.setItem('moodforecast:tastes', JSON.stringify({
        v: 1, a: {cycling: {'mild-dry-day': [5, 0, Date.now()]}}, f: {'riding and skating': {'mild-dry-day': [5, 0, Date.now()]}}
    }))""")
    picks = []
    serve_place(page, picks)
    page.goto(f"{site}/")
    expect(page.locator("#activityHeadline")).to_contain_text("How about")
    for _ in range(6):
        if picks[-1].get("choose") == "cycling":
            break
        page.click("#surpriseButton")
        expect(page.locator("#activityResult")).not_to_have_class(re.compile("is-refreshing"))
    assert picks[-1].get("choose") == "cycling"
    expect(page.locator("#pickWhy")).to_have_text("✦ You've liked cycling on mild, dry days.")
    # The quick picks put what's liked first
    expect(page.locator("#activityChips .chip").first).to_have_text("Ride a bike")


def test_the_page_works_with_storage_blocked(page, site):
    page.add_init_script("""Object.defineProperty(window, 'localStorage', {
        get() { throw new DOMException('Blocked', 'SecurityError'); }
    })""")
    picks = []
    serve_place(page, picks)
    page.goto(f"{site}/")
    expect(page.locator("#pickFeedback")).to_be_visible()
    page.click("#likeButton")
    expect(page.locator("#pickThanks")).to_contain_text("more like this")
    # Learned for this visit only
    expect(page.locator("#pickMemory")).to_be_visible()
    page.click("#forgetButton")
    expect(page.locator("#pickMemory")).to_be_hidden()


def test_my_location_is_asked_for_only_on_tap_and_sent_rounded(page, site):
    page.add_init_script("""
        window.locationAsks = 0;
        const real = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation);
        navigator.geolocation.getCurrentPosition = (...args) => { window.locationAsks++; return real(...args); };
    """)
    page.context.grant_permissions(["geolocation"], origin=site)
    page.context.set_geolocation({"latitude": -0.712345, "longitude": 36.431987})
    sent = []
    
    def place(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"name": "Naivasha", "region": "Nakuru County", "country": "Kenya",
                            "label": "Naivasha, Nakuru County, Kenya", "lat": -0.7167, "lon": 36.4333})
    serve_place(page, [])
    page.route("**/api/place", place)
    page.goto(f"{site}/")
    expect(page.locator("#locationName")).to_have_text("Nairobi, KE")
    assert page.evaluate("window.locationAsks") == 0
    
    searched = []
    page.on("request", lambda request: searched.append(request.url) if "/api/forecast/" in request.url else None)
    page.click("#locateButton")
    expect(page.locator("#locationInput")).to_have_value("Naivasha, Nakuru County, Kenya")
    page.wait_for_url(re.compile("q=Naivasha"))
    assert sent == [{"lat": -0.71, "lon": 36.43}]
    assert any("Naivasha" in url for url in searched)
    # The coordinates are in no address the page used
    assert all("36.43" not in url for url in searched + [page.url])


@pytest.mark.parametrize("failure, message", [
    ("navigator.geolocation.getCurrentPosition = (ok, fail) => fail({ code: 1 });", "Location access is off"),
    ("navigator.geolocation.getCurrentPosition = (ok, fail) => fail({ code: 3 });", "took too long"),
    ("Object.defineProperty(Navigator.prototype, 'geolocation', { get: () => undefined });", "can't share your location"),
])
def test_my_location_failing_says_what_to_do_instead(page, site, failure, message):
    page.add_init_script(failure)
    page.route("**/api/place", lambda route: pytest.fail("No point should be sent"))
    open_page(page, site)
    page.click("#locateButton")
    expect(page.locator("#errorState")).to_contain_text(message)
    expect(page.locator("#errorState")).to_contain_text(re.compile("search", re.I))
    expect(page.locator("#locateButton")).not_to_have_attribute("aria-busy", "true")


def test_no_place_at_my_location_says_so(page, site):
    page.add_init_script("navigator.geolocation.getCurrentPosition = (ok) => ok({ coords: { latitude: 0, longitude: -30 } });")
    page.route("**/api/place", lambda route: route.fulfill(status=422, json={"detail": "There's no named place there."}))
    open_page(page, site)
    page.click("#locateButton")
    expect(page.locator("#errorState")).to_have_text("There's no named place there.")


# A 1x1 PNG, standing in for OpenStreetMap's tiles
TILE = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005fe02fea7d6a4ef0000000049454e44ae426082"
)
NAIVASHA = {"name": "Naivasha", "region": "Nakuru County", "country": "Kenya",
            "label": "Naivasha, Nakuru County, Kenya", "lat": -0.7167, "lon": 36.4333}


def serve_map(page, requests, problems):
    """Answer a search for Nairobi and the map's tiles and lookups; note what was asked and any CSP complaint."""
    serve_place(page, [])
    page.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(body=TILE, content_type="image/png"))
    
    def place(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json=NAIVASHA)
    page.route("**/api/place", place)
    page.on("console", lambda message: problems.append(message.text) if message.type == "error" else None)
    page.on("request", lambda request: requests.append(request.url))


def test_the_map_loads_nothing_until_opened(page, site):
    requests, problems = [], []
    serve_map(page, requests, problems)
    page.goto(f"{site}/")
    expect(page.locator("#locationName")).to_have_text("Nairobi, KE")
    expect(page.locator("#mapPanel")).to_be_hidden()
    assert not [url for url in requests if isinstance(url, str) and ("leaflet" in url or "openstreetmap" in url)]
    
    page.click("#mapButton")
    expect(page.locator("#mapButton")).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_role("region", name="Map", exact=True)).to_be_visible()
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    expect(page.locator(".leaflet-control-attribution")).to_contain_text("OpenStreetMap contributors")
    tiles = [request for request in requests if isinstance(request, str) and "tile.openstreetmap.org" in request]
    assert tiles and len(tiles) < 40
    assert problems == []


def test_tiles_send_only_the_sites_origin_as_referer(page, site):
    referers = []
    serve_place(page, [])
    
    def tile(route):
        referers.append(route.request.headers.get("referer"))
        route.fulfill(body=TILE, content_type="image/png")
    page.route("https://tile.openstreetmap.org/**", tile)
    page.goto(f"{site}/")
    page.click("#mapButton")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    assert referers and set(referers) == {f"{site}/"}


def test_a_tap_on_the_map_shows_a_summary_and_opens_the_full_forecast(page, site):
    requests, problems = [], []
    serve_map(page, requests, problems)
    page.goto(f"{site}/")
    page.click("#mapButton")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    
    box = page.locator("#map").bounding_box()
    page.mouse.click(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.6)
    # A second tap straight away is ignored, to spare the map services
    page.mouse.click(box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.6)
    popup = page.locator(".map-popup")
    expect(popup).to_contain_text("Naivasha, Kenya")
    expect(popup).to_contain_text("Partly Cloudy · 18°C")
    expect(popup).to_contain_text("Mood 80 · Upbeat")
    points = [request for request in requests if isinstance(request, dict)]
    assert len(points) == 1
    # Rounded to about 1 km before it leaves the browser
    assert all(round(value, 2) == value for value in points[0].values())
    expect(page.locator("#mapStatus")).to_contain_text("Naivasha")
    # The place on screen and the tapped town each have a dot
    expect(page.locator("#map .map-dot-place")).to_have_count(1)
    expect(page.locator("#map .map-dot-pick")).to_have_count(1)
    
    page.click(".map-popup-button")
    # Only the place on screen stays marked once the pop-up has gone
    expect(page.locator("#map .map-dot-pick")).to_have_count(0)
    expect(page.locator("#map .map-dot-place")).to_have_count(1)
    expect(page.locator("#mapPanel")).to_be_hidden()
    expect(page.locator("#mapButton")).to_be_focused()
    expect(page.locator("#mapButton")).to_have_attribute("aria-expanded", "false")
    page.wait_for_url(re.compile("q=Naivasha"))
    assert problems == []


def test_the_map_can_be_used_from_the_keyboard_and_lets_focus_go(page, site):
    requests, problems = [], []
    serve_map(page, requests, problems)
    page.goto(f"{site}/")
    page.focus("#mapButton")
    page.keyboard.press("Enter")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    page.focus("#map")
    expect(page.locator("#mapKeys")).to_be_visible()
    page.keyboard.press("Enter")
    # Enter picks the middle of the map, and the way on gets focus
    expect(page.locator(".map-popup-button")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".map-popup")).to_have_count(0)
    expect(page.locator("#map")).to_be_focused()
    # Tab carries on out of the map: no trap
    page.focus("#map")
    for _ in range(12):
        page.keyboard.press("Tab")
        if not page.evaluate("document.getElementById('mapPanel').contains(document.activeElement)"):
            break
    assert not page.evaluate("document.getElementById('mapPanel').contains(document.activeElement)")
    
    page.click("#mapClose")
    expect(page.locator("#mapPanel")).to_be_hidden()
    expect(page.locator("#mapButton")).to_be_focused()
    assert problems == []


def test_no_place_on_the_map_says_so_in_the_popup(page, site):
    requests, problems = [], []
    serve_map(page, requests, problems)
    page.route("**/api/place", lambda route: route.fulfill(status=422, json={"detail": "There's no named place there."}))
    page.goto(f"{site}/")
    page.click("#mapButton")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    page.locator("#map").click(position={"x": 120, "y": 150})
    expect(page.locator(".map-popup-note")).to_have_text("There's no named place there.")


def test_a_map_that_cannot_load_says_so(page, site):
    serve_place(page, [])
    page.route("**/leaflet.js*", lambda route: route.abort())
    page.goto(f"{site}/")
    page.click("#mapButton")
    expect(page.locator("#errorState")).to_contain_text("The map couldn't load")
    expect(page.locator("#mapPanel")).to_be_hidden()
    expect(page.locator("#mapButton")).to_have_attribute("aria-expanded", "false")


def test_the_why_line_only_names_likes_that_outweigh_dislikes(page, site):
    page.route("**/api/**", lambda route: route.abort())
    page.goto(f"{site}/")
    reasons = page.evaluate("""() => {
        const cycling = { name: 'cycling', family: 'riding and skating' };
        const vote = (value, ctx = 'mild-dry-day') => Learner.vote({ ...cycling, ctx }, value);
        const why = () => Learner.reason(cycling, 'mild-dry-day');
        const seen = [why()];
        vote(1);
        seen.push(why());
        vote(-1); vote(-1);
        seen.push(why());
        Learner.forget();
        vote(1, 'warm-dry-day');
        seen.push(why());
        Learner.forget();
        Learner.vote({ name: 'skateboarding', family: 'riding and skating', ctx: 'mild-dry-day' }, 1);
        seen.push(why());
        return seen;
    }""")
    assert reasons == [
        "",
        "You've liked cycling on mild, dry days.",
        "",
        "You've liked cycling before.",
        "You tend to like riding and skating.",
    ]


def test_faded_votes_are_deleted(page, site):
    page.route("**/api/**", lambda route: route.abort())
    long_ago = "Date.now() - 2 * 365 * 24 * 3600 * 1000"
    page.add_init_script(f"""localStorage.setItem('moodforecast:tastes', JSON.stringify({{
        v: 1,
        a: {{cycling: {{'mild-dry-day': [3, 0, {long_ago}], 'warm-dry-day': [1, 0, Date.now()]}}, reading: {{'cold-wet-evening': [2, 1, {long_ago}]}}}},
        f: {{'quiet time in': {{'cold-wet-evening': [2, 1, {long_ago}]}}}}
    }}))""")
    page.goto(f"{site}/")
    assert page.evaluate("Learner.hasLearned()")
    stored = page.evaluate("JSON.parse(localStorage.getItem('moodforecast:tastes'))")
    assert stored["a"] == {"cycling": {"warm-dry-day": [1, 0, stored["a"]["cycling"]["warm-dry-day"][2]]}}
    assert stored["f"] == {}


def test_learning_finds_what_a_visitor_likes_and_follows_a_change_of_taste(page, site):
    """A simulated visitor votes on picks; the share of picks they like should rise, then follow them."""
    page.route("**/api/**", lambda route: route.abort())
    page.goto(f"{site}/")
    shares = page.evaluate("""() => {
        const families = ['time on the water', 'ball games', 'quiet time in', 'going out', 'nature and sights'];
        const choices = [];
        families.forEach((family) => {
            for (let i = 0; i < 4; i++) choices.push({ name: `${family} ${i}`, family, group: family === 'quiet time in' ? 'Indoors' : 'Out', suited: true });
        });
        let seed = 7;
        const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
        const day = 24 * 3600 * 1000;
        const ctx = 'warm-dry-day';
        // The server's own random pick, when learning leaves it to chance
        const serverPick = (exclude) => choices.filter((c) => c.name !== exclude)[Math.floor(random() * (choices.length - 1))].name;
        const run = (likes, start, rounds) => {
            let shown = '';
            let hits = 0;
            for (let i = 0; i < rounds; i++) {
                const now = start + i * day / 4;
                const name = Learner.choose(choices, ctx, shown, random, now) || serverPick(shown);
                const choice = choices.find((c) => c.name === name);
                const liked = choice.family === likes;
                if (i >= rounds / 2) hits += liked;
                Learner.vote({ ...choice, ctx }, liked ? 1 : -1, 0, now);
                shown = name;
            }
            return hits / (rounds / 2);
        };
        const start = Date.now();
        const first = run('time on the water', start, 120);
        // Half a year later they've gone off the water and like ball games
        const second = run('ball games', start + 200 * day, 120);
        return [first, second];
    }""")
    # Chance alone gives one in five; learning should do much better, after a change too
    assert shares[0] > 0.5, shares
    assert shares[1] > 0.5, shares
    # ...but never only the favourite family: there's still exploring
    assert shares[0] < 0.97 and shares[1] < 0.97, shares


def test_the_docs_page_runs_swagger_ui_from_its_pinned_files(browser, site):
    """The one test that needs the network: Swagger UI comes from cdn.jsdelivr.net, and a
    wrong integrity hash would leave /docs blank while the other tests still pass."""
    with urllib.request.urlopen(f"{site}/docs") as response:
        html = response.read().decode()
    script = re.search(r'src="(https://cdn\.jsdelivr\.net/[^"]+)" integrity=', html).group(1)
    try:
        urllib.request.urlopen(script, timeout=10).close()
    except OSError:
        pytest.skip("cdn.jsdelivr.net can't be reached from here")
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    try:
        page.goto(f"{site}/docs")
        expect(page.locator(".opblock").first).to_be_visible(timeout=20000)
    finally:
        page.close()
    assert errors == []
