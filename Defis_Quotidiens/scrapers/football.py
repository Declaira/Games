import json
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

BASE_URL = "https://www.transfermarkt.fr"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.transfermarkt.fr/",
}

LEAGUES = {
    "Premier League": "GB1",
    "La Liga": "ES1",
    "Bundesliga": "L1",
    "Serie A": "IT1",
    "Ligue 1": "FR1",
    "Saudi Pro League": "SA1",
    "MLS": "MLS1",
}

FOOTBALL_DATA_COMPETITIONS = {
    "Premier League": "PL",
    "La Liga": "PD",
    "Bundesliga": "BL1",
    "Serie A": "SA",
    "Ligue 1": "FL1",
}

ENGLISH_FIELDNAMES = [
    "ID",
    "Name",
    "Club",
    "Club_ID",
    "League",
    "Photo_URL",
    "Market Value",
    "Height",
    "Position",
    "Age",
    "Nationality 1",
    "Nationality 2",
]

FIELD_MAPPING_EN_TO_FR = {
    "ID": "ID",
    "Name": "nom",
    "Club": "club",
    "Club_ID": "club_ID",
    "League": "championnat",
    "Photo_URL": "photo_URL",
    "Market Value": "valeur_marchande",
    "Height": "taille",
    "Position": "poste",
    "Age": "age",
    "Nationality 1": "Nationalite_1",
    "Nationality 2": "Nationalite_2",
}


def clean_market_value(val_str: str) -> int | None:
    if not val_str or val_str == "-" or "vidé" in val_str.lower():
        return None
    normalized = val_str.lower().replace("€", "").replace(",", ".").strip()
    match = re.search(r"[-+]?\d*\.\d+|\d+", normalized)
    if not match:
        return None
    try:
        number = float(match.group(0))
        if "mio" in normalized:
            return int(number * 1_000_000)
        if "k" in normalized:
            return int(number * 1_000)
        return int(number)
    except ValueError:
        return None


def clean_height(height_str: str) -> str:
    if not height_str:
        return ""
    match = re.search(r"(\d)[.,](\d{2})", height_str)
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    return ""


def get_soup(session: requests.Session, url: str) -> BeautifulSoup | None:
    try:
        response = session.get(url, timeout=15)
        if response.status_code == 202 or not response.text.strip():
            logger.warning("Blocked or empty response (%s) for %s", response.status_code, url)
            return None
        response.raise_for_status()
        return BeautifulSoup(response.text, "html.parser")
    except requests.RequestException as exc:
        logger.warning("Failed to fetch %s: %s", url, exc)
        return None


def get_clubs(session: requests.Session) -> list[dict[str, str]]:
    clubs: list[dict[str, str]] = []
    for league_name, league_code in LEAGUES.items():
        url = f"{BASE_URL}/{league_name}/startseite/wettbewerb/{league_code}"
        soup = get_soup(session, url)
        if not soup:
            continue

        table = soup.find("table", class_="items")
        if not table:
            logger.debug("No clubs table found for %s", league_name)
            continue

        for cell in table.find_all("td", class_="hauptlink no-border-links"):
            link = cell.find("a")
            if link and link.get("href"):
                detail_path = link["href"].replace("startseite", "kader")
                clubs.append(
                    {
                        "name": link.get_text(strip=True),
                        "url": f"{BASE_URL}{detail_path}/plus/1",
                        "league": league_name,
                    }
                )
        time.sleep(random.uniform(1.0, 2.0))
    return clubs


