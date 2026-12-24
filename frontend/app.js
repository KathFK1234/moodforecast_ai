const API_BASE = '';  // Use same domain as frontend

const POPULAR_CITIES = ['Nairobi', 'Mombasa', 'Kisumu', 'Lagos', 'London', 'Tokyo', 'New York'];
const ACTIVITY_CHIP_COUNT = 9;
const LAST_LOCATION_KEY = 'moodforecast:lastLocation';
const SUBSCRIPTION_KEY = 'moodforecast:subscription';

// Line icons, drawn on a 24x24 grid
const CLOUD = '<path d="M7 18h10a4 4 0 0 0 .6-7.96A6 6 0 0 0 6.2 9.2 4.5 4.5 0 0 0 7 18z"/>';
const CLOUD_HIGH = '<path d="M7 15h10a4 4 0 0 0 .6-7.96A6 6 0 0 0 6.2 6.2 4.5 4.5 0 0 0 7 15z"/>';
const ICONS = {
    'clear-day': '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    'clear-night': '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a7 7 0 1 0 10.5 10.5z"/>',
    'partly-day': '<circle cx="8" cy="8" r="3"/><path d="M8 2v1.5M2 8h1.5M3.8 3.8l1 1M12.2 3.8l-1 1"/><path d="M9 20h8a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 8.3 12.3 3.9 3.9 0 0 0 9 20z"/>',
    'partly-night': '<path d="M11.5 3.5a4.5 4.5 0 0 0 5 5.9 4.5 4.5 0 0 1-5-5.900z"/><path d="M7 20h9a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 6.8 12.3 3.9 3.9 0 0 0 7 20z"/>',
    'cloudy': CLOUD,
    'fog': CLOUD_HIGH + '<path d="M5 18.5h14M7 21.5h10"/>',
    'drizzle': CLOUD_HIGH + '<path d="M9 18.5v.5M12 18.5v.5M15 18.5v.5M10.5 21.5v.5M13.5 21.5v.5"/>',
    'rain': CLOUD_HIGH + '<path d="M9 18l-1 3M13 18l-1 3M17 18l-1 3"/>',
    'snow': CLOUD_HIGH + '<path d="M9 19h.01M12 21h.01M15 19h.01M9 22.5h.01M15 22.5h.01"/>',
    'storm': CLOUD_HIGH + '<path d="M12.5 16.500l-2.5 3.500h3.500L11 23.5"/>',
    'search': '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
    'check': '<path d="M5 12.5l4.5 4.500L19 7.5"/>',
    'map': '<path d="M9 4L3 6.5v13.5L9 17.5l6 2.5 6-2.5V4l-6 2.5L9 4z"/><path d="M9 4v13.5M15 6.5V20"/>',
    'locate': '<circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="7.5"/><path d="M12 1.5v3M12 19.5v3M1.5 12h3M19.5 12h3"/>',
};

// Mood score bands, matching the backend's energy levels
function scoreLevel(score) {
    if (score >= 75) return 'high';
    if (score >= 50) return 'medium';
    if (score >= 25) return 'low';
    return 'verylow';
}

