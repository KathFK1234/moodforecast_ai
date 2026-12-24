# MoodForecast AI

Weather and mood forecasting in one page. MoodForecast AI takes live weather for any location, scores how those conditions are likely to affect mood and energy, and gives practical wellbeing recommendations.

Live: https://moodforecastai-production.up.railway.app (deployed on Railway from `main`, see [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)).

## Quick Start

```bash
git clone https://github.com/KathFK1234/moodforecast_ai.git
cd moodforecast_ai/backend

# Create a virtual environment and install dependencies
python3 -m venv venv
source venv/bin/activate        # On Windows: venv\Scripts\activate
pip install -r requirements-dev.txt -c constraints.txt   # the app and its test tools

# Optional - the defaults work without a .env file
cp .env.example .env

# Run
uvicorn app.main:app --reload
```

Then open:

- App: `http://localhost:8000`
- API docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

No API key is needed. Weather data comes from [Open-Meteo](https://open-meteo.com), an open-source weather API.

If port 8000 is already in use, pick another one: `uvicorn app.main:app --reload --port 8001`.

## Features

- **Live weather** - current conditions, feels-like, the chance of rain or snow, UV, sunrise and sunset from Open-Meteo
- **Mood scoring** - score (0-100) from fixed, hand-set rules, not fitted to mood data, with a mood label, energy and risk levels
- **Why this score** - the factors that raised or lowered the score, and by how much
- **7-day mood outlook** - a mood score for each day of the forecast, by the same rules; later days are less certain
- **Recommendations** - varied activity ideas and wellbeing tips based on condition, temperature, humidity and time of day; they change between visits
- **Activity check** - ask whether the weather somewhere suits any of about 65 activities, from a run, a picnic or kayaking to a bonfire, stargazing, a safari or an escape room, and get a go, maybe or skip with the reasons. Safety rules are built in: nothing outdoors in a thunderstorm or freezing rain, heat and cold warnings, no skateboarding or climbing on wet surfaces, wind limits for climbing, paddling and fires, and daylight for riding, climbing and paddling
- **Surprise me** - an activity the current weather suits, different on every visit and every tap
- **Picks that learn** - 👍 / 👎 under a pick teach the page what you like, in your browser only; it explains a learned pick, can forget everything, and never suggests what the safety and locality rules rule out
- **Local fit** - suggestions match the place as well as the weather: no beach days inland, skiing in the tropics or safaris outside wildlife country, sports such as cricket, kabaddi or Gaelic football only where they are commonly played, and local favourites first
- **Stay curious** - questions about the weather in other places, one tap away
- **Location suggestions** - matching places appear as you type in either location field
- **Choose on map** - open a map, tap anywhere for a short summary of its weather and mood, then the full forecast; the map loads only when opened
- **Use my location** - one tap, with the browser's permission, for the forecast where you are; the position is rounded to about 1 km and never saved or logged
- **Weather-aware design** - the page's background follows the weather and day or night
- **Any location** - place names are resolved with OpenStreetMap's Nominatim
- **Daily email alerts** - subscribe with an email, a location and an activity (or a random pick each day); alerts start once the address is confirmed from the emailed link, then arrive every morning, local time. Every email has an unsubscribe link, and unsubscribing deletes the person's details. Needs a Brevo API key (or SMTP settings), see below
- **Caching** - repeat requests are answered from an in-memory cache

## Project Structure

```text
moodforecast_ai/
├── .github/workflows/tests.yml  # CI: tests, vulnerability audit, Docker image, browser
├── .github/dependabot.yml       # Weekly update pull requests (pip, npm, actions), releases a week old
├── backend/
│   ├── app/
│   │   ├── main.py            # App factory, CORS, static files
│   │   ├── config.py          # Settings from environment / .env
│   │   ├── models/            # Database tables and request/response schemas
│   │   ├── routers/           # forecast, wellbeing, activity, locations, subscribe endpoints; API docs pages
│   │   ├── services/          # weather, places, mood engine, activities, emails and alerts, limits, cache (see backend/README.md)
│   │   └── static/            # Deployed copy of frontend/
│   ├── tests/                 # pytest suite
│   ├── browser_tests/         # The page in a real browser (CI runs it)
│   ├── requirements.txt     # What the app needs to run
│   ├── requirements-dev.txt # Plus the test tools
│   ├── requirements-browser.txt # Plus the browser tests' Playwright
│   ├── constraints.txt      # Exact versions of everything they install
│   ├── pytest.ini           # Test settings
│   ├── .env.example
│   ├── Dockerfile
│   └── verify_setup.sh        # Checks the local setup
├── frontend/                  # Frontend source (HTML, CSS, JS)
├── .railway/railway.ts        # Railway service settings (see DEPLOYMENT_GUIDE.md)
├── package.json               # Pins the railway package that file imports
├── run_tests.sh               # Checks a running backend end to end
├── DEPLOYMENT_GUIDE.md        # Deploying to Railway / Docker
├── SECURITY.md                # How to report a security problem
└── README.md
```

More detail: [backend/README.md](backend/README.md), [frontend/README.md](frontend/README.md), [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md).

## API Endpoints

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/forecast/{location}` | Current weather and 7-day forecast with a mood outlook per day |
| GET | `/api/wellbeing/{location}` | Current weather, mood score and the factors behind it, energy, risk, recommendations |
| GET | `/api/activity/{location}?activity=...` | Whether the current weather suits an activity: go, maybe or skip, with reasons |
| GET | `/api/random-activity/{location}` | A random activity that the current weather suits; `choose=` asks for one, taken only if the rules allow it |
| GET | `/api/locations?q=...` | Places matching what has been typed so far |
| POST | `/api/place` | The town or city at a point (`{"lat", "lon"}`), for "Use my location" and the map |
| GET | `/api/activities` | The names of every activity the advisor knows |
| GET | `/api/activities/{location}` | The activities that are practical at a location, local favourites first, with which suit the weather now |
| GET | `/api/alerts` | Whether daily email alerts can be signed up for (email is configured) |
| POST | `/api/subscribe` | Ask for daily alerts, or a change to them; emails a confirmation link and nothing starts until it is followed |
| POST | `/api/confirm/{token}` | Confirm a request from its emailed link: starts or changes the alerts |
| POST | `/api/unsubscribe/{token}` | Stop the alerts for a subscription |
| GET | `/api/unsubscribe/{token}` | Redirect a mail app's unsubscribe link to the page, which asks first |
| POST | `/api/unsubscribe-link` | Email a subscriber their unsubscribe link |
| GET | `/health` | Health check |
| GET | `/docs` | Swagger UI |

```bash
curl http://localhost:8000/api/forecast/Nairobi
curl http://localhost:8000/api/wellbeing/Kisumu
```

The page also accepts a location in the link, e.g. `http://localhost:8000/?q=Kisumu`.

Errors: `422` location not found, `503` weather or geocoding service unavailable, `504` upstream timeout.

## Environment Variables

All are optional.

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `DATABASE_URL` | `sqlite:///./moodforecast.db` | SQLite or PostgreSQL connection string |
| `CACHE_TTL_SECONDS` | `600` | How long weather and geocoding results are cached |
| `SQL_ECHO` | `false` | `true` logs every SQL statement with its values, including email addresses and tokens. For local debugging only |
| `WEATHER_API_URL` | `https://api.open-meteo.com/v1` | Only change this if you self-host Open-Meteo |
| `MARINE_API_URL` | `https://marine-api.open-meteo.com/v1` | Open-Meteo marine API, used to tell whether a place is on the coast; only change this if you self-host it |
| `BREVO_API_URL` | `https://api.brevo.com/v3` | Brevo's API address; only change this to test against something else |
| `BREVO_API_KEY` | (unset) | Brevo API key: email goes through Brevo's HTTPS API instead of SMTP (needed on hosts that block SMTP, such as Railway's Hobby plan). `MAIL_FROM` must be a sender verified in Brevo |
| `SMTP_HOST` | (unset) | SMTP server, used when `BREVO_API_KEY` isn't set, e.g. `smtp.gmail.com`. Nothing is sent until `MAIL_FROM` and one of `BREVO_API_KEY` or `SMTP_HOST` are set |
| `SMTP_PORT` | `587` | `465` connects over TLS; other ports upgrade with STARTTLS |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | (unset) | SMTP login. For Gmail, your address and an [app password](https://myaccount.google.com/apppasswords) |
| `SMTP_STARTTLS` | `true` | Set to `false` only for a local test server without TLS |
| `MAIL_FROM` | (unset) | Sender, e.g. `MoodForecast <you@gmail.com>` |
| `PUBLIC_URL` | `http://localhost:8000` | Public address of the site, used for the confirmation and unsubscribe links in emails |
| `ALERT_HOUR` | `7` | Local hour (0-23) at each subscriber's location when the daily alert is sent. The app won't start with any other value |

To check that email works, set `MAIL_FROM` and the Brevo or SMTP variables in `backend/.env` and run, from `backend/`:

```bash
python -m app.services.mailer you@example.com   # sends one test message
python -m app.services.alerts --all             # sends today's alert to every confirmed subscriber now
```

## Testing

```bash
cd backend
source venv/bin/activate
pytest tests/ -q
```

The tests mock all network calls, so they run offline.

`pytest browser_tests -q` runs the page in a real browser, after `pip install -r requirements-browser.txt` and `playwright install chromium`. Only its /docs test uses the network (Swagger UI comes from its CDN), and it is skipped offline. `tests/test_postgres.py` runs when `TEST_DATABASE_URL` points to a PostgreSQL server whose tables it may drop. CI runs both.

Two helper scripts check a full setup:

```bash
# Local setup: venv, dependencies, config, tests
./backend/verify_setup.sh

# End-to-end against a running backend
./run_tests.sh

# Both accept another address if the backend is not on port 8000
BASE_URL=http://localhost:8001 ./run_tests.sh
```

## Frontend Development

The backend serves the files in `backend/app/static/`, which is a copy of `frontend/`. Edit the files in `frontend/`, then copy them across:

```bash
cp -r frontend/. backend/app/static/ && rm backend/app/static/README.md
```

A test (`tests/test_static_sync.py`) fails if the two copies differ.

## Deployment

See [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md).

## Troubleshooting

**Backend won't start** - check `python3 --version` is 3.11 or newer, the virtual environment is activated, and the port is free (`lsof -i :8000`).

**`venv/bin/python` fails after a system upgrade** - the virtual environment points at a Python that no longer exists. Delete `backend/venv` and create it again.

**"Location not found"** - check the spelling, or add the country (`Kisumu, Kenya`).

**"The weather service can't be reached right now"** - Open-Meteo or Nominatim could not be reached. Check your connection:

```bash
curl "https://api.open-meteo.com/v1/forecast?latitude=-1.29&longitude=36.82&current=temperature_2m"
```

## Security

Found a security problem? Please report it privately, as [SECURITY.md](SECURITY.md) explains, rather than in a public issue.