def parse_club_players(session: requests.Session, club: dict[str, str]) -> list[dict[str, Any]]:
    soup = get_soup(session, club["url"])
    if not soup:
        return []

    club_id_match = re.search(r"/verein/(\d+)", club["url"])
    club_id = club_id_match.group(1) if club_id_match else ""

    player_table = soup.find("table", class_="items")
    if not player_table:
        return []

    players: list[dict[str, Any]] = []
    for row in player_table.find_all("tr", class_=["odd", "even"]):
        try:
            player: dict[str, Any] = {
                "ID": "",
                "Name": "",
                "Club": club["name"],
                "Club_ID": club_id,
                "League": club["league"],
                "Photo_URL": "",
                "Market Value": None,
                "Height": "",
                "Position": "",
                "Age": "",
                "Nationality 1": "",
                "Nationality 2": "",
            }

            inline = row.find("table", class_="inline-table")
            if inline:
                img = inline.find("img")
                if img:
                    player["Photo_URL"] = img.get("data-src") or img.get("src") or ""

                name_cell = inline.find("td", class_="hauptlink")
                name_link = name_cell.find("a") if name_cell else None
                if name_link:
                    player["Name"] = name_link.get_text(strip=True)
                    id_match = re.search(r"/spieler/(\d+)", name_link.get("href", ""))
                    if id_match:
                        player["ID"] = id_match.group(1)

                tds = inline.find_all("td")
                if len(tds) > 1:
                    player["Position"] = tds[-1].get_text(strip=True)

            val_cell = row.find("td", class_="rechts hauptlink")
            if val_cell:
                player["Market Value"] = clean_market_value(val_cell.get_text(strip=True))

            nationalities: list[str] = []
            for cell in row.find_all("td", class_="zentriert"):
                flags = cell.find_all("img", class_="flaggenrahmen")
                for flag in flags:
                    title = flag.get("title")
                    if title:
                        nationalities.append(title.strip())

                text = cell.get_text(strip=True)
                if "m" in text and any(ch.isdigit() for ch in text):
                    player["Height"] = clean_height(text)

                age_match = re.search(r"\((\d+)\)", text)
                if age_match:
                    player["Age"] = age_match.group(1)

            player["Nationality 1"] = nationalities[0] if len(nationalities) > 0 else ""
            player["Nationality 2"] = nationalities[1] if len(nationalities) > 1 else ""

            if player["Name"]:
                players.append(player)
        except Exception as exc:
            logger.debug("Skipping malformed player row in %s: %s", club["name"], exc)

    return players


def to_french_player_record(player: dict[str, Any]) -> dict[str, Any]:
    return {
        FIELD_MAPPING_EN_TO_FR[en_key]: player.get(en_key)
        for en_key in ENGLISH_FIELDNAMES
    }


def _fetch_football_data_fallback(limit: int | None = None) -> list[dict[str, Any]]:
    """Fallback optionnel via football-data.org si FOOTBALL_DATA_API_KEY est défini."""
    api_key = os.getenv("FOOTBALL_DATA_API_KEY", "").strip()
    if not api_key:
        return []

    headers = {"X-Auth-Token": api_key}
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for league_name, code in FOOTBALL_DATA_COMPETITIONS.items():
        if limit is not None and len(records) >= limit:
            break
        try:
            resp = requests.get(
                f"https://api.football-data.org/v4/competitions/{code}/teams",
                headers=headers,
                timeout=20,
            )
            resp.raise_for_status()
            teams = resp.json().get("teams", [])
        except requests.RequestException as exc:
            logger.warning("Fallback football-data failed for %s: %s", league_name, exc)
            continue

        for team in teams:
            club_name = team.get("name", "")
            club_id = str(team.get("id", ""))
            for player in team.get("squad", []):
                pid = str(player.get("id", ""))
                if not pid or pid in seen_ids:
                    continue
                seen_ids.add(pid)
                records.append(
                    {
                        "ID": pid,
                        "nom": player.get("name", ""),
                        "club": club_name,
                        "club_ID": club_id,
                        "championnat": league_name,
                        "photo_URL": "",
                        "valeur_marchande": None,
                        "taille": "",
                        "poste": player.get("position", ""),
                        "age": "",
                        "Nationalite_1": player.get("nationality", ""),
                        "Nationalite_2": "",
                    }
                )
                if limit is not None and len(records) >= limit:
                    break
        time.sleep(1.0)

    return records


def run(limit: int | None = None) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    output_file = DATA_DIR / "football_players.json"

    session = requests.Session()
    session.headers.update(HEADERS)

    clubs = get_clubs(session)
    logger.info("Found %d clubs across %d leagues", len(clubs), len(LEAGUES))

    collected_fr: list[dict[str, Any]] = []
    for idx, club in enumerate(clubs, start=1):
        if limit is not None and len(collected_fr) >= limit:
            break

        time.sleep(random.uniform(1.2, 2.5))
        logger.debug("[%d/%d] Scraping club %s (%s)", idx, len(clubs), club["name"], club["league"])
        club_players = parse_club_players(session, club)

        for player in club_players:
            market_val = player.get("Market Value")
            if isinstance(market_val, int) and market_val >= 1_000_000:
                collected_fr.append(to_french_player_record(player))
                if limit is not None and len(collected_fr) >= limit:
                    break

    if not collected_fr:
        fallback_records = _fetch_football_data_fallback(limit=limit)
        if fallback_records:
            collected_fr = fallback_records
            logger.info("Used football-data.org fallback (%d players)", len(collected_fr))

    if not collected_fr:
        raise RuntimeError(
            "Transfermarkt blocked GitHub Actions (0 players collected) and no fallback data was available; "
            "keeping existing football_players.json intact."
        )

    with output_file.open("w", encoding="utf-8") as handle:
        json.dump(collected_fr, handle, ensure_ascii=False, indent=4)

    logger.info("Saved %d football players to %s", len(collected_fr), output_file)
    return output_file

