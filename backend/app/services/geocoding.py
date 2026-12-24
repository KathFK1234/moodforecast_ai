"""Geocoding service - Convert location names to coordinates."""

import asyncio
import logging
import re
import time
from typing import Any
import httpx
from app.services.cache import TTLCache, cache
from app.config import settings


logger = logging.getLogger(__name__)

# What reading a reply of an unexpected shape raises
UNUSABLE_REPLY = (AttributeError, IndexError, KeyError, TypeError, ValueError)

# Line breaks and other control characters, which have no place in a name shown on
# the page or put in an email's subject
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def clean_name(value: Any) -> str | None:
    """
    A name from a map service with any control characters replaced by spaces; None stays None.
    
    Raises TypeError for anything that isn't text, which counts as an unusable reply.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"A name should be text, not {type(value).__name__}")
    return " ".join(CONTROL_CHARACTERS.sub(" ", value).split())


# Popular locations with their coordinates for offline fallback
POPULAR_LOCATIONS = {
    "nairobi": {"lat": -1.2921, "lon": 36.8219, "country": "KE", "timezone": "Africa/Nairobi"},
    "london": {"lat": 51.5074, "lon": -0.1278, "country": "GB", "timezone": "Europe/London"},
    "paris": {"lat": 48.8566, "lon": 2.3522, "country": "FR", "timezone": "Europe/Paris"},
    "tokyo": {"lat": 35.6762, "lon": 139.6503, "country": "JP", "timezone": "Asia/Tokyo"},
    "new york": {"lat": 40.7128, "lon": -74.0060, "country": "US", "timezone": "America/New_York"},
    "sydney": {"lat": -33.8688, "lon": 151.2093, "country": "AU", "timezone": "Australia/Sydney"},
    "dubai": {"lat": 25.2048, "lon": 55.2708, "country": "AE", "timezone": "Asia/Dubai"},
    "singapore": {"lat": 1.3521, "lon": 103.8198, "country": "SG", "timezone": "Asia/Singapore"},
    "bangkok": {"lat": 13.7563, "lon": 100.5018, "country": "TH", "timezone": "Asia/Bangkok"},
    "mumbai": {"lat": 19.0760, "lon": 72.8777, "country": "IN", "timezone": "Asia/Kolkata"},
    "delhi": {"lat": 28.7041, "lon": 77.1025, "country": "IN", "timezone": "Asia/Kolkata"},
    "moscow": {"lat": 55.7558, "lon": 37.6173, "country": "RU", "timezone": "Europe/Moscow"},
    "berlin": {"lat": 52.5200, "lon": 13.4050, "country": "DE", "timezone": "Europe/Berlin"},
    "toronto": {"lat": 43.6629, "lon": -79.3957, "country": "CA", "timezone": "America/Toronto"},
    "mexico city": {"lat": 19.4326, "lon": -99.1332, "country": "MX", "timezone": "America/Mexico_City"},
    "johannesburg": {"lat": -26.2023, "lon": 28.0436, "country": "ZA", "timezone": "Africa/Johannesburg"},
    "cairo": {"lat": 30.0444, "lon": 31.2357, "country": "EG", "timezone": "Africa/Cairo"},
    "lagos": {"lat": 6.5244, "lon": 3.3792, "country": "NG", "timezone": "Africa/Lagos"},
    "accra": {"lat": 5.6037, "lon": -0.1870, "country": "GH", "timezone": "Africa/Accra"},
    "dakar": {"lat": 14.6928, "lon": -17.0467, "country": "SN", "timezone": "Africa/Dakar"},
}


# Coordinates already worked out, keyed by lowercase name: places offered as
# suggestions (so picking one finds exactly that place) and places looked up
# before. Places don't move, so these are kept until the server restarts.
_suggested: dict[str, dict] = {}
MAX_SUGGESTED = 2000

# Lookups in flight, by lowercase name, so identical ones share a single request.
# A search asks for the forecast and the wellbeing score at the same moment, and
# Nominatim allows one request per second.
_pending: dict[str, asyncio.Future] = {}
# The same for reverse lookups of a (rounded) point
_pending_points: dict[str, asyncio.Future] = {}


# Nominatim's usage policy allows one request per second from the whole app.
# Each request takes the next free slot; if that is too far off, the lookup
# counts as unavailable and the Open-Meteo geocoder is used instead.
NOMINATIM_INTERVAL = 1.0
NOMINATIM_MAX_WAIT = 3.0
NOMINATIM_USER_AGENT = "MoodForecastAI/1.0 (+https://github.com/KathFK1234/moodforecast_ai)"
_next_nominatim_slot = 0.0
# When the last request was let through
_last_nominatim_request = float("-inf")


async def _wait_for_nominatim() -> None:
    """
    Wait for the next free Nominatim slot. Raises RuntimeError if it is too far away.
    
    A slot is only a plan: if the app was held up and the request before this one went
    out late, this one waits longer, so two are never less than the interval apart.
    """
    global _next_nominatim_slot, _last_nominatim_request
    now = time.monotonic()
    slot = max(now, _next_nominatim_slot)
    if slot - now > NOMINATIM_MAX_WAIT:
        raise RuntimeError("Geocoding service busy")
    _next_nominatim_slot = slot + NOMINATIM_INTERVAL
    await asyncio.sleep(slot - now)
    while (early := _last_nominatim_request + NOMINATIM_INTERVAL - time.monotonic()) > 0:
        await asyncio.sleep(early)
    _last_nominatim_request = time.monotonic()
    # Later lookups plan from when this one really went out
    _next_nominatim_slot = max(_next_nominatim_slot, _last_nominatim_request + NOMINATIM_INTERVAL)


def _remember(name: str, result: dict) -> None:
    """Keep a place's coordinates for later lookups of the same name."""
    if len(_suggested) >= MAX_SUGGESTED:
        _suggested.clear()
    _suggested[name.lower()] = result