function icon(name) {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.cloudy}</svg>`;
}

// Map a condition description to an icon / theme family
function conditionKind(condition) {
    const c = (condition || '').toLowerCase();
    if (c.includes('thunder') || c.includes('storm')) return 'storm';
    if (c.includes('snow')) return 'snow';
    if (c.includes('drizzle')) return 'drizzle';
    if (c.includes('rain')) return 'rain';
    if (c.includes('fog')) return 'fog';
    if (c.includes('partly')) return 'partly';
    if (c.includes('cloud') || c.includes('overcast')) return 'cloudy';
    if (c.includes('clear') || c.includes('sunny')) return 'clear';
    return 'cloudy';
}

function conditionIcon(condition, isDay = true) {
    const kind = conditionKind(condition);
    if (kind === 'clear' || kind === 'partly') return icon(`${kind}-${isDay ? 'day' : 'night'}`);
    return icon(kind);
}

function applyTheme(condition, isDay) {
    const kind = conditionKind(condition);
    let theme = kind;
    if (kind === 'clear' || kind === 'partly') theme = isDay ? 'clear-day' : 'clear-night';
    else if (kind === 'drizzle') theme = 'rain';
    else if (!isDay) theme = `${kind}-night`;
    document.body.dataset.theme = theme;
}

const el = (id) => document.getElementById(id);

// Disable a button while its request runs. A disabled button loses keyboard focus and the
// browser doesn't give it back, which would send a keyboard user to the top of the page, so
// the returned function enables it again and puts focus back if it was there and nothing
// else has taken it since.
function holdButton(button) {
    const hadFocus = document.activeElement === button;
    button.disabled = true;
    return () => {
        button.disabled = false;
        const focusLost = !document.activeElement || document.activeElement === document.body;
        if (hadFocus && focusLost && button.isConnected && button.getClientRects().length) button.focus();
    };
}
const round = (value) => Math.round(value);
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

let searchToken = 0;  // Guards against a slow earlier search overwriting a newer one
let hasResults = false;
let currentLocation = '';  // The place the results on screen are for
let lastActivity = '';     // Re-asked when the place changes; empty means a random pick
let shownActivity = '';    // Left out of the next random pick
let activityToken = 0;
let currentWeather = null; // The weather on screen, which learned picks are judged in
let localChoices = null;   // What can be done at the current place, from /api/activities
let choicesReady = Promise.resolve(null);  // The request for localChoices, for picks made before it's back
let currentPick = null;    // The random pick on screen, for its 👍 / 👎
let currentPlace = null;   // Where the place on screen is, from /api/forecast, to show on the map

// Read the API's error message, whatever shape it comes in
async function errorMessage(response, fallback) {
    try {
        const body = await response.json();
        if (typeof body.detail === 'string') return body.detail;
        if (Array.isArray(body.detail) && body.detail.length) {
            return body.detail.map((d) => (d.msg || '').replace(/^Value error, /, '')).join(' ');
        }
    } catch (e) {
        // Not JSON - fall through
    }
    return fallback;
}

async function fetchJson(path, fallback) {
    let response;
    try {
        response = await fetch(`${API_BASE}${path}`);
    } catch (e) {
        throw new Error('Could not reach the server. Check your connection and try again.');
    }
    if (!response.ok) throw new Error(await errorMessage(response, fallback));
    return response.json();
}

// `record` adds the search to the browser history; Back and Forward pass false
async function handleSearch(location, record = true) {
    location = (location || '').trim();
    if (!location) {
        showError('Enter a location to search.');
        return;
    }

    const token = ++searchToken;
    hideError();
    showLoading(true);
    el('searchStatus').textContent = `Loading the weather for ${location}.`;
    const releaseSearch = holdButton(el('searchButton'));

    try {
        const encoded = encodeURIComponent(location);
        // Alongside the weather, so a learned pick can be made as soon as it's on screen
        const choicesRequest = fetchLocalActivities(location).catch(() => null);
        const [forecastData, wellbeingData] = await Promise.all([
            fetchJson(`/api/forecast/${encoded}`, 'Could not load the forecast.'),
            fetchJson(`/api/wellbeing/${encoded}`, 'Could not calculate wellbeing.'),
        ]);
        if (token !== searchToken) return;

        applyTheme(wellbeingData.weather.condition, wellbeingData.weather.is_day);
        displayWeather(forecastData);
        displayForecast(forecastData.daily || []);
        displayWellbeing(wellbeingData);

        el('subLocationInput').value = location;
        currentLocation = location;
        currentWeather = wellbeingData.weather;
        currentPlace = forecastData.lat == null ? null : { lat: forecastData.lat, lon: forecastData.lon };
        showPlaceOnMap();
        localChoices = null;
        choicesReady = choicesRequest;
        el('activityPlace').textContent = wellbeingData.location;
        showLocalActivities(choicesRequest);
        describePage(wellbeingData, location, record);
        if (lastActivity) askActivity(lastActivity);
        else surpriseMe();
        el('results').classList.remove('hidden');
        hasResults = true;
        replayReveal();
        highlightChip(location);
        el('searchStatus').textContent = `Showing the weather for ${wellbeingData.location}.`;
        try {
            localStorage.setItem(LAST_LOCATION_KEY, location);
        } catch (e) {
            // Storage unavailable (private mode) - not needed for the page to work
        }
    } catch (error) {
        if (token !== searchToken) return;
        el('searchStatus').textContent = '';
        showError(error.message || 'Something went wrong. Please try again.');
    } finally {
        if (token === searchToken) {
            showLoading(false);
            releaseSearch();
        }
    }
}

// Name the place in the tab title and the address, so the page can be bookmarked, shared and stepped back through
function describePage(data, location, record) {
    document.title = `${data.location}: ${round(data.weather.temp_c)}°C, ${data.weather.condition} · MoodForecast AI`;
    if (!record) return;
    const url = new URL(window.location.href);
    if (url.searchParams.get('q') === location) return;
    const firstResult = !hasResults;
    url.searchParams.set('q', location);
    // The first result replaces the bare address; later searches each get a history entry
    if (firstResult) window.history.replaceState(null, '', url);
    else window.history.pushState(null, '', url);
}

function displayWeather(data) {
    const weather = data.weather;
    const today = (data.daily || [])[0] || {};

    el('locationName').textContent = data.location;
    el('nowMeta').textContent = weather.is_day ? 'Right now · Daytime' : 'Right now · Night';
    el('nowIcon').innerHTML = conditionIcon(weather.condition, weather.is_day);
    el('tempValue').textContent = round(weather.temp_c);
    el('conditionValue').textContent = weather.condition;
    el('feelsValue').textContent = weather.feels_like_c == null
        ? ''
        : `Feels like ${round(weather.feels_like_c)}°`;

    el('humidityValue').textContent = `${round(weather.humidity)}%`;
    el('windValue').textContent = `${round(weather.wind_kph)} km/h`;
    el('rainValue').textContent = today.precipitation_chance == null ? '–' : `${round(today.precipitation_chance)}%`;
    el('uvValue').textContent = today.uv_index == null ? '–' : `${round(today.uv_index)} · ${uvLabel(today.uv_index)}`;
    el('sunriseValue').textContent = today.sunrise || '–';
    el('sunsetValue').textContent = today.sunset || '–';
}

function uvLabel(uv) {
    if (uv < 3) return 'Low';
    if (uv < 6) return 'Moderate';
    if (uv < 8) return 'High';
    if (uv < 11) return 'Very high';
    return 'Extreme';
}

function displayForecast(days) {
    const list = el('forecastList');
    list.innerHTML = '';

    const weekMin = Math.min(...days.map((d) => d.temp_min_c));
    const weekMax = Math.max(...days.map((d) => d.temp_max_c));
    const span = Math.max(weekMax - weekMin, 1);

    days.forEach((day, index) => {
        // Parse as local midnight so the weekday doesn't shift with the browser's timezone
        const date = new Date(day.date + 'T00:00:00');
        const label = index === 0 ? 'Today' : date.toLocaleDateString('en', { weekday: 'short' });
        const level = scoreLevel(day.mood_score);

        const li = document.createElement('li');
        li.className = 'day';
        li.style.setProperty('--i', index);
        li.title = [
            day.sunrise && day.sunset ? `Sunrise ${day.sunrise}, sunset ${day.sunset}` : '',
            day.uv_index == null ? '' : `UV index ${round(day.uv_index)} (${uvLabel(day.uv_index)})`,
        ].filter(Boolean).join(' · ');

        const dayEl = document.createElement('div');
        dayEl.className = 'day-name';
        dayEl.textContent = label;
        const dateEl = document.createElement('span');
        dateEl.className = 'day-date';
        dateEl.textContent = date.toLocaleDateString('en', { day: 'numeric', month: 'short' });
        dayEl.appendChild(dateEl);

        const condEl = document.createElement('div');
        condEl.className = 'day-cond';
        const iconEl = document.createElement('span');
        iconEl.className = 'day-icon';
        iconEl.innerHTML = conditionIcon(day.condition, true);
        const condText = document.createElement('span');
        condText.className = 'day-cond-text';
        condText.textContent = day.condition;
        condEl.append(iconEl, condText);

        const rainEl = document.createElement('div');
        rainEl.className = 'day-rain';
        rainEl.textContent = day.precipitation_chance == null ? '' : `${round(day.precipitation_chance)}%`;
        if (day.precipitation_chance != null) {
            // aria-label needs a role: a plain div's label is ignored
            rainEl.setAttribute('role', 'img');
            rainEl.setAttribute('aria-label', `${round(day.precipitation_chance)}% chance of rain or snow at some point`);
        }

        const tempEl = document.createElement('div');
        tempEl.className = 'day-temp';
        const minEl = document.createElement('span');
        minEl.className = 'temp-min';
        minEl.textContent = `${round(day.temp_min_c)}°`;
        const track = document.createElement('span');
        track.className = 'temp-track';
        const range = document.createElement('span');
        range.className = 'temp-range';
        range.style.left = `${((day.temp_min_c - weekMin) / span) * 100}%`;
        range.style.width = `${Math.max(((day.temp_max_c - day.temp_min_c) / span) * 100, 6)}%`;
        track.appendChild(range);
        const maxEl = document.createElement('span');
        maxEl.className = 'temp-max';
        maxEl.textContent = `${round(day.temp_max_c)}°`;
        tempEl.append(minEl, track, maxEl);

        const moodEl = document.createElement('div');
        moodEl.className = 'day-mood';
        moodEl.dataset.level = level;
        const meter = document.createElement('span');
        meter.className = 'mood-meter';
        const fill = document.createElement('span');
        fill.className = 'mood-meter-fill';
        fill.style.width = `${day.mood_score}%`;
        meter.appendChild(fill);
        const scoreEl = document.createElement('span');
        scoreEl.className = 'day-score';
        scoreEl.textContent = day.mood_score;
        const moodLabel = document.createElement('span');
        moodLabel.className = 'day-mood-label';
        moodLabel.textContent = day.mood_label;
        moodEl.append(scoreEl, meter, moodLabel);

        li.append(dayEl, condEl, rainEl, tempEl, moodEl);
        list.appendChild(li);
    });

    el('forecastSection').classList.toggle('hidden', days.length === 0);
}

function displayWellbeing(data) {
    const level = scoreLevel(data.mood_score);

    // Gauge
    const gauge = el('gauge');
    gauge.dataset.level = level;
    const fill = el('gaugeFill');
    const circumference = 2 * Math.PI * 52;
    fill.style.strokeDasharray = circumference;
    fill.style.strokeDashoffset = circumference;
    // Force a reflow so the ring animates from empty each time
    fill.getBoundingClientRect();
    fill.style.strokeDashoffset = circumference * (1 - data.mood_score / 100);
    el('gaugeLabel').textContent = `Mood score ${data.mood_score} out of 100`;
    countUp(el('moodScore'), data.mood_score);

    el('moodLabel').textContent = data.mood_label;

    setBadge(el('energyBadge'), `${data.energy_level} energy`, level);
    const riskLevel = { Minimal: 'high', Low: 'medium', Moderate: 'low', High: 'verylow' }[data.risk_level] || 'medium';
    // About the weather, not a reading of the person looking at it
    const riskText = {
        Minimal: 'Weather unlikely to dampen mood',
        Low: 'Weather has little effect on mood',
        Moderate: 'Weather may dampen mood',
        High: 'Weather likely to dampen mood',
    }[data.risk_level] || 'Weather has little effect on mood';
    setBadge(el('riskBadge'), riskText, riskLevel);

    // Summary
    const summary = el('aiSummaryDiv');
    summary.textContent = data.ai_summary || '';
    summary.classList.toggle('hidden', !data.ai_summary);

    // Why this score
    const factors = el('factorsList');
    factors.innerHTML = '';
    factors.appendChild(factorRow('Baseline', data.baseline_score, true));
    (data.factors || []).forEach((factor) => factors.appendChild(factorRow(factor.label, factor.delta, false)));
    if (!(data.factors || []).length) {
        const none = document.createElement('li');
        none.className = 'factor-none';
        none.textContent = 'Nothing in the current conditions moves the score.';
        factors.appendChild(none);
    }

    // Recommendations
    const recList = el('recommendationsList');
    recList.innerHTML = '';
    data.recommendations.forEach((rec) => {
        const li = document.createElement('li');
        li.textContent = rec;
        recList.appendChild(li);
    });

    displayCuriosity(data.curiosity || []);
}

// Questions about other places; tapping one searches that place
function displayCuriosity(prompts) {
    const list = el('curiosityList');
    list.innerHTML = '';
    prompts.forEach((prompt) => {
        const li = document.createElement('li');
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'curiosity-prompt';
        const question = document.createElement('span');
        question.textContent = prompt.question;
        const place = document.createElement('span');
        place.className = 'curiosity-place';
        place.textContent = `${prompt.location} →`;
        button.append(question, place);
        button.addEventListener('click', () => searchPlace(prompt.location));
        li.appendChild(button);
        list.appendChild(li);
    });
    el('curiositySection').classList.toggle('hidden', prompts.length === 0);
}

// The town at a point, from the server. The point is rounded to about 1 km here first,
// so the exact position never leaves the browser, and it travels in the request body,
// so it never appears in an address or a log.
async function placeAt(lat, lon) {
    const point = { lat: Math.round(lat * 100) / 100, lon: Math.round(lon * 100) / 100 };
    let response;
    try {
        response = await fetch(`${API_BASE}/api/place`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(point),
        });
    } catch (e) {
        throw new Error('Could not reach the server. Check your connection and try again.');
    }
    if (!response.ok) throw new Error(await errorMessage(response, "Couldn't find a place there. Try searching instead."));
    return response.json();
}

const LOCATION_ERRORS = {
    1: "Location access is off for this site. Allow it in your browser's settings, or search for a place.",
    2: "Your location isn't available right now. Search for a place instead.",
    3: 'Finding your location took too long. Try again, or search for a place.',
};

// Only when asked: the browser asks the visitor's permission, then the forecast for the town they're in
function useMyLocation() {
    if (!window.isSecureContext) {
        showError('Your location can only be used over a secure (https) connection. Search for a place instead.');
        return;
    }
    if (!navigator.geolocation) {
        showError("This browser can't share your location. Search for a place instead.");
        return;
    }
    const button = el('locateButton');
    if (button.classList.contains('is-busy')) return;
    hideError();
    button.classList.add('is-busy');
    button.setAttribute('aria-busy', 'true');
    el('searchStatus').textContent = 'Finding your location.';
    const done = () => {
        button.classList.remove('is-busy');
        button.removeAttribute('aria-busy');
    };
    navigator.geolocation.getCurrentPosition(
        async (position) => {
            try {
                const place = await placeAt(position.coords.latitude, position.coords.longitude);
                done();
                el('locationInput').value = place.label;
                handleSearch(place.label);
            } catch (error) {
                done();
                el('searchStatus').textContent = '';
                showError(error.message);
            }
        },
        (error) => {
            done();
            el('searchStatus').textContent = '';
            showError(LOCATION_ERRORS[error.code] || LOCATION_ERRORS[2]);
        },
        // A town-level answer is all that's needed, so a recent, rough position is fine
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 10 * 60 * 1000 }
    );
}

// The map: Leaflet (self-hosted) and OpenStreetMap's tiles load only when it is first
// opened, to keep the page light. A tap finds the town there and shows a short summary.
const LEAFLET_VERSION = '1.9.4';
const MAP_PICK_GAP_MS = 1000;  // Taps closer together than this are ignored, to spare the map services
const MAP_START_ZOOM = 8;
let leafletLoading = null;
let map = null;
let placeMarker = null;  // The place on screen
let pickMarker = null;   // The town found at the last tap
let mapBusy = false;
let lastMapPick = 0;

function loadFile(tag, attributes) {
    return new Promise((resolve, reject) => {
        const node = document.createElement(tag);
        Object.assign(node, attributes, { onload: resolve, onerror: reject });
        document.head.appendChild(node);
    });
}

function loadLeaflet() {
    if (window.L) return Promise.resolve();
    if (!leafletLoading) {
        leafletLoading = Promise.all([
            loadFile('link', { rel: 'stylesheet', href: `leaflet.css?v=${LEAFLET_VERSION}` }),
            loadFile('script', { src: `leaflet.js?v=${LEAFLET_VERSION}` }),
        ]).catch(() => {
            leafletLoading = null;
            throw new Error("The map couldn't load. Check your connection, or search for a place instead.");
        });
    }
    return leafletLoading;
}

async function openMap() {
    el('mapButton').setAttribute('aria-expanded', 'true');
    el('mapPanel').classList.remove('hidden');
    try {
        await loadLeaflet();
    } catch (error) {
        closeMap(false);
        showError(error.message);
        return;
    }
    if (el('mapPanel').classList.contains('hidden')) return;  // Closed while loading
    if (!map) createMap();
    else map.invalidateSize();
    showPlaceOnMap(true);
}

function closeMap(returnFocus = true) {
    el('mapButton').setAttribute('aria-expanded', 'false');
    el('mapPanel').classList.add('hidden');
    if (map) map.closePopup();
    if (returnFocus) el('mapButton').focus();
}

function createMap() {
    // A tap while a place is being found is ignored rather than closing its pop-up;
    // each new pick replaces the pop-up, and its × and Escape still close it
    map = L.map('map', {
        worldCopyJump: true,
        minZoom: 2,
        maxZoom: 12,
        closePopupOnClick: false,
        // Still when the visitor's system asks for reduced motion
        zoomAnimation: !reducedMotion,
        fadeAnimation: !reducedMotion,
        markerZoomAnimation: !reducedMotion,
        inertia: !reducedMotion,
    });
    map.attributionControl.setPrefix('<a href="https://leafletjs.com" target="_blank" rel="noopener">Leaflet</a>');
    // OpenStreetMap's tile policy asks for the site's address as the Referer; the page
    // sends none anywhere else, so these images send its origin and nothing more
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19,
        referrerPolicy: 'strict-origin',
        attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
    }).addTo(map);
    map.on('click', (event) => pickOnMap(event.latlng, false));
    // The tapped town's dot goes with its pop-up, so only the place on screen stays marked
    map.on('popupclose', () => {
        if (pickMarker) pickMarker.remove();
        pickMarker = null;
    });
    map.getContainer().addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && event.target === map.getContainer()) {
            event.preventDefault();
            pickOnMap(map.getCenter(), true);
        } else if (event.key === 'Escape' && event.target.closest('.leaflet-popup')) {
            // Leaflet only does this while the map itself has focus; from inside the pop-up,
            // close it and put focus back on the map
            map.closePopup();
            map.getContainer().focus();
        }
    });
    map.setView(currentPlace ? [currentPlace.lat, currentPlace.lon] : [0, 20], currentPlace ? MAP_START_ZOOM : 2);
}

function dot(latlng, fill, kind) {
    return L.circleMarker(latlng, {
        radius: 8, color: '#ffffff', weight: 3, fillColor: fill, fillOpacity: 1, interactive: false, className: `map-dot-${kind}`,
    });
}

// Mark the place on screen, and bring it into view when asked
function showPlaceOnMap(recentre = false) {
    if (!map || !currentPlace) return;
    const at = [currentPlace.lat, currentPlace.lon];
    if (placeMarker) placeMarker.setLatLng(at);
    else placeMarker = dot(at, '#3987e5', 'place').addTo(map);
    if (recentre || !map.getBounds().contains(at)) map.setView(at, Math.max(map.getZoom(), MAP_START_ZOOM), { animate: !reducedMotion });
}

function popupMessage(text) {
    const node = document.createElement('p');
    node.className = 'map-popup-note';
    node.textContent = text;
    return node;
}

// The town, its weather and mood in a line each, and one way on: the full forecast
function popupSummary(place, data) {
    const box = document.createElement('div');
    box.className = 'map-popup';
    const name = document.createElement('p');
    name.className = 'map-popup-place';
    name.textContent = [place.name, place.country].filter(Boolean).join(', ');
    const weather = document.createElement('p');
    weather.className = 'map-popup-weather';
    const glyph = document.createElement('span');
    glyph.className = 'map-popup-icon';
    glyph.innerHTML = conditionIcon(data.weather.condition, data.weather.is_day);
    weather.append(glyph, `${data.weather.condition} · ${round(data.weather.temp_c)}°C`);
    const mood = document.createElement('p');
    mood.className = 'map-popup-mood';
    mood.dataset.level = scoreLevel(data.mood_score);
    mood.textContent = `Mood ${data.mood_score} · ${data.mood_label}`;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'map-popup-button';
    button.textContent = 'See full forecast';
    button.addEventListener('click', () => {
        closeMap();
        searchPlace(place.label);
    });
    box.append(name, weather, mood, button);
    return box;
}

async function pickOnMap(latlng, fromKeyboard) {
    const now = Date.now();
    if (mapBusy || now - lastMapPick < MAP_PICK_GAP_MS) return;
    mapBusy = true;
    lastMapPick = now;
    const point = latlng.wrap();
    const status = el('mapStatus');
    // Kept clear of the zoom buttons in the top left corner
    const popup = L.popup({ maxWidth: 260, autoPanPaddingTopLeft: [60, 16], autoPanPaddingBottomRight: [16, 16] })
        .setLatLng(point)
        .setContent(popupMessage('Finding the place…'))
        .openOn(map);
    status.textContent = 'Finding the place.';
    try {
        const place = await placeAt(point.lat, point.lng);
        const data = await fetchJson(`/api/wellbeing/${encodeURIComponent(place.label)}`, "Couldn't load the weather there.");
        if (!map.hasLayer(popup)) return;  // Closed meanwhile
        const at = [place.lat, place.lon];
        if (pickMarker) pickMarker.setLatLng(at);
        else pickMarker = dot(at, '#ffffff', 'pick').addTo(map);
        popup.setLatLng(at).setContent(popupSummary(place, data));
        status.textContent = `${place.name}: ${data.weather.condition}, ${round(data.weather.temp_c)}°C, mood ${data.mood_score}, ${data.mood_label}. The pop-up has a button to see the full forecast.`;
        if (fromKeyboard) popup.getElement().querySelector('.map-popup-button').focus();
    } catch (error) {
        if (map.hasLayer(popup)) popup.setContent(popupMessage(error.message));
        status.textContent = error.message;
    } finally {
        mapBusy = false;
    }
}

// Search a suggested place, by default bringing the results back into view
function searchPlace(place, scrollToTop = true) {
    el('locationInput').value = place;
    if (scrollToTop) window.scrollTo({ top: 0, behavior: reducedMotion ? 'auto' : 'smooth' });
    return handleSearch(place);
}

// Offer matching places under a location field as the user types
function attachSuggestions(input, onPick) {
    const box = document.createElement('ul');
    box.className = 'suggestions hidden';
    box.id = `${input.id}Suggestions`;
    box.setAttribute('role', 'listbox');
    input.parentElement.appendChild(box);
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', box.id);
    input.setAttribute('aria-expanded', 'false');

    let timer = null;
    let token = 0;
    let items = [];
    let active = -1;

    function close() {
        token++;  // Drop any lookup still in flight
        clearTimeout(timer);
        items = [];
        active = -1;
        box.classList.add('hidden');
        box.innerHTML = '';
        input.setAttribute('aria-expanded', 'false');
        input.removeAttribute('aria-activedescendant');
    }

    function pick(item) {
        input.value = item.label;
        close();
        if (onPick) onPick(item.label);
    }

    function setActive(index) {
        active = index;
        [...box.children].forEach((option, i) => {
            option.classList.toggle('is-active', i === active);
            option.setAttribute('aria-selected', i === active ? 'true' : 'false');
        });
        if (active >= 0) input.setAttribute('aria-activedescendant', box.children[active].id);
        else input.removeAttribute('aria-activedescendant');
    }

    function render(list) {
        items = list;
        active = -1;
        box.innerHTML = '';
        items.forEach((item, index) => {
            const option = document.createElement('li');
            option.id = `${box.id}-${index}`;
            option.setAttribute('role', 'option');
            const name = document.createElement('span');
            name.className = 'suggestion-name';
            name.textContent = item.name;
            const where = document.createElement('span');
            where.className = 'suggestion-where';
            where.textContent = [item.region !== item.name ? item.region : null, item.country].filter(Boolean).join(', ');
            option.append(name, where);
            // mousedown, so the pick lands before the field loses focus
            option.addEventListener('mousedown', (event) => {
                event.preventDefault();
                pick(item);
            });
            box.appendChild(option);
        });
        box.classList.toggle('hidden', items.length === 0);
        input.setAttribute('aria-expanded', items.length ? 'true' : 'false');
    }

    input.addEventListener('input', () => {
        const query = input.value.trim();
        if (query.length < 2) {
            close();
            return;
        }
        clearTimeout(timer);
        const current = ++token;
        timer = setTimeout(async () => {
            try {
                const list = await fetchJson(`/api/locations?q=${encodeURIComponent(query)}`, '');
                if (current === token) render(list);
            } catch (e) {
                // Suggestions are optional - typing a place still works without them
            }
        }, 250);
    });

    input.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
            close();
        } else if (!items.length) {
            return;
        } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            setActive((active + 1) % items.length);
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            setActive(active <= 0 ? items.length - 1 : active - 1);
        } else if (event.key === 'Enter' && active >= 0) {
            event.preventDefault();
            pick(items[active]);
        } else if (event.key === 'Enter') {
            close();
        }
    });

    input.addEventListener('blur', close);
}

// Ask whether the weather at the current place suits an activity
function askActivity(question) {
    question = (question || '').trim();
    if (!question) {
        showNotice(el('activityError'), 'Type something you would like to do.', true);
        return;
    }
    if (!currentLocation) return;

    lastActivity = question;
    loadActivity(
        `/api/activity/${encodeURIComponent(currentLocation)}?activity=${encodeURIComponent(question)}`,
        'Could not check that activity.'
    );
}

// Pick something that the weather at the current place suits: one this visitor is
// likely to enjoy once they've voted on a few picks, otherwise at random. The server
// takes the learned choice only if its rules allow it right now.
async function surpriseMe() {
    if (!currentLocation) return;

    lastActivity = '';
    el('activityInput').value = '';
    const place = currentLocation;
    const choices = await choicesReady;
    // A newer search or question has taken over while the choices were on their way
    if (place !== currentLocation || lastActivity) return;
    const ctx = currentWeather ? Learner.context(currentWeather) : '';
    const chosen = ctx ? Learner.choose(choices, ctx, shownActivity) : null;
    let path = `/api/random-activity/${encodeURIComponent(currentLocation)}?exclude=${encodeURIComponent(shownActivity)}`;
    if (chosen) path += `&choose=${encodeURIComponent(chosen)}`;
    loadActivity(path, 'Could not pick an activity.', { ctx, chosen });
}

async function loadActivity(path, fallback, pick = null) {
    const error = el('activityError');
    const buttons = [el('activityButton'), el('surpriseButton')];
    const token = ++activityToken;
    error.classList.add('hidden');
    const releases = buttons.map(holdButton);
    el('activityResult').classList.add('is-refreshing');

    try {
        const data = await fetchJson(path, fallback);
        if (token !== activityToken) return;
        shownActivity = data.activity;
        displayActivity(data);
        showPickFeedback(data, pick);
    } catch (e) {
        if (token !== activityToken) return;
        el('activityResult').classList.add('hidden');
        showNotice(error, e.message, true);
    } finally {
        if (token === activityToken) {
            releases.forEach((release) => release());
            el('activityResult').classList.remove('is-refreshing');
        }
    }
}

function displayActivity(data) {
    const verdict = {
        go: ['Go for it', 'high'],
        maybe: ['With a little care', 'low'],
        skip: ['Not right now', 'verylow'],
    }[data.verdict] || ['', 'medium'];
    setBadge(el('activityVerdict'), verdict[0], verdict[1]);
    el('activityHeadline').textContent = data.headline;

    const reasons = el('activityReasons');
    reasons.innerHTML = '';
    data.reasons.forEach((reason) => {
        const li = document.createElement('li');
        li.textContent = reason;
        reasons.appendChild(li);
    });

    const suggestion = el('activitySuggestion');
    suggestion.textContent = data.suggestion || '';
    suggestion.classList.toggle('hidden', !data.suggestion);

    // Other places to try the same question
    el('activityCuriosity').textContent = data.curiosity.question;
    const places = el('activityPlaces');
    places.innerHTML = '';
    data.curiosity.places.forEach((place) => {
        places.appendChild(chipButton(place, () => searchPlace(place, false)));
    });

    el('activityResult').classList.remove('hidden');
}

// The 👍 / 👎 row under a random pick, with a line on why it was picked when learning chose it
function showPickFeedback(data, pick) {
    currentPick = null;
    el('pickFeedback').classList.toggle('hidden', !pick);
    el('pickWhy').classList.add('hidden');
    el('pickThanks').textContent = '';
    setVoteButtons(0);
    if (pick) {
        const choice = (localChoices || []).find((c) => c.name === data.activity) || { name: data.activity, family: '' };
        currentPick = { name: data.activity, family: choice.family || '', ctx: pick.ctx, vote: 0 };
        // Only when the server took the learned choice: otherwise it was a plain random pick
        const why = pick.chosen === data.activity ? Learner.reason(choice, pick.ctx) : '';
        el('pickWhyText').textContent = why;
        el('pickWhy').classList.toggle('hidden', !why);
    }
    showPickMemory();
}

function setVoteButtons(vote) {
    el('likeButton').setAttribute('aria-pressed', String(vote === 1));
    el('dislikeButton').setAttribute('aria-pressed', String(vote === -1));
}

// Tapping the same vote again takes it back
function votePick(value) {
    if (!currentPick || !currentPick.ctx) return;
    const next = currentPick.vote === value ? 0 : value;
    Learner.vote(currentPick, next, currentPick.vote);
    currentPick.vote = next;
    setVoteButtons(next);
    el('pickThanks').textContent = {
        1: "Noted: you'll see more like this.",
        '-1': "Noted: you'll see less of this.",
        0: '',
    }[next];
    showPickMemory();
}

// Where the learning lives, and a way to forget it: shown once there is something learned
function showPickMemory() {
    el('pickMemory').classList.toggle('hidden', el('pickFeedback').classList.contains('hidden') || !Learner.hasLearned());
}

function forgetLearning() {
    Learner.forget();
    if (currentPick) currentPick.vote = 0;
    setVoteButtons(0);
    el('pickWhy').classList.add('hidden');
    el('pickThanks').textContent = 'Forgotten. Picks are random again.';
    showPickMemory();
    // The button has gone, so keep keyboard focus nearby
    el('likeButton').focus();
}

function chipButton(text, onClick) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'chip';
    chip.textContent = text;
    chip.addEventListener('click', onClick);
    return chip;
}

function factorRow(label, value, isBaseline) {
    const li = document.createElement('li');
    li.className = 'factor';

    const name = document.createElement('span');
    name.className = 'factor-name';
    name.textContent = label;

    const bar = document.createElement('span');
    bar.className = 'factor-bar';
    if (!isBaseline) {
        const fill = document.createElement('span');
        fill.className = `factor-fill ${value >= 0 ? 'is-up' : 'is-down'}`;
        // Largest single factor is ±20, which fills one half of the bar
        fill.style.width = `${Math.min(Math.abs(value) / 20, 1) * 50}%`;
        bar.appendChild(fill);
    } else {
        bar.classList.add('is-empty');
    }

    const amount = document.createElement('span');
    amount.className = 'factor-value';
    amount.textContent = isBaseline ? value : `${value > 0 ? '+' : '−'}${Math.abs(value)}`;

    li.append(name, bar, amount);
    return li;
}

function setBadge(badge, text, level) {
    badge.className = `badge level-${level}`;
    badge.textContent = text;
}

function countUp(node, target) {
    if (reducedMotion) {
        node.textContent = target;
        return;
    }
    const start = performance.now();
    const duration = 900;
    function frame(now) {
        const progress = Math.min((now - start) / duration, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        node.textContent = Math.round(target * eased);
        if (progress < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
}

// Restart the entrance animation for each new result
function replayReveal() {
    document.querySelectorAll('.reveal').forEach((node, index) => {
        node.style.setProperty('--i', index);
        node.classList.remove('is-in');
        node.getBoundingClientRect();
        node.classList.add('is-in');
    });
}

async function handleSubscribe(event) {
    event.preventDefault();

    const email = el('emailInput').value.trim();
    const location = el('subLocationInput').value.trim();
    const activity = el('activitySelect').value || null;
    const msg = el('subscribeMessage');

    el('emailInput').setAttribute('aria-invalid', String(!email));
    el('subLocationInput').setAttribute('aria-invalid', String(!location));
    if (!email || !location) {
        showNotice(msg, 'Enter an email address and a location.', true);
        el(email ? 'subLocationInput' : 'emailInput').focus();
        return;
    }

    const btn = el('subscribeBtn');
    const releaseButton = holdButton(btn);
    btn.textContent = 'Subscribing…';

    try {
        let res;
        try {
            res = await fetch(`${API_BASE}/api/subscribe`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, location, activity })
            });
        } catch (e) {
            throw new Error('Could not reach the server. Check your connection and try again.');
        }

        if (!res.ok) throw new Error(await errorMessage(res, 'Subscription failed. Please try again.'));

        const data = await res.json();
        if (data.status === 'already_sent') {
            showNotice(
                msg,
                `We emailed a confirmation link to ${data.email} a few minutes ago. If you don't see it, check your spam folder. Use that one, or try again in 10 minutes to change the details.`,
                false
            );
            return;
        }
        if (!data.confirmation_sent) {
            throw new Error("We couldn't send the confirmation email just now. Please try again in a few minutes.");
        }
        const about = data.activity ? `how the weather suits ${data.activity}` : 'a new activity to try';
        showNotice(
            msg,
            `Almost there: we've emailed a link to ${data.email}. If you don't see it, check your spam folder. Once you confirm, you'll get a daily email for ${data.location} with ${about}.`,
            false
        );
    } catch (error) {
        showNotice(msg, error.message, true);
    } finally {
        btn.textContent = 'Subscribe';
        releaseButton();
    }
}

