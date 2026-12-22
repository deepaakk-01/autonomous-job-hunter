"""Conservative routing of material eligibility uncertainties."""

import re
from dataclasses import dataclass, field

_WORLDWIDE = re.compile(r"\b(?:remote(?: work)? (?:from )?(?:anywhere|worldwide|globally)|worldwide remote|global remote|work from anywhere)\b", re.I)
_GEO = re.compile(r"\b(?:remote (?:only )?(?:in|within)|only (?:residents|candidates) (?:in|from)|"
                  r"must (?:be based|reside|live|be located) in|eligible countries|time zones? (?:only|required))\b", re.I)
_AUTH = re.compile(r"\b(?:work authori[sz]ation|authori[sz]ed to work|no (?:visa )?sponsorship|"
                   r"visa sponsorship (?:is )?not available|(?:citizenship|security clearance) (?:is )?required)\b", re.I)
_SPLIT = re.compile(r"\s*(?:,|/|\bor\b|\band\b|[;|])\s*", re.I)
_REMOTE_REGION = re.compile(r"\bremote (?:only )?(?:in|within)\s+([^.!?\n;]{2,100})", re.I)
_RESIDENCE_REGION = re.compile(
    r"\b(?:(?:must|only) (?:be based|reside|live|be located) in|"
    r"only (?:residents|candidates) (?:in|from)|eligible countries:|remote (?:job )?(?:is )?(?:limited|restricted) to)"
    r"\s+([^.!?\n;]{2,100})", re.I)
_ALLOWED_RESIDENCE = re.compile(
    r"\b(?:we accept|employer accepts) (?:remote )?(?:applicants|applications|candidates) (?:based )?(?:in|from)"
    r"\s+([^.!?\n;]{2,80})|\b(?:applicants|candidates) (?:based )?(?:in|from)\s+([^.!?\n;]{2,80}?)"
    r" (?:are (?:eligible|welcome)|may apply|can apply)\b", re.I)
_EXCEPTION = re.compile(r"\b(?:except|excluding|outside|not eligible|other than|excluding)\b", re.I)
_COUNTRIES = {
    "united states": ("united states", "u.s.", "usa", "us"), "united kingdom": ("united kingdom", "u.k.", "uk"),
    **{country: (country,) for country in ("india", "canada", "australia", "germany", "france", "ireland",
       "singapore", "spain", "netherlands", "brazil", "japan", "poland", "new zealand", "united arab emirates")},
}
_COUNTRY_ALIAS = "|".join(re.escape(alias) for aliases in _COUNTRIES.values() for alias in aliases)
_BASED_APPLICANTS = r"[ -]+based\s+(?:applicants|candidates|residents)\b"
_COUNTRY_ONLY = re.compile(
    rf"\b(?P<country>{_COUNTRY_ALIAS}){_BASED_APPLICANTS}\s+only\b"
    rf"|\b(?:only|exclusively)\s+(?P<only_country>{_COUNTRY_ALIAS}){_BASED_APPLICANTS}", re.I)
CITY_ALIASES = {
    "sahibzada ajit singh nagar": "mohali", "s a s nagar": "mohali", "sas nagar": "mohali",
    "greater chandigarh": "chandigarh", "chandigarh tricity": "chandigarh tricity",
    "bangalore": "bengaluru", "gurgaon": "gurugram", "delhi ncr": "delhi",
    "bombay": "mumbai", "calcutta": "kolkata",
    "zerakpur": "zirakpur",
}
_METROS = (frozenset({"chandigarh", "mohali", "panchkula", "zirakpur", "chandigarh tricity"}),)
_INDIAN_CITIES = frozenset({"chandigarh", "mohali", "panchkula", "zirakpur", "bengaluru", "hyderabad",
                           "delhi", "pune", "mumbai", "gurugram", "noida", "chennai", "kolkata", "ahmedabad"})


def normalize_place(value: str) -> str:
    value = " ".join(value.casefold().replace(".", " ").split())
    for alias, place in CITY_ALIASES.items():
        value = re.sub(rf"\b{re.escape(alias)}\b", place, value)
    return value


def country_for(value: str) -> str:
    countries = _countries(value)
    return next(iter(countries)) if len(countries) == 1 else ""


def metro_matches(preferred: str, listing: str) -> bool:
    return locality_matches(preferred, listing) or any(
        any(locality_matches(city, preferred) for city in metro)
        and any(locality_matches(city, listing) for city in metro) for metro in _METROS
    )


def _countries(value: str) -> set[str]:
    countries = {country for country, aliases in _COUNTRIES.items()
            if any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", value.casefold())
                   for alias in aliases if alias != "us")
            or ("us" in aliases and re.search(r"(?<!\w)US(?!\w)", value))}
    if not countries and any(re.search(rf"\b{city}\b", normalize_place(value)) for city in _INDIAN_CITIES):
        countries.add("india")
    return countries


