from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import re
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urljoin, urlparse

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup, Tag

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

API_URL = "https://onepiece.fandom.com/fr/api.php"
WIKI_BASE = "https://onepiece.fandom.com/fr/wiki/"
FANDOM_ROOT = "https://onepiece.fandom.com"
AFFILIATION_SEPARATOR = " | "
MAX_WORKERS = 10

# Noms des personnages à ne pas modifier dans le JSON (ex: ["Monkey D. Luffy", "Zoro"])
SKIP_CHARACTER_NAMES: list[str] = ["Abdullah", "Jeet"]

# Liens de pages Fandom à rescrapper pour mettre à jour les infos sans écraser le "name" et le "gender" existants
OVERRIDE_URLS: list[str] = [
    "https://onepiece.fandom.com/fr/wiki/Kaido",
    "https://onepiece.fandom.com/fr/wiki/Alber",
    "https://onepiece.fandom.com/fr/wiki/Scien",
    "https://onepiece.fandom.com/fr/wiki/Daz_Bonez",
    "https://onepiece.fandom.com/fr/wiki/Bentham",
    "https://onepiece.fandom.com/fr/wiki/Galdino",
    "https://onepiece.fandom.com/fr/wiki/Babe",
    "https://onepiece.fandom.com/fr/wiki/Gem",
    "https://onepiece.fandom.com/fr/wiki/Drophy",
    "https://onepiece.fandom.com/fr/wiki/Marianne",
    "https://onepiece.fandom.com/fr/wiki/Mikita",
    "https://onepiece.fandom.com/fr/wiki/Zala",
    "https://onepiece.fandom.com/fr/wiki/Emporio_Ivankov",
    "https://onepiece.fandom.com/fr/wiki/Charlotte_Linlin",
    "https://onepiece.fandom.com/fr/wiki/Kuzan",
    "https://onepiece.fandom.com/fr/wiki/Sakazuki",
    "https://onepiece.fandom.com/fr/wiki/Borsalino",
    "https://onepiece.fandom.com/fr/wiki/Issho",
    "https://onepiece.fandom.com/fr/wiki/Aramaki",
    "https://onepiece.fandom.com/fr/wiki/Chadros_Higelyges",
    "https://onepiece.fandom.com/fr/wiki/Edward_Newgate",
    "https://onepiece.fandom.com/fr/wiki/Marshall_D._Teach",
    "https://onepiece.fandom.com/fr/wiki/Octo",
    "https://onepiece.fandom.com/fr/wiki/Sanji",
    "https://onepiece.fandom.com/fr/wiki/Monkey_D._Luffy",
    "https://onepiece.fandom.com/fr/wiki/Usopp",
    "https://onepiece.fandom.com/fr/wiki/Piment",
    "https://onepiece.fandom.com/fr/wiki/Oignon",
    "https://onepiece.fandom.com/fr/wiki/Carotte",
    "https://onepiece.fandom.com/fr/wiki/Yamato",
    "https://onepiece.fandom.com/fr/wiki/Kikunojo",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
}

EXCLUDE_TITLE_PATTERNS = (
    r"^chapitre\b",
    r"^arc\b",
    r"^épisode\b",
    r"^episode\b",
    r"^sbs\b",
    r"^databook\b",
    r"^vivre card\b",
    r"^liste des\b",
    r"^catégorie:",
)


def _create_session(pool_size: int = MAX_WORKERS) -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


SESSION = _create_session()


class _SimpleProgressBar:
    """Barre de progression de secours si tqdm n'est pas installé."""

    def __init__(self, total: int, desc: str = ""):
        self.total = max(total, 1)
        self.desc = desc
        self.current = 0
        self._render()

    def update(self, n: int = 1) -> None:
        self.current = min(self.current + n, self.total)
        self._render()

    def _render(self) -> None:
        width = 30
        ratio = self.current / self.total
        filled = int(width * ratio)
        bar = "█" * filled + "░" * (width - filled)
        sys.stdout.write(f"\r{self.desc}: |{bar}| {self.current}/{self.total} ({ratio * 100:5.1f}%)")
        sys.stdout.flush()
        if self.current >= self.total:
            sys.stdout.write("\n")

    def __enter__(self) -> "_SimpleProgressBar":
        return self

    def __exit__(self, *_: Any) -> None:
        if self.current < self.total:
            sys.stdout.write("\n")


def _progress_bar(total: int, desc: str):
    if tqdm is not None:
        return tqdm(total=total, desc=desc, unit="perso")
    return _SimpleProgressBar(total=total, desc=desc)