async function postUnsubscribe(token) {
    let res;
    try {
        res = await fetch(`${API_BASE}/api/unsubscribe/${encodeURIComponent(token)}`, { method: 'POST' });
    } catch (e) {
        throw new Error('Could not reach the server. Check your connection and try again.');
    }
    if (!res.ok) throw new Error(await errorMessage(res, 'Could not unsubscribe. Please try again.'));
    return res.json();
}

// The subscription made in this browser, so it can be cancelled from here
function savedSubscription() {
    try {
        return JSON.parse(localStorage.getItem(SUBSCRIPTION_KEY));
    } catch (e) {
        return null;
    }
}

function rememberSubscription(subscription) {
    try {
        if (subscription) localStorage.setItem(SUBSCRIPTION_KEY, JSON.stringify(subscription));
        else localStorage.removeItem(SUBSCRIPTION_KEY);
    } catch (e) {
        // Storage unavailable - the link in each email still unsubscribes
    }
    showSubscription(subscription);
}

function showSubscription(subscription) {
    const status = el('subscriptionStatus');
    status.classList.toggle('hidden', !subscription);
    if (subscription) {
        status.textContent = `You're subscribed: daily alerts for ${subscription.location} go to ${subscription.email}.`;
    }
}

// Open the unsubscribe pop-up, starting from the address this browser subscribed with
function openOptOut() {
    const saved = savedSubscription();
    el('optOutEmail').value = (saved && saved.email) || el('emailInput').value.trim();
    el('optOutForm').classList.remove('hidden');
    el('optOutMessage').classList.add('hidden');
    el('optOutDialog').showModal();
    el('optOutEmail').focus();
}

