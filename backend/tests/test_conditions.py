"""Every condition the weather client can report is read as the weather it names - no I/O dependencies."""

import random

import pytest
from app.services import mood_engine
from app.services.activity_advisor import check_activity
from app.services.conditions import is_rain
from app.services.curiosity import WET_QUESTIONS, curiosity_prompts
from app.services.weather import CONDITION_MAP

CONDITIONS = sorted(set(CONDITION_MAP.values()))
SNOW = [condition for condition in CONDITIONS if condition.startswith(("Snow", "Light Snow", "Heavy Snow"))]


def test_only_conditions_named_rain_are_rain():
    assert [condition for condition in CONDITIONS if is_rain(condition)] == [
        "Freezing Rain", "Heavy Rain", "Heavy Rain Showers", "Light Rain", "Light Rain Showers", "Rain", "Rain Showers",
    ]
    assert "Snow Grains" in SNOW  # The one with "rain" in its letters


@pytest.mark.parametrize("condition", SNOW)
def test_snow_is_never_taken_for_rain(condition):
    mood = mood_engine.score_mood(condition, 0, 60)
    assert {"label": "Snow", "delta": -5} in mood["factors"]
    assert "Rain" not in [factor["label"] for factor in mood["factors"]]
    assert mood["recommendations"][0] in mood_engine.SNOW_IDEAS
    
    skiing = check_activity("skiing", "Oslo, NO", condition, 0, 60, 5)
    assert skiing["verdict"] == "go"
    for question in ("go for a run", "sightseeing", "skiing"):
        reasons = " ".join(check_activity(question, "Oslo, NO", condition, 0, 60, 5)["reasons"])
        assert "raining" not in reasons
    
    wet_starts = tuple(question.split("{place}")[0] for question in WET_QUESTIONS)
    for seed in range(20):
        prompts = curiosity_prompts("Oslo, NO", condition, 0, rng=random.Random(seed))
        assert not any(prompt["question"].startswith(wet_starts) for prompt in prompts)