async def get_coordinates(location: str) -> dict:
    """
    Convert location name to coordinates.
    
    Checks the hardcoded popular locations, then places already looked up or
    offered as suggestions, then Nominatim (OpenStreetMap). If Nominatim can't
    be reached, Open-Meteo's geocoder is tried instead.
    Cache key: geo:{location_name}
    
    Raises TimeoutError / RuntimeError if both online lookups fail.
    
    Returns: {
        "lat": float,
        "lon": float,
        "name": str,
        "country": str,
        "timezone": str
    }
    """
    location = location.strip()
    location_lower = location.lower()
    cache_key = f"geo:{location_lower}"
    cached = cache.get(cache_key)
    if cached:
        return cached
    
    # Try hardcoded popular locations first (no API call, instant)
    if location_lower in POPULAR_LOCATIONS:
        result = POPULAR_LOCATIONS[location_lower].copy()
        result["name"] = location.title()
        cache.set(cache_key, result)
        return result
    
    # Looked up before, or a suggestion the user picked
    if location_lower in _suggested:
        result = _suggested[location_lower].copy()
        cache.set(cache_key, result)
        return result
    
    # Look it up online, sharing the request with anyone already asking for the same place
    pending = _pending.get(location_lower)
    if pending is None:
        pending = asyncio.ensure_future(_look_up(location))
        _pending[location_lower] = pending
        pending.add_done_callback(lambda _: _pending.pop(location_lower, None))
    result = await asyncio.shield(pending)
    
    if "error" not in result:
        cache.set(cache_key, result)
        _remember(location, result)
    return result.copy()


async def _look_up(location: str) -> dict:
    """
    Find a place online: Nominatim first, Open-Meteo's geocoder if Nominatim fails.
    
    Returns the coordinates, or a dict with "error" if neither knows the place.
    Raises TimeoutError / RuntimeError if neither could be reached.
    """
    # Try online geocoding via Nominatim (free, no API key needed)
    try:
        matches = await _search_nominatim(location)
        
        # "Town, Region, Country" can fail on the region's spelling - retry without it
        parts = [part.strip() for part in location.split(",")]
        if not matches and len(parts) >= 3:
            matches = await _search_nominatim(f"{parts[0]}, {parts[-1]}")
        place = _nominatim_place(matches[0], location) if matches else None
    except (TimeoutError, RuntimeError):
        fallback = await _search_open_meteo(location)
        if fallback:
            return fallback
        raise
    
    if place:
        return place
    
    # Location not found
    return {
        "error": f"We couldn't find '{location}'. Check the spelling, or add the country (for example 'Kisumu, Kenya').",
        "lat": None,
        "lon": None
    }


def _nominatim_place(data: dict, location: str) -> dict:
    """A Nominatim match as get_coordinates returns it. Raises RuntimeError if it can't be read."""
    try:
        return {
            "lat": float(data["lat"]),
            "lon": float(data["lon"]),
            # Prefer the place's proper name over what the user typed
            "name": clean_name(data.get("name") or location).removeprefix("City of "),
            "country": clean_name(data.get("address", {}).get("country_code", "")).upper(),
            "timezone": "",  # Nominatim doesn't provide timezone
        }
    except UNUSABLE_REPLY as e:
        raise RuntimeError(f"Geocoding service sent an unusable reply: {e!r}") from e