def _strip_accents_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", no_accents).strip().lower()


def normalize_image_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url or url.startswith("data:image"):
        return "Inconnu"
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return urljoin(FANDOM_ROOT, url)
    return url


def api_get(params: dict[str, Any], timeout: int = 15) -> dict[str, Any]:
    merged = {"format": "json", **params}
    response = SESSION.get(API_URL, params=merged, timeout=timeout)
    response.raise_for_status()
    return response.json()


def is_likely_non_character(title: str) -> bool:
    cleaned = title.strip().lower()
    if not cleaned or cleaned == "liste des personnages canon":
        return True
    return any(re.match(pattern, cleaned) for pattern in EXCLUDE_TITLE_PATTERNS)


def _find_column_indices(table: Tag) -> tuple[int | None, int | None]:
    """Retourne (index_nom, index_portrait) pour un tableau de personnages."""
    header_row = table.find("tr")
    if not header_row:
        return None, None

    headers = header_row.find_all(["th", "td"])
    nom_idx: int | None = None
    portrait_idx: int | None = None

    for idx, cell in enumerate(headers):
        label = _strip_accents_lower(cell.get_text(" ", strip=True))
        if label == "nom" or label.startswith("nom "):
            nom_idx = idx
        elif "portrait" in label:
            portrait_idx = idx

    return nom_idx, portrait_idx


def get_character_entries(limit: int | None = None) -> list[dict[str, str]]:
    """Extrait uniquement la colonne Nom (et l'image Portrait) des tableaux."""
    payload = api_get(
        {
            "action": "parse",
            "page": "Liste_des_Personnages_Canon",
            "prop": "text",
        }
    )

    html_text = payload.get("parse", {}).get("text", {}).get("*", "")
    soup = BeautifulSoup(html_text, "html.parser")

    entries: list[dict[str, str]] = []
    seen_titles: set[str] = set()

    for table in soup.select("table.wikitable"):
        nom_idx, portrait_idx = _find_column_indices(table)
        if nom_idx is None:
            continue

        for row in table.find_all("tr")[1:]:
            cells = row.find_all(["td", "th"])
            if nom_idx >= len(cells):
                continue

            nom_cell = cells[nom_idx]
            link = nom_cell.select_one("a[href^='/fr/wiki/']")
            title = (
                link.get_text(" ", strip=True)
                if link
                else nom_cell.get_text(" ", strip=True)
            ).strip()
            if not title or is_likely_non_character(title):
                continue

            href = link.get("href", "") if link else ""
            page_url = (
                urljoin(FANDOM_ROOT, href)
                if href
                else (WIKI_BASE + title.replace(" ", "_"))
            )

            portrait_url = "Inconnu"
            if portrait_idx is not None and portrait_idx < len(cells):
                img = cells[portrait_idx].find("img")
                if img:
                    raw_img = img.get("data-src") or img.get("src") or ""
                    portrait_url = normalize_image_url(raw_img)

            dedupe_key = title.lower()
            if dedupe_key not in seen_titles:
                seen_titles.add(dedupe_key)
                entries.append(
                    {
                        "title": title,
                        "url": page_url,
                        "portrait_url": portrait_url,
                    }
                )
                if limit is not None and len(entries) >= limit:
                    return entries

    return entries


def extract_infobox_image_url(infobox: Tag | None) -> str:
    if not infobox:
        return "Inconnu"
    img_tag = infobox.select_one("img")
    if not img_tag:
        return "Inconnu"
    raw = img_tag.get("data-src") or img_tag.get("src") or ""
    return normalize_image_url(raw)