// Unsubscribe straight away if this browser made the subscription; otherwise
// email a link, so nobody can unsubscribe an address that isn't theirs
async function handleOptOut(event) {
    event.preventDefault();
    const email = el('optOutEmail').value.trim();
    const msg = el('optOutMessage');
    if (!email) {
        showNotice(msg, 'Enter the email address you subscribed with.', true);
        return;
    }

    const releaseButton = holdButton(el('optOutBtn'));
    try {
        const saved = savedSubscription();
        // Only subscriptions saved before email confirmation have a token here
        if (saved && saved.token && saved.email === email.toLowerCase()) {
            const data = await postUnsubscribe(saved.token);
            rememberSubscription(null);
            el('subscribeMessage').classList.add('hidden');  // The "Subscribed" confirmation no longer holds
            showNotice(msg, `${data.email} has been unsubscribed. You won't get any more daily alerts.`, false);
        } else {
            let res;
            try {
                res = await fetch(`${API_BASE}/api/unsubscribe-link`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ email })
                });
            } catch (e) {
                throw new Error('Could not reach the server. Check your connection and try again.');
            }
            if (!res.ok) throw new Error(await errorMessage(res, 'Could not unsubscribe. Please try again.'));
            showNotice(msg, `Check your inbox and spam folder. If ${email} is subscribed, we've sent a link to finish unsubscribing.`, false);
        }
        el('optOutForm').classList.add('hidden');
        // The form's button has gone, so focus would leave the dialog: Close is what's left to do
        el('optOutClose').focus();
    } catch (error) {
        showNotice(msg, error.message, true);
    } finally {
        releaseButton();
    }
}