async def _search_open_meteo(location: str) -> dict | None:
    """
    Find a place with Open-Meteo's geocoder, for when Nominatim can't be reached.
    
    It searches by name only, so "Kisumu, Kenya" is searched as "Kisumu" and
    the rest is used to choose between places of that name. Returns None if
    nothing matches or this lookup fails too.
    """
    parts = [part.strip().lower() for part in location.split(",") if part.strip()]
    if not parts:
        return None
    name, *hints = parts
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": name, "count": 10, "language": "en", "format": "json"},
                timeout=5.0
            )
            response.raise_for_status()
            matches = response.json().get("results") or []
    except (httpx.HTTPError, *UNUSABLE_REPLY):
        return None
    
    def fits(match: dict) -> bool:
        described = {str(match.get(key, "")).lower() for key in ("country", "country_code", "admin1")}
        return all(hint in described for hint in hints)
    
    try:
        match = next((m for m in matches if fits(m)), None)
        if match is None or match.get("latitude") is None or match.get("longitude") is None:
            return None
        return {
            "lat": float(match["latitude"]),
            "lon": float(match["longitude"]),
            "name": clean_name(match.get("name") or location),
            "country": clean_name(match.get("country_code", "")),
            "timezone": match.get("timezone", ""),
        }
    except UNUSABLE_REPLY:
        return None


async def _search_nominatim(query: str) -> list[dict]:
    """
    Look a place up on Nominatim. Returns the best match, or an empty list.
    
    Raises TimeoutError / RuntimeError if the lookup fails, or if Nominatim
    is too busy with this app's other lookups to take it within a few seconds.
    """
    await _wait_for_nominatim()
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "q": query,
                    "format": "json",
                    "limit": 1,
                    "addressdetails": 1,
                    # Names as an English speaker would search for them: Sapporo, not 札幌市
                    "accept-language": "en",
                },
                headers={"User-Agent": NOMINATIM_USER_AGENT},
                timeout=5.0
            )
            response.raise_for_status()
            matches = response.json()
    except httpx.TimeoutException:
        raise TimeoutError("Geocoding request timed out")
    except (httpx.HTTPError, ValueError) as e:
        # Don't report "not found" (or guess a city) when the lookup itself failed
        raise RuntimeError(f"Geocoding service unavailable: {e}")
    if not isinstance(matches, list):
        raise RuntimeError("Geocoding service sent an unusable reply")
    return matches


# Coordinates are rounded to this many decimal places (about 1 km) before anything is
# done with them, so a reverse lookup never carries a visitor's exact position, and
# nearby points share one cached answer
COORDINATE_DECIMALS = 2
NO_PLACE_THERE = "There's no named place there. Try a spot on land, or nearer a town."
# Answers for points, kept apart from the main cache (whose expired entries stay until
# pushed out) so the rounded points visitors sent are forgotten on time: dropped once
# past the cache lifetime, at the next lookup or the next run of forget_old_points
_points = TTLCache(settings.cache_ttl_seconds, max_entries=2000)


def forget_old_points() -> None:
    """Drop the answers for points looked up longer ago than the cache lifetime."""
    _points.forget_older_than(_points.ttl_seconds)


WARD = re.compile(r"\s+ward$", re.IGNORECASE)


async def place_at(lat: float, lon: float) -> dict:
    """
    Find the town or city at a point, for "Use my location" and the map.
    
    The point is rounded to about 1 km first. Uses Nominatim's reverse lookup
    at city level, within its one-request-per-second limit, and caches the
    answer by the rounded point for the cache lifetime, apart from the main
    cache, so the point is forgotten on time (see forget_old_points). The place is remembered under
    its label, at the place's own coordinates, so searching for the label next
    finds exactly this place without another lookup.
    
    Raises TimeoutError / RuntimeError if the lookup fails.
    
    Returns: {"name", "region", "country", "label", "lat", "lon"} with the
    place's own coordinates, or {"error": str} if there is no place there.
    """
    lat, lon = round(float(lat), COORDINATE_DECIMALS), round(float(lon), COORDINATE_DECIMALS)
    forget_old_points()
    cache_key = f"rev:{lat:.{COORDINATE_DECIMALS}f}:{lon:.{COORDINATE_DECIMALS}f}"
    cached = _points.get(cache_key)
    if cached is not None:
        return cached.copy()
    
    pending = _pending_points.get(cache_key)
    if pending is None:
        pending = asyncio.ensure_future(_reverse_nominatim(lat, lon))
        _pending_points[cache_key] = pending
        pending.add_done_callback(lambda _: _pending_points.pop(cache_key, None))
    result = await asyncio.shield(pending)
    
    _points.set(cache_key, result)
    if "error" not in result:
        _remember(result["label"], {
            "lat": result["lat"],
            "lon": result["lon"],
            "name": result["name"],
            "country": result["country_code"],
            "timezone": "",
        })
    return result.copy()