def _clean_items(items: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned_list: list[str] = []
    for item in items:
        no_refs = re.sub(r"\[\d+\]", "", item)
        normalized = re.sub(r"\s+", " ", no_refs).strip(" ,;/|")
        if normalized and normalized not in seen:
            seen.add(normalized)
            cleaned_list.append(normalized)
    return cleaned_list


def extract_affiliations(infobox: Tag | None) -> tuple[str, list[str]]:
    """Sépare les affiliations, choisit la première non marquée '(anciennement)' pour
    `affiliation`, et place les autres dans `otherAffiliation`."""
    if not infobox:
        return "Inconnu", []
    tag = infobox.select_one("div[data-source='affiliation'] div.pi-data-value")
    if not tag:
        return "Inconnu", []

    for sup in tag.select("sup.reference"):
        sup.decompose()

    for br in tag.find_all("br"):
        br.replace_with("\n")

    list_items = tag.find_all("li")
    if list_items:
        raw_parts: list[str] = []
        for li in list_items:
            raw_parts.extend(li.get_text("", strip=False).splitlines())
    else:
        raw_parts = tag.get_text("", strip=False).splitlines()

    items = _clean_items(raw_parts)
    if not items:
        return "Inconnu", []

    primary_idx = next(
        (i for i, item in enumerate(items) if "(anciennement)" not in _strip_accents_lower(item)),
        0,
    )
    primary = items[primary_idx]
    others = [item for i, item in enumerate(items) if i != primary_idx]
    return primary, others


SKY_ISLANDS_PATTERN = re.compile(
    r"^(?:i[lî]es?\s+c[ée]lestes?|skypiea|weatheria|birka)(?:\s*\(\s*([^()]+?)\s*\))?$",
    flags=re.IGNORECASE,
)


def extract_origin(infobox: Tag | None) -> tuple[str, dict[str, list[str]]]:
    """Extrait l'origine (en gardant l'endroit entre parenthèses si une mer précède)
    et retourne aussi un index {mer: [lieux...]}."""
    raw = extract_infobox_field(infobox, "origine")
    if raw == "Inconnu":
        return "Inconnu", {}

    seas_index: dict[str, list[str]] = {}
    cleaned_parts: list[str] = []

    segments = [
        seg.strip(" ,;/|")
        for seg in re.split(r"\s*(?:\||;|/|\n)\s*", raw)
        if seg.strip(" ,;/|")
    ]
    if not segments:
        segments = [raw.strip()]

    sea_pattern = re.compile(
        r"^(?P<sea>(?:North|South|East|West)\s+Blue|Grand\s+Line|Red\s+Line|Calm\s+Belt|Nouveau\s+Monde)\s*\(\s*(?P<place>[^()]+?)\s*\)$",
        flags=re.IGNORECASE,
    )

    for seg in segments:
        no_refs = re.sub(r"\[\d+\]", "", seg).strip()
        match = sea_pattern.match(no_refs)
        if match:
            sea = re.sub(r"\s+", " ", match.group("sea")).title()
            sea = (
                sea.replace("Grand line", "Grand Line")
                .replace("Red line", "Red Line")
                .replace("Calm belt", "Calm Belt")
                .replace("Nouveau monde", "Nouveau Monde")
            )
            place = re.sub(r"\s+", " ", match.group("place")).strip()

            cleaned_parts.append(place)
            places = seas_index.setdefault(sea, [])
            if place and place not in places:
                places.append(place)
            continue

        sky_match = SKY_ISLANDS_PATTERN.match(no_refs)
        if sky_match:
            inner = sky_match.group(1)
            if inner:
                place = re.sub(r"\s+", " ", inner).strip()
            else:
                norm_sky = _strip_accents_lower(no_refs)
                place = "Îles célestes" if norm_sky.startswith("ile") else no_refs

            cleaned_parts.append(place)
            places = seas_index.setdefault("Grand Line", [])
            if place and place not in places:
                places.append(place)
            continue

        cleaned_parts.append(no_refs)

    seen: set[str] = set()
    unique_origins: list[str] = []
    for part in cleaned_parts:
        key = _strip_accents_lower(part)
        if key and key not in seen:
            seen.add(key)
            unique_origins.append(part)

    origin_value = AFFILIATION_SEPARATOR.join(unique_origins) if unique_origins else "Inconnu"
    return origin_value, seas_index


def extract_infobox_field(infobox: Tag | None, data_source: str) -> str:
    if not infobox:
        return "Inconnu"
    tag = infobox.select_one(f"div[data-source='{data_source}'] div.pi-data-value")
    if not tag:
        return "Inconnu"
    for sup in tag.select("sup.reference"):
        sup.decompose()
    text = re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip()
    return text or "Inconnu"


def extract_first_chapter(infobox: Tag | None) -> str:
    """Extrait uniquement le numéro du premier chapitre (ex: 'Chapitre 444 ; Épisode 339' -> '444')."""
    raw = extract_infobox_field(infobox, "première")
    if raw == "Inconnu":
        return "Inconnu"

    norm = _strip_accents_lower(raw)
    match = re.search(r"\bchapitre\s*[:#n°-]?\s*(\d+)", norm)
    if match:
        return str(int(match.group(1)))

    fallback = re.search(r"\b(\d+)\b", norm)
    if fallback:
        return str(int(fallback.group(1)))

    return "Inconnu"


def _parse_single_height_cm(segment: str) -> str | None:
    """Convertit un segment de taille en centimètres (chaîne d'entier) ou None."""
    norm = _strip_accents_lower(segment).replace(",", ".")
    norm = re.sub(r"\[\d+\]", " ", norm)
    norm = re.sub(r"\([^)]*\)", " ", norm)

    m_meters_cm = re.search(r"\b(\d+)\s*m\s*(\d{1,2})\b", norm)
    if m_meters_cm:
        meters = int(m_meters_cm.group(1))
        cm_part = m_meters_cm.group(2)
        cm = int(cm_part) * 10 if len(cm_part) == 1 else int(cm_part)
        return str(meters * 100 + cm)

    m_decimal = re.search(r"\b(\d+(?:\.\d+)?)\s*m(?:\b|[^a-z])", norm)
    if m_decimal:
        val = float(m_decimal.group(1))
        cm_val = round(val * 100) if val < 20 else round(val)
        return str(cm_val)

    m_cm = re.search(r"\b(\d+(?:\.\d+)?)\s*cm\b", norm)
    if m_cm:
        return str(round(float(m_cm.group(1))))

    m_num = re.search(r"\b(\d+(?:\.\d+)?)\b", norm)
    if m_num:
        val = float(m_num.group(1))
        if 0 < val < 10:
            return str(round(val * 100))
        return str(round(val))

    return None


def extract_height(infobox: Tag | None) -> str:
    """Extrait la taille en cm ; s'il y a plusieurs tailles, prend la 2e (ex: après ellipse)."""
    if not infobox:
        return "Inconnu"

    tag = infobox.select_one("div[data-source='taille'] div.pi-data-value")
    if not tag:
        return "Inconnu"

    clone = BeautifulSoup(str(tag), "html.parser")
    for sup in clone.select("sup.reference"):
        sup.decompose()
    for br in clone.find_all("br"):
        br.replace_with("\n")

    list_items = clone.find_all("li")
    if list_items:
        raw_lines: list[str] = []
        for li in list_items:
            raw_lines.extend(li.get_text("\n", strip=False).splitlines())
    else:
        raw_lines = clone.get_text("\n", strip=False).splitlines()

    heights: list[str] = []
    for line in raw_lines:
        cleaned = re.sub(r"\s+", " ", line).strip()
        if not cleaned:
            continue
        parts = re.split(r"\s*(?:\||;|/)\s*", cleaned)
        for part in parts:
            parsed = _parse_single_height_cm(part)
            if parsed is not None:
                heights.append(parsed)

    if not heights:
        return "Inconnu"
    if len(heights) >= 2:
        return heights[1]
    return heights[0]


def extract_gender(infobox: Tag | None, categories: list[str]) -> str:
    """Repère le genre via les catégories de la page, avec repli sur l'infobox."""
    norm_cats = {_strip_accents_lower(cat.replace("_", " ")): cat for cat in categories}

    if any("personnages masculins" in c for c in norm_cats):
        return "Masculin"
    if any("personnages feminins" in c for c in norm_cats):
        return "Féminin"
    if any("okamas" in c for c in norm_cats):
        return "Okama"
    if any("newkamas" in c for c in norm_cats):
        return "Okama"

    raw_gender = extract_infobox_field(infobox, "gender")
    if raw_gender != "Inconnu":
        norm_g = _strip_accents_lower(raw_gender)
        if "masculin" in norm_g or norm_g in {"homme", "h"}:
            return "Masculin"
        if "feminin" in norm_g or norm_g in {"femme", "f"}:
            return "Féminin"
        return raw_gender

    return "Inconnu"


def _extract_prime_text_without_strikethrough(infobox: Tag | None) -> str:
    """Extrait le champ `prime` en ignorant les textes barrés (<s>, <del>, line-through)."""
    if not infobox:
        return "Inconnu"
    tag = infobox.select_one("div[data-source='prime'] div.pi-data-value")
    if not tag:
        return "Inconnu"

    clone = BeautifulSoup(str(tag), "html.parser")
    for sup in clone.select("sup.reference"):
        sup.decompose()
    for strike in clone.select("s, del, strike"):
        strike.decompose()
    for styled in clone.find_all(style=re.compile(r"line-through", re.IGNORECASE)):
        styled.decompose()
    for br in clone.find_all("br"):
        br.replace_with(" | ")

    text = re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()
    return text or "Inconnu"


def _parse_bounty_candidates(raw_prime: str) -> list[int]:
    """Extrait toutes les primes candidates (en entier) depuis une chaîne brute."""
    if not raw_prime or raw_prime == "Inconnu":
        return []

    parts = [
        p.strip()
        for p in re.split(
            r"[\r\n|;/]+|\b(?:ancienne|precedente|ex-|avant)\b",
            raw_prime,
            flags=re.IGNORECASE,
        )
        if p.strip()
    ]
    if not parts:
        return []

    candidates: list[int] = []
    for part in parts:
        norm = _strip_accents_lower(part)
        if not norm or norm.startswith("inconnu") or "aucun" in norm:
            continue

        scale_matches = list(
            re.finditer(r"(\d+(?:[.,]\d+)?)\s*(milliard|million)s?", norm)
        )
        if scale_matches:
            for match in scale_matches:
                num = float(match.group(1).replace(",", "."))
                multiplier = (
                    1_000_000_000
                    if match.group(2).startswith("milliard")
                    else 1_000_000
                )
                candidates.append(round(num * multiplier))
            continue

        grouped_matches = list(
            re.finditer(
                r"(?<!\d)\d{1,3}(?:[.\s\u00a0,'’]\d{3})+(?!\d)|(?<!\d)\d+(?!\d)",
                part,
            )
        )
        for match in grouped_matches:
            token = match.group(0)
            cleaned_digits = re.sub(r"[.\s\u00a0,'’]+", "", token)
            if not cleaned_digits.isdigit():
                continue

            if len(cleaned_digits) >= 13 and not re.search(
                r"[.\s\u00a0,'’]", token
            ):
                split_found = False
                for split_idx in range(1, len(cleaned_digits)):
                    left = cleaned_digits[:split_idx]
                    right = cleaned_digits[split_idx:]
                    if right.startswith("0"):
                        continue
                    if 7 <= len(right) <= 11 and len(left) >= 6:
                        candidates.append(int(left))
                        candidates.append(int(right))
                        split_found = True
                        break
                if split_found:
                    continue

            candidates.append(int(cleaned_digits))

    return candidates


def _parse_bounty_number(raw_prime: str) -> str | None:
    """Retourne la prime la plus grande (et en cas d'égalité, la première rencontrée)."""
    candidates = _parse_bounty_candidates(raw_prime)
    if not candidates:
        return None
    return str(max(candidates))


def extract_bounty(infobox: Tag | None) -> str:
    """Récupère la plus grande prime non barrée, ou 'Décédé' / '0' selon le statut."""
    prime = _extract_prime_text_without_strikethrough(infobox)
    statut = extract_infobox_field(infobox, "statut")

    norm_prime = _strip_accents_lower(prime)
    norm_statut = _strip_accents_lower(statut)

    is_deceased = (
        "decede" in norm_statut
        or "mort" in norm_statut
        or "decede" in norm_prime
    )
    if is_deceased:
        return "Décédé"

    bounty_num = _parse_bounty_number(prime)
    if bounty_num is not None:
        return bounty_num

    if "vivant" in norm_statut:
        return "0"

    if prime == "Inconnu" or norm_prime.startswith("inconnu"):
        return "0"

    return "0"


def _normalize_fruit_type(raw_type: str) -> str:
    """Normalise le type de Fruit du Démon (Paramecia, Logia, Zoan, etc.)."""
    cleaned = re.sub(r"\[\d+\]", "", raw_type)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" :;,./|")
    norm = _strip_accents_lower(cleaned)
    if not cleaned or norm in {"inconnu", "aucun", "aucune", "non"}:
        return ""
    if "paramecia" in norm:
        return "Paramecia"
    if "logia" in norm:
        return "Logia"
    if "zoan" in norm:
        return cleaned
    return cleaned