// Opened from a confirmation email: ask before confirming, so a mail scanner
// opening the link can't confirm for someone
function showConfirmPrompt(token) {
    const banner = el('emailLinkBanner');
    const text = document.createElement('span');
    text.textContent = 'Start your daily MoodForecast emails?';
    const confirm = document.createElement('button');
    confirm.type = 'button';
    confirm.className = 'banner-button';
    confirm.textContent = 'Yes, start my alerts';
    confirm.addEventListener('click', async () => {
        const releaseConfirm = holdButton(confirm);
        try {
            let res;
            try {
                res = await fetch(`${API_BASE}/api/confirm/${encodeURIComponent(token)}`, { method: 'POST' });
            } catch (e) {
                throw new Error('Could not reach the server. Check your connection and try again.');
            }
            if (!res.ok) {
                const failure = new Error(await errorMessage(res, 'Could not confirm. Please try again.'));
                // An unknown, used or expired link can't succeed by asking again
                failure.final = res.status === 404;
                throw failure;
            }
            const data = await res.json();
            banner.className = 'notice notice-success';
            // The button goes, so keep the reader's place on the message instead
            banner.tabIndex = -1;
            banner.focus();
            banner.textContent = `Confirmed. ${data.email} will get a daily email for ${data.location}, starting with the next one due. If they land in spam, mark them as not spam.`;
            rememberSubscription({ email: data.email, location: data.location });
        } catch (error) {
            // The token has left the address, so this button is the only way to try again
            banner.className = 'notice notice-error';
            text.textContent = error.message;
            if (error.final) {
                // The button goes, so keep the reader's place on the message, as on success
                banner.tabIndex = -1;
                banner.focus();
                confirm.remove();
            } else {
                releaseConfirm();
            }
        }
    });
    banner.append(text, confirm);
    banner.classList.remove('hidden');
}