async def _reverse_nominatim(lat: float, lon: float) -> dict:
    """Ask Nominatim which town or city a point is in."""
    await _wait_for_nominatim()
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "lat": lat,
                    "lon": lon,
                    "format": "jsonv2",
                    # Town or city level: the weather doesn't need the street
                    "zoom": 10,
                    "addressdetails": 1,
                    "accept-language": "en",
                },
                headers={"User-Agent": NOMINATIM_USER_AGENT},
                timeout=5.0
            )
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException:
        logger.warning("Nominatim reverse lookup timed out")
        raise TimeoutError("Geocoding request timed out")
    except (httpx.HTTPError, ValueError) as e:
        # There's no fallback for this one, so say why in the log: a 403 or 429 would mean
        # Nominatim is refusing the app. The status only, not the address, which has the point
        status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
        logger.warning("Nominatim reverse lookup failed: %s", status)
        raise RuntimeError(f"Geocoding service unavailable: {status}")
    if not isinstance(data, dict):
        raise RuntimeError("Geocoding service sent an unusable reply")
    if "error" in data:
        # The sea, or somewhere with no named place nearby
        return {"error": NO_PLACE_THERE}
    try:
        address = data.get("address") or {}
        name = clean_name(
            data.get("name") or next(
                (address[key] for key in ("city", "town", "village", "municipality", "county", "state", "country")
                 if address.get(key)),
                None
            )
        )
        if not name:
            return {"error": NO_PLACE_THERE}
        # Kenya's electoral wards are mapped as cities and named after their
        # neighbourhoods: "Tudor ward" is Tudor, in Mombasa
        name = WARD.sub("", name.removeprefix("City of ")) or name
        region = clean_name(address.get("state") or address.get("county"))
        country = clean_name(address.get("country"))
        parts = [name, region if region != name else None, country if country != name else None]
        return {
            "name": name,
            "region": region,
            "country": country,
            "label": ", ".join(part for part in parts if part),
            "lat": float(data["lat"]),
            "lon": float(data["lon"]),
            "country_code": clean_name(address.get("country_code", "")).upper(),
        }
    except UNUSABLE_REPLY as e:
        raise RuntimeError(f"Geocoding service sent an unusable reply: {e!r}") from e


async def suggest_locations(query: str, limit: int = 5) -> list[dict]:
    """
    Suggest places whose names start with what the user has typed so far.
    
    Uses Open-Meteo's geocoding API, which is built for search-as-you-type
    (Nominatim's usage policy does not allow autocomplete).
    Cache key: suggest:{query}
    
    Suggestions are a convenience, so any failure returns an empty list.
    
    Returns: [{"name": str, "region": str | None, "country": str | None, "label": str}, ...]
    with the closest names and largest places first. `label` is the text to search for.
    """
    query = query.strip()
    if len(query) < 2:
        return []
    
    cache_key = f"suggest:{query.lower()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": query, "count": 10, "language": "en", "format": "json"},
                timeout=3.0
            )
            response.raise_for_status()
            matches = response.json().get("results") or []
    except (httpx.HTTPError, *UNUSABLE_REPLY):
        return []
    
    try:
        suggestions = _suggestions_from(matches, query, limit)
    except UNUSABLE_REPLY:
        return []
    
    cache.set(cache_key, suggestions)
    return suggestions


def _suggestions_from(matches: list[dict], query: str, limit: int) -> list[dict]:
    """Geocoder matches as suggestions, remembering where each place is."""
    # Names that start with the query first (the API also matches alternate
    # names), then the largest places
    query_lower = query.lower()
    matches.sort(
        key=lambda match: (
            str(match.get("name", "")).lower().startswith(query_lower),
            match.get("population") or 0,
        ),
        reverse=True
    )
    
    suggestions = []
    seen = set()
    for match in matches:
        name = clean_name(match.get("name"))
        if not name:
            continue
        region = clean_name(match.get("admin1"))
        country = clean_name(match.get("country"))
        # "Nairobi, Nairobi County, Kenya" - skip a region that only repeats the name
        parts = [name, region if region != name else None, country]
        label = ", ".join(part for part in parts if part)
        if label in seen:
            continue
        seen.add(label)
        suggestions.append({"name": name, "region": region, "country": country, "label": label})
        if match.get("latitude") is not None and match.get("longitude") is not None:
            _remember(label, {
                "lat": float(match["latitude"]),
                "lon": float(match["longitude"]),
                "name": name,
                "country": clean_name(match.get("country_code", "")),
                "timezone": match.get("timezone", ""),
            })
        if len(suggestions) == limit:
            break
    return suggestions