def extract_devil_fruit(infobox: Tag | None) -> str:
    """Extrait uniquement le type du Fruit du Démon (Paramecia, Logia, Zoan...)."""
    if not infobox:
        return ""

    types: list[str] = []

    for source in ("type", "type_fruit", "type_fdd", "type2"):
        for tag in infobox.select(f"div[data-source='{source}'] div.pi-data-value"):
            for sup in tag.select("sup.reference"):
                sup.decompose()
            for br in tag.find_all("br"):
                br.replace_with("\n")
            for line in tag.get_text("", strip=False).splitlines():
                ft = _normalize_fruit_type(line)
                if ft:
                    types.append(ft)

    if not types:
        for container in infobox.select("section.pi-group, div.pi-data"):
            for sup in container.select("sup.reference"):
                sup.decompose()
            for br in container.find_all("br"):
                br.replace_with("\n")

            raw_lines = [
                re.sub(r"\s+", " ", line).strip()
                for line in container.get_text("\n", strip=False).splitlines()
                if re.sub(r"\s+", " ", line).strip()
            ]
            for idx, line in enumerate(raw_lines):
                norm_line = _strip_accents_lower(line)
                if norm_line in {"type", "type :"} and idx + 1 < len(raw_lines):
                    ft = _normalize_fruit_type(raw_lines[idx + 1])
                    if ft:
                        types.append(ft)
                elif norm_line.startswith("type :"):
                    _, val = line.split(":", 1)
                    ft = _normalize_fruit_type(val)
                    if ft:
                        types.append(ft)

    cleaned = _clean_items(types)
    return AFFILIATION_SEPARATOR.join(cleaned) if cleaned else ""


