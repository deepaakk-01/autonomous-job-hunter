"""Resolve employment regions offline using the bundled GeoNames city extract."""

import csv
import gzip
import math
from dataclasses import dataclass
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from app.services.hunt_eligibility import CITY_ALIASES, country_for, locality_matches, normalize_place


@dataclass(frozen=True)
class Region:
    label: str
    country: str
    places: tuple[str, ...]
    resolved: bool = False

    def includes(self, advertised: str) -> bool:
        return any(locality_matches(place, advertised) for place in self.places)


@lru_cache(maxsize=1)
def _cities():
    with gzip.open(Path(__file__).with_name("geonames_cities.tsv.gz"), "rt", encoding="utf-8") as source:
        return tuple(
            (name, ascii_name, country, state, float(lat), float(lon), int(pop), tuple(aliases.split(",")))
            for name, ascii_name, country, state, lat, lon, pop, aliases in csv.reader(source, delimiter="\t")
        )


def _distance(a, b):
    lat1, lat2 = math.radians(a[4]), math.radians(b[4])
    delta = math.radians(b[5] - a[5])
    return 12742 * math.asin(min(1, math.sqrt(
        math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2) ** 2
    )))


@lru_cache(maxsize=1)
def _city_index():
    index = defaultdict(list)
    for city in _cities():
        for alias in {city[0], city[1], *city[7]} - {""}:
            index[" ".join(alias.casefold().split())].append(city)
    return index


COUNTRY_CODES = {"united states": "US", "united kingdom": "GB", "united arab emirates": "AE",
                 "india": "IN", "canada": "CA", "australia": "AU", "germany": "DE", "france": "FR",
                 "singapore": "SG", "brazil": "BR", "japan": "JP", "netherlands": "NL", "spain": "ES",
                 "ireland": "IE", "poland": "PL", "new zealand": "NZ"}


@lru_cache(maxsize=256)
def expand_location(value: str, residence: str = "") -> Region:
    label, _, qualifier = value.strip().partition(",")
    if not label:
        return Region("", "", ())
    hint = qualifier.strip()
    country = COUNTRY_CODES.get(country_for(hint), hint.upper() if len(hint) == 2 else "")
    cities = _cities()
    names = {normalize_place(label), " ".join(label.casefold().split())}
    matches = [city for city in dict.fromkeys(city for name in names for city in _city_index().get(name, ()))
               if not country or city[2] == country]
    if not matches:
        return Region(value.strip(), country, (label,))
    home_country = COUNTRY_CODES.get(country_for(residence), "")
    if not country and len({city[2] for city in matches}) > 1:
        if not home_country or not any(city[2] == home_country for city in matches):
            return Region(value.strip(), "", (label,))
        matches = [city for city in matches if city[2] == home_country]
    center = max(matches, key=lambda city: city[6])
    nearby = [(distance, city) for city in cities if city[2] == center[2]
              and 0 < (distance := _distance(center, city)) <= 30]
    major = sorted(nearby, key=lambda pair: (-pair[1][6], pair[0]))[:10]
    nearby.sort(key=lambda pair: pair[0])
    raw_names = (center[1], *(city[1] for _, city in (*major, *nearby)))
    names = tuple(dict.fromkeys((label, *(CITY_ALIASES[name.casefold()].title() if name.casefold() in CITY_ALIASES
                                         else name for name in raw_names))))[:24]
    return Region(value.strip(), center[2], names, True)