// Opened from an email's unsubscribe link: ask before unsubscribing
function showUnsubscribePrompt(token) {
    const prompt = el('optOutPrompt');
    const confirm = el('optOutConfirm');
    const msg = el('optOutMessage');
    el('optOutForm').classList.add('hidden');
    prompt.classList.remove('hidden');
    confirm.classList.remove('hidden');
    confirm.addEventListener('click', async () => {
        const releaseConfirm = holdButton(confirm);
        try {
            const data = await postUnsubscribe(token);
            prompt.classList.add('hidden');
            confirm.classList.add('hidden');
            showNotice(msg, `${data.email} has been unsubscribed. No more daily alerts will be sent.`, false);
            el('optOutClose').focus();
            const saved = savedSubscription();
            if (saved && saved.email === data.email) rememberSubscription(null);
        } catch (error) {
            showNotice(msg, error.message, true);
        } finally {
            releaseConfirm();
        }
    });
    el('optOutDialog').showModal();
}

// Closing puts the pop-up back to the form, in case the email link's prompt was showing
function resetOptOut() {
    el('optOutPrompt').classList.add('hidden');
    el('optOutConfirm').classList.add('hidden');
}

// The activities that are practical at a place, local favourites first
function fetchLocalActivities(location) {
    return fetchJson(`/api/activities/${encodeURIComponent(location)}`, '');
}

