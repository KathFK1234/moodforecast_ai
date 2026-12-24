"""What a condition's name says about the weather."""

import re

# At the start of a word: "Snow Grains" has the letters r-a-i-n in it, but it is snow
_RAIN = re.compile(r"\brain", re.IGNORECASE)


def is_rain(condition: str) -> bool:
    """Whether a condition such as "Light Rain Showers" is rain (drizzle and snow have their own rules)."""
    return bool(_RAIN.search(condition))