def _merge_origin_seas(
    target: dict[str, list[str]],
    source: Any,
    lock: Optional[object] = None,
) -> None:
    """Fusionne un mapping {mer: [lieux...]} dans `target` sans doublons."""
    if not isinstance(source, dict):
        return
    ctx = lock if lock is not None else threading.Lock()
    with ctx:
        for sea, places in source.items():
            sea_name = str(sea).strip()
            if not sea_name or not isinstance(places, list):
                continue
            bucket = target.setdefault(sea_name, [])
            seen_norms = {_strip_accents_lower(p) for p in bucket if str(p).strip()}
            for place in places:
                place_name = str(place).strip()
                norm = _strip_accents_lower(place_name)
                if place_name and norm not in seen_norms:
                    seen_norms.add(norm)
                    bucket.append(place_name)


def _load_existing_origin_seas(seas_path: Path) -> dict[str, list[str]]:
    """Charge l'index global mers -> lieux s'il existe déjà."""
    if not seas_path.exists():
        return {}
    try:
        with seas_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        merged: dict[str, list[str]] = {}
        _merge_origin_seas(merged, data)
        return merged
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Impossible de charger %s (%s)", seas_path, exc)
        return {}


def scrape_character_via_api(
    entry: dict[str, str],
    origin_seas_out: dict[str, list[str]] | None = None,
    origin_seas_lock: threading.Lock | None = None,
) -> dict[str, Any] | None:
    title = entry["title"]
    try:
        payload = api_get(
            {
                "action": "parse",
                "page": title,
                "prop": "text|categories",
            }
        )
    except requests.RequestException as exc:
        logger.warning("Échec API parse pour %s: %s", title, exc)
        return None

    parse_data = payload.get("parse")
    if not parse_data:
        return None

    categories = [
        (c.get("*") or "").strip()
        for c in parse_data.get("categories", [])
        if (c.get("*") or "").strip()
    ]

    html_text = parse_data.get("text", {}).get("*", "")
    soup = BeautifulSoup(html_text, "html.parser")
    infobox = soup.select_one("aside.portable-infobox")

    nom_tag = infobox.select_one("[data-source='nom']") if infobox else None
    nom = (
        nom_tag.get_text(" ", strip=True).split("[")[0].strip()
        if nom_tag and nom_tag.get_text(strip=True)
        else (parse_data.get("title") or title)
    )

    image_url = entry.get("portrait_url", "Inconnu")
    if image_url == "Inconnu":
        image_url = extract_infobox_image_url(infobox)

    affiliation, other_affiliation = extract_affiliations(infobox)
    origin, origin_seas = extract_origin(infobox)

    if origin_seas_out is not None:
        _merge_origin_seas(origin_seas_out, origin_seas, origin_seas_lock)

    return {
        "name": nom,
        "gender": extract_gender(infobox, categories),
        "firstChapter": extract_first_chapter(infobox),
        "affiliation": affiliation,
        "otherAffiliation": other_affiliation,
        "origin": origin,
        "height": extract_height(infobox),
        "bounty": extract_bounty(infobox),
        "dftype": extract_devil_fruit(infobox),
        "image": image_url,
        "link": entry.get("url") or (WIKI_BASE + title.replace(" ", "_")),
    }