// After a search: quick picks for the place, and the same choices in the subscription form
async function showLocalActivities(request) {
    const token = searchToken;
    const choices = await request;
    // Quick picks are optional - typing a question still works without them
    if (token !== searchToken || !choices) return;
    localChoices = choices;
    renderActivityChips(choices);
    fillActivityChoices(choices);
}

// A few local favourites, then a different handful of the rest on each visit.
// Once this visitor has voted on some picks, the ones they're likely to enjoy tend to come first.
function renderActivityChips(choices) {
    let ordered = currentWeather ? Learner.rank(choices, Learner.context(currentWeather)) : null;
    if (!ordered) {
        const favourites = choices.filter((choice) => choice.favourite).slice(0, 3);
        const rest = choices.filter((choice) => !favourites.includes(choice)).sort(() => Math.random() - 0.5);
        ordered = favourites.concat(rest);
    }
    const chips = el('activityChips');
    chips.innerHTML = '';
    ordered.slice(0, ACTIVITY_CHIP_COUNT).forEach((choice) => {
        chips.appendChild(chipButton(choice.prompt, () => {
            el('activityInput').value = choice.prompt;
            askActivity(choice.prompt);
        }));
    });
}

// Offer only what can be done at the subscription's location, keeping the current choice if it still fits.
// Local favourites come first, then the rest grouped by kind.
function fillActivityChoices(choices) {
    const select = el('activitySelect');
    const chosen = select.value;
    while (select.children.length > 1) select.lastChild.remove();
    const groups = new Map([['Popular here', []]]);
    choices.forEach((choice) => {
        const group = choice.favourite ? 'Popular here' : (choice.group || 'More');
        if (!groups.has(group)) groups.set(group, []);
        groups.get(group).push(choice);
    });
    groups.forEach((members, label) => {
        if (!members.length) return;
        const optgroup = document.createElement('optgroup');
        optgroup.label = label;
        members.forEach((choice) => {
            const option = document.createElement('option');
            option.value = choice.name;
            option.textContent = choice.name.charAt(0).toUpperCase() + choice.name.slice(1);
            optgroup.appendChild(option);
        });
        select.appendChild(optgroup);
    });
    select.value = choices.some((choice) => choice.name === chosen) ? chosen : '';
}