def locality_matches(preferred: str, listing: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(place)}(?!\w)", normalize_place(listing))
               for place in _SPLIT.split(normalize_place(preferred)) if len(place) >= 2)


def preference_matches(preferred: str, listing: str) -> bool:
    return locality_matches(preferred, listing) or any(
        place.casefold() in aliases and country in _countries(listing)
        for place in _SPLIT.split(preferred.strip()) for country, aliases in _COUNTRIES.items()
    )


def work_mode_for(advertised: str, work_mode: str | None) -> str:
    mode = (work_mode or "").casefold().replace("_", "-").replace("onsite", "on-site")
    if mode in {"remote", "hybrid", "on-site"}:
        return mode
    location = advertised.casefold()
    return "hybrid" if "hybrid" in location else "remote" if "remote" in location else ""


@dataclass
class LocationAssessment:
    gaps: list[str] = field(default_factory=list)
    incompatible: bool = False
    restriction_evidence: str | None = None


def assess_location(*, advertised: str | None, work_mode: str | None, description: str,
                    preferred: str, residence: str, relocation: str, preferred_mode: str = "") -> LocationAssessment:
    location = advertised or ""
    text = f"{location}\n{description}"
    result = LocationAssessment()
    gaps = result.gaps
    actual_mode = work_mode_for(location, work_mode)
    if preferred_mode and actual_mode != preferred_mode and (actual_mode or preferred_mode != "on-site"):
        gaps.append("The listing does not confirm your preferred work arrangement.")
        result.incompatible = bool(actual_mode)
    if _AUTH.search(description):
        gaps.append("The posting mentions work authorization, sponsorship or clearance that needs your confirmation.")
    remote_region = _REMOTE_REGION.search(text)
    residence_region = _RESIDENCE_REGION.search(description)
    remote = actual_mode == "remote" or bool(re.search(r"\bremote\b", location, re.I))
    home, listed = _countries(residence), _countries(location)
    for match in _COUNTRY_ONLY.finditer(text):
        country_text = (match["country"] or match["only_country"]).strip()
        allowed = _countries(country_text)
        if country_text.casefold() == "us":
            allowed = {"united states"}
        if home and allowed and not home & allowed:
            result.incompatible = True
            result.restriction_evidence = match[0]
            gaps.append(f"The employer restricts applicants by residence: {match[0]}.")
            return result
    admitted_residence = _ALLOWED_RESIDENCE.search(description)
    region = remote_region[1] if remote_region else (
        (admitted_residence[1] or admitted_residence[2]) if admitted_residence else location if remote else "")
    supported_region = _countries(region)
    residence_countries = _countries(residence_region[1]) if residence_region else set()
    if remote and home and residence_countries and not home & residence_countries:
        result.incompatible = True
        gaps.append("The posting explicitly restricts remote work to other countries.")
    region_matches = bool(residence and region and not _EXCEPTION.search(text)
                          and ((home & supported_region) or
                               (not supported_region and locality_matches(residence, region))))
    geographic_clauses = list(_GEO.finditer(text))
    if geographic_clauses and not (region_matches and len(geographic_clauses) == 1):
        gaps.append("The employer states a geographic or time-zone restriction that needs confirmation.")
    if remote:
        worldwide = bool(_WORLDWIDE.search(text)) and not _EXCEPTION.search(text)
        if (not worldwide and not region_matches) or (supported_region and not region_matches):
            gaps.append("The listing does not establish that the employer accepts remote applicants from your location.")
            if home and supported_region and not home & supported_region and not _EXCEPTION.search(text):
                result.incompatible = True
        if (preferred and not worldwide and not preference_matches(preferred, region)
                and not (region_matches and preference_matches(preferred, residence))):
            gaps.append("The eligible remote region is outside your preferred locations.")
    elif home and listed and not home & listed:
        gaps.append("This role is in a different country and needs confirmed relocation and work eligibility."
                    if relocation == "yes" else "This role is in a different country from your current location.")
        result.incompatible |= relocation == "no" or bool(preferred and not preference_matches(preferred, location))
    elif preferred and location and not preference_matches(preferred, location):
        gaps.append("The advertised work location is outside your preferred locations.")
        result.incompatible = True
    elif not location or not residence:
        gaps.append("The listing or your profile lacks the location information needed to recommend in-person work.")
    elif relocation == "no" and not metro_matches(residence, location):
        gaps.append("The advertised location is outside your area and you ruled out relocation.")
        result.incompatible = True
    elif not metro_matches(residence, location) and not home & listed:
        gaps.append("The advertised work location differs from your current location and needs eligibility confirmation.")
    return result


def location_gaps(*, advertised: str | None, work_mode: str | None, description: str,
                  preferred: str, residence: str, relocation: str, preferred_mode: str = "") -> list[str]:
    return assess_location(advertised=advertised, work_mode=work_mode, description=description,
                           preferred=preferred, residence=residence, relocation=relocation,
                           preferred_mode=preferred_mode).gaps