def _load_existing_characters(json_path: Path) -> list[dict[str, Any]]:
    """Charge les personnages déjà présents dans le JSON s'il existe."""
    if not json_path.exists():
        return []
    try:
        with json_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Impossible de charger %s (%s)", json_path, exc)
    return []


def _extract_wiki_title_from_url(url: str) -> str:
    """Extrait le titre de page MediaWiki depuis une URL Fandom."""
    parsed = urlparse(url.strip())
    path = parsed.path or ""
    if "/wiki/" in path:
        slug = path.split("/wiki/", 1)[1]
    else:
        slug = path.rstrip("/").split("/")[-1]
    return unquote(slug).replace("_", " ").strip()


def _find_matching_existing_record(
    existing_records: list[dict[str, Any]],
    *,
    link: str = "",
    names: list[str] | None = None,
) -> dict[str, Any] | None:
    """Recherche un enregistrement existant par lien ou par nom normalisé."""
    norm_link = (link or "").strip().rstrip("/").lower()
    if norm_link:
        for rec in existing_records:
            rec_link = str(rec.get("link") or "").strip().rstrip("/").lower()
            if rec_link and rec_link == norm_link:
                return rec

    target_names = {
        _strip_accents_lower(n) for n in (names or []) if n and n.strip()
    }
    if target_names:
        for rec in existing_records:
            rec_name = _strip_accents_lower(str(rec.get("name") or ""))
            if rec_name and rec_name in target_names:
                return rec

    return None