// Without email the subscription could never be confirmed, so say so before anyone fills the form in
async function checkAlertsAvailable() {
    try {
        const status = await fetchJson('/api/alerts', '');
        if (status.available) return;
    } catch (e) {
        return;  // Unknown - leave the form usable; subscribing gives its own answer
    }
    el('subscribeForm').querySelectorAll('input, select, button').forEach((control) => {
        control.disabled = true;
    });
    const msg = el('subscribeMessage');
    msg.className = 'notice notice-info';
    msg.textContent = "Daily email alerts aren't available at the moment. Please check back soon.";
}

// The subscription's location was changed by hand: refresh its activity choices
async function loadActivityChoices(location) {
    location = (location || '').trim();
    if (!location) return;
    try {
        const choices = await fetchLocalActivities(location);
        if (el('subLocationInput').value.trim() === location) fillActivityChoices(choices);
    } catch (e) {
        // An unknown place is reported when subscribing
    }
}

function showNotice(node, text, isError) {
    node.className = `notice ${isError ? 'notice-error' : 'notice-success'}`;
    node.textContent = text;
}

function showLoading(show) {
    // First load shows placeholders; later searches dim the current results instead
    el('loadingState').classList.toggle('hidden', !show || hasResults);
    el('results').classList.toggle('is-refreshing', show && hasResults);
}

function hideError() {
    el('errorState').classList.add('hidden');
}

function showError(message) {
    const node = el('errorState');
    node.textContent = message;
    node.classList.remove('hidden');
    // A search started from further down the page would otherwise fail out of sight
    const box = node.getBoundingClientRect();
    if (box.top < 0 || box.bottom > window.innerHeight) {
        node.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'center' });
    }
}

function highlightChip(location) {
    document.querySelectorAll('#cityChips .chip').forEach((chip) => {
        const current = chip.textContent.toLowerCase() === location.toLowerCase();
        chip.classList.toggle('is-active', current);
        if (current) chip.setAttribute('aria-current', 'true');
        else chip.removeAttribute('aria-current');
    });
}

function buildChips() {
    const wrap = el('cityChips');
    POPULAR_CITIES.forEach((city) => {
        wrap.appendChild(chipButton(city, () => {
            el('locationInput').value = city;
            handleSearch(city);
        }));
    });
}

// A cached page from before this script's fields existed: fetch the current one, once.
// If that doesn't help, say so instead of failing on the missing fields.
function reloadIfPageIsStale() {
    if (el('subLocationInput') && el('activityForm')) return false;
    let alreadyReloaded = true;
    try {
        alreadyReloaded = Boolean(sessionStorage.getItem('moodforecast:reloaded'));
        sessionStorage.setItem('moodforecast:reloaded', '1');
    } catch (e) {
        // Can't remember having reloaded, so don't risk a loop
    }
    if (alreadyReloaded) showError('This page is out of date. Refresh it with Ctrl+Shift+R (Cmd+Shift+R on a Mac).');
    else window.location.reload();
    return true;
}

// Whatever the visitor does next, the address must not keep an email link's token:
// searches add to this address, and it gets copied, shared and kept in the history
function forgetEmailToken() {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('unsubscribe') && !url.searchParams.has('confirm')) return;
    url.searchParams.delete('unsubscribe');
    url.searchParams.delete('confirm');
    window.history.replaceState(null, '', url);
}

function init() {
    if (reloadIfPageIsStale()) return;

    el('brandMark').innerHTML = icon('partly-day');
    el('searchIcon').innerHTML = icon('search');
    el('locateButton').innerHTML = icon('locate');
    el('locateButton').addEventListener('click', useMyLocation);
    el('mapButton').innerHTML = icon('map');
    el('mapButton').addEventListener('click', () => {
        if (el('mapPanel').classList.contains('hidden')) openMap();
        else closeMap();
    });
    el('mapClose').addEventListener('click', () => closeMap());
    buildChips();

    el('searchForm').addEventListener('submit', (event) => {
        event.preventDefault();
        handleSearch(el('locationInput').value);
    });
    attachSuggestions(el('locationInput'), handleSearch);
    attachSuggestions(el('subLocationInput'), loadActivityChoices);
    el('subLocationInput').addEventListener('change', (event) => loadActivityChoices(event.target.value));

    el('activityForm').addEventListener('submit', (event) => {
        event.preventDefault();
        askActivity(el('activityInput').value);
    });
    el('surpriseButton').addEventListener('click', surpriseMe);
    el('likeButton').addEventListener('click', () => votePick(1));
    el('dislikeButton').addEventListener('click', () => votePick(-1));
    el('forgetButton').addEventListener('click', forgetLearning);
    el('subscribeForm').addEventListener('submit', handleSubscribe);
    el('optOutToggle').addEventListener('click', openOptOut);
    el('optOutClose').addEventListener('click', () => el('optOutDialog').close());
    el('optOutDialog').addEventListener('close', resetOptOut);
    // A click on the dimmed page around the pop-up lands on the dialog itself
    el('optOutDialog').addEventListener('click', (event) => {
        if (event.target === el('optOutDialog')) el('optOutDialog').close();
    });
    el('optOutForm').addEventListener('submit', handleOptOut);
    showSubscription(savedSubscription());
    checkAlertsAvailable();

    const params = new URLSearchParams(window.location.search);
    if (params.get('unsubscribe')) showUnsubscribePrompt(params.get('unsubscribe'));
    else if (params.get('confirm')) showConfirmPrompt(params.get('confirm'));
    forgetEmailToken();

    // Start from ?q= in the link, then the last place searched, then the default
    let initial = el('locationInput').value;
    try {
        initial = localStorage.getItem(LAST_LOCATION_KEY) || initial;
    } catch (e) {
        // Storage unavailable - use the default
    }
    initial = params.get('q') || initial;
    el('locationInput').value = initial;
    handleSearch(initial);

    // Back and Forward step through earlier searches
    window.addEventListener('popstate', () => {
        const place = new URLSearchParams(window.location.search).get('q');
        if (!place) return;
        el('locationInput').value = place;
        handleSearch(place, false);
    });
}

init();