def _scrape_bounty_only(entry: dict[str, str]) -> str | None:
    """Récupère uniquement la prime (`bounty`) d'une page Fandom via l'API parse."""
    title = entry["title"]
    try:
        payload = api_get(
            {
                "action": "parse",
                "page": title,
                "prop": "text",
            }
        )
    except requests.RequestException as exc:
        logger.warning("Échec API parse (prime uniquement) pour %s: %s", title, exc)
        return None

    parse_data = payload.get("parse")
    if not parse_data:
        return None

    html_text = parse_data.get("text", {}).get("*", "")
    soup = BeautifulSoup(html_text, "html.parser")
    infobox = soup.select_one("aside.portable-infobox")
    return extract_bounty(infobox)


def run(limit: int | None = None) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    json_out = DATA_DIR / "personnages_onepiece.json"
    csv_out = DATA_DIR / "personnages_onepiece.csv"
    seas_out = DATA_DIR / "mers_origines.json"

    existing_characters = _load_existing_characters(json_out)
    all_origin_seas = _load_existing_origin_seas(seas_out)
    seas_lock = threading.Lock()

    skip_names_norm = {
        _strip_accents_lower(name) for name in SKIP_CHARACTER_NAMES if name and name.strip()
    }
    override_urls_clean = [u.strip() for u in OVERRIDE_URLS if u and u.strip()]
    override_urls_norm = {u.rstrip("/").lower() for u in override_urls_clean}

    entries = get_character_entries(limit=limit)

    ordered_slots: list[dict[str, Any] | None] = [None] * len(entries)
    scrape_tasks: list[tuple[int, dict[str, str]]] = []
    skipped_existing_ids: set[int] = set()

    for idx, entry in enumerate(entries):
        entry_title = entry["title"]
        entry_url_norm = entry.get("url", "").strip().rstrip("/").lower()

        existing_match = _find_matching_existing_record(
            existing_characters,
            link=entry.get("url", ""),
            names=[entry_title],
        )

        candidate_names_norm = {_strip_accents_lower(entry_title)}
        if existing_match and existing_match.get("name"):
            candidate_names_norm.add(_strip_accents_lower(str(existing_match["name"])))

        if candidate_names_norm & skip_names_norm:
            if existing_match is not None:
                ordered_slots[idx] = existing_match
                skipped_existing_ids.add(id(existing_match))
            continue

        if entry_url_norm in override_urls_norm:
            # Si le personnage existe déjà, on le garde pour ne mettre à jour que sa prime ensuite
            if existing_match is not None:
                ordered_slots[idx] = dict(existing_match)
            continue

        scrape_tasks.append((idx, entry))

    total_requests = len(scrape_tasks) + len(override_urls_clean)

    with _progress_bar(total=total_requests, desc="Scraping One Piece") as pbar:
        # 1. Scrap parallèle de la liste principale
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_to_idx = {
                executor.submit(
                    scrape_character_via_api, entry, all_origin_seas, seas_lock
                ): idx
                for idx, entry in scrape_tasks
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                ordered_slots[idx] = future.result()
                pbar.update(1)

        characters: list[dict[str, Any]] = [rec for rec in ordered_slots if rec is not None]

        # 2. Scrap parallèle des OVERRIDE_URLS : UNIQUEMENT la prime ("bounty")
        override_tasks: list[tuple[str, str, dict[str, str]]] = []
        for clean_url in override_urls_clean:
            wiki_title = _extract_wiki_title_from_url(clean_url)
            if not wiki_title:
                logger.warning("URL invalide dans OVERRIDE_URLS : %s", clean_url)
                pbar.update(1)
                continue
            override_tasks.append(
                (
                    clean_url,
                    wiki_title,
                    {"title": wiki_title, "url": clean_url, "portrait_url": "Inconnu"},
                )
            )

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_to_override = {
                executor.submit(_scrape_bounty_only, entry): (clean_url, wiki_title)
                for clean_url, wiki_title, entry in override_tasks
            }
            for future in as_completed(future_to_override):
                clean_url, wiki_title = future_to_override[future]
                scraped_bounty = future.result()
                pbar.update(1)

                if scraped_bounty is None:
                    logger.warning(
                        "Échec du scrap de la prime pour l'URL personnalisée : %s",
                        clean_url,
                    )
                    continue

                existing_match = _find_matching_existing_record(
                    characters + existing_characters,
                    link=clean_url,
                    names=[wiki_title],
                )

                existing_match_name_norm = (
                    _strip_accents_lower(str(existing_match.get("name") or ""))
                    if existing_match
                    else ""
                )
                if (
                    _strip_accents_lower(wiki_title) in skip_names_norm
                    or (existing_match_name_norm and existing_match_name_norm in skip_names_norm)
                ) and existing_match is not None:
                    if id(existing_match) not in {id(c) for c in characters}:
                        characters.append(existing_match)
                        skipped_existing_ids.add(id(existing_match))
                    continue

                target_norms = {
                    _strip_accents_lower(wiki_title),
                    existing_match_name_norm,
                }
                target_norms.discard("")
                clean_url_norm = clean_url.rstrip("/").lower()

                replaced = False
                for i, existing_item in enumerate(characters):
                    item_link_norm = (
                        str(existing_item.get("link") or "").strip().rstrip("/").lower()
                    )
                    item_name_norm = _strip_accents_lower(str(existing_item.get("name") or ""))
                    if (item_link_norm and item_link_norm == clean_url_norm) or (
                        item_name_norm in target_norms
                    ):
                        characters[i] = {
                            **existing_item,
                            "bounty": scraped_bounty,
                        }
                        replaced = True
                        break

                if not replaced:
                    base_record = dict(existing_match) if existing_match else {
                        "name": wiki_title,
                        "gender": "Inconnu",
                        "firstChapter": "Inconnu",
                        "affiliation": "Inconnu",
                        "otherAffiliation": [],
                        "origin": "Inconnu",
                        "height": "Inconnu",
                        "dftype": "",
                        "image": "Inconnu",
                        "link": clean_url,
                    }
                    base_record["bounty"] = scraped_bounty
                    characters.append(base_record)

    # Réintègre les personnages skippés présents dans existing_characters s'ils n'étaient pas dans `entries`
    present_ids = {id(c) for c in characters}
    present_links = {
        str(c.get("link") or "").strip().rstrip("/").lower()
        for c in characters
        if c.get("link")
    }
    present_names = {
        _strip_accents_lower(str(c.get("name") or ""))
        for c in characters
        if c.get("name")
    }

    for rec in existing_characters:
        rec_name = _strip_accents_lower(str(rec.get("name") or ""))
        rec_link = str(rec.get("link") or "").strip().rstrip("/").lower()
        if rec_name in skip_names_norm and id(rec) not in present_ids:
            if (rec_link and rec_link not in present_links) or (
                rec_name and rec_name not in present_names
            ):
                characters.append(rec)
                present_ids.add(id(rec))
                if rec_link:
                    present_links.add(rec_link)
                if rec_name:
                    present_names.add(rec_name)

    sorted_origin_seas = {
        sea: sorted(places, key=_strip_accents_lower)
        for sea, places in sorted(
            all_origin_seas.items(), key=lambda kv: _strip_accents_lower(kv[0])
        )
    }

    with json_out.open("w", encoding="utf-8") as handle:
        json.dump(characters, handle, ensure_ascii=False, indent=4)

    with seas_out.open("w", encoding="utf-8") as handle:
        json.dump(sorted_origin_seas, handle, ensure_ascii=False, indent=4)

    pd.DataFrame(characters).to_csv(csv_out, index=False, encoding="utf-8")
    logger.info(
        "Sauvegarde de %d personnages dans %s, %s et %s",
        len(characters),
        json_out,
        csv_out,
        seas_out,
    )

    return json_out
