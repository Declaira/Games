import json
import logging
import re
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin

import requests
from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

BASE_POKEPEDIA = "https://www.pokepedia.fr/"
POKEDEX_LIST_URL = urljoin(
    BASE_POKEPEDIA, "Liste_des_Pokémon_dans_l'ordre_du_Pokédex_National"
)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

OUTPUT_FIELDS = [
    "numero",
    "nom",
    "type1",
    "type2",
    "evolution",
    "couleur",
    "generation",
    "taille",
    "poids",
    "image_url",
]

KNOWN_TYPES = {
    "acier": "Acier",
    "combat": "Combat",
    "dragon": "Dragon",
    "eau": "Eau",
    "electrik": "Électrik",
    "fee": "Fée",
    "feu": "Feu",
    "glace": "Glace",
    "insecte": "Insecte",
    "normal": "Normal",
    "plante": "Plante",
    "poison": "Poison",
    "psy": "Psy",
    "roche": "Roche",
    "sol": "Sol",
    "spectre": "Spectre",
    "tenebres": "Ténèbres",
    "vol": "Vol",
}

TRANSITION_PATTERN = re.compile(
    r"(?:[▼▽►▶▸▹→⇒◅◁]|niveau\s*\d+|pierre\b|echange\b|bonheur\b|amitie\b|mega-evolution\b|gigamax\b)",
    flags=re.IGNORECASE,
)

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


import logging
import re
import unicodedata
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

import logging
import re
import unicodedata
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

FRENCH_GENERATION_WORDS: dict[str, int] = {
    "premiere": 1,
    "1ere": 1,
    "1er": 1,
    "i": 1,
    "deuxieme": 2,
    "seconde": 2,
    "2eme": 2,
    "ii": 2,
    "troisieme": 3,
    "3eme": 3,
    "iii": 3,
    "quatrieme": 4,
    "4eme": 4,
    "iv": 4,
    "cinquieme": 5,
    "5eme": 5,
    "v": 5,
    "sixieme": 6,
    "6eme": 6,
    "vi": 6,
    "septieme": 7,
    "7eme": 7,
    "vii": 7,
    "huitieme": 8,
    "8eme": 8,
    "viii": 8,
    "neuvieme": 9,
    "9eme": 9,
    "ix": 9,
    "dixieme": 10,
    "10eme": 10,
    "x": 10,
}


def normalize_text(value: str) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFD", value)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_accents).lower().strip()


def _parse_generation_token(token: str) -> int | None:
    cleaned = normalize_text(token).strip()
    if not cleaned:
        return None
    # Supprime uniquement les suffixes ordinaux après un chiffre (ex: "1er", "1ere", "2e", "9e", "1°")
    cleaned = re.sub(r"(?<=\d)(?:er|ere|e|°|º)$", "", cleaned)
    cleaned = cleaned.strip("°º")
    if not cleaned:
        return None
    if cleaned.isdigit():
        return int(cleaned)
    return FRENCH_GENERATION_WORDS.get(cleaned)


def extract_generation_from_intro(
    soup: BeautifulSoup, debug: bool = False
) -> int | None:
    """
    Extrait le numéro de génération depuis le paragraphe #1 de description, ex. :
    '... est un Pokémon de type Plante et Poison de la première génération .' -> 1
    """
    content = soup.find("div", id="mw-content-text") or soup
    paragraphs = content.find_all("p")

    if len(paragraphs) > 1:
        target_text = re.sub(r"\s+", " ", paragraphs[1].get_text(" ", strip=True)).strip()
    elif paragraphs:
        target_text = re.sub(r"\s+", " ", paragraphs[0].get_text(" ", strip=True)).strip()
    else:
        target_text = re.sub(r"\s+", " ", content.get_text(" ", strip=True)).strip()

    #log_fn = logger.info if debug else logger.debug
    #log_fn("[GEN DEBUG] Texte sélectionné (para #1): %r", target_text)

    first_sentence = re.split(r"\.\s+(?=[A-ZÉÈÊÀÂÎÔÛÇ«\"])", target_text, maxsplit=1)[0]
    norm_sentence = normalize_text(first_sentence)
    #log_fn("[GEN DEBUG] Première phrase normalisée: %r", norm_sentence)

    pattern = re.compile(
        r"\b(?:de|dans)\s+la\s+([a-z0-9éèêëàâäîïôöùûüç°º]+)\s+generation\b",
        flags=re.IGNORECASE,
    )
    
    match = pattern.search(norm_sentence) or pattern.search(normalize_text(target_text))

    if match:
        raw_token = match.group(1)
        gen_num = _parse_generation_token(raw_token)
        #log_fn("[GEN DEBUG] Match=%r, token=%r -> generation=%r",match.group(0),raw_token,gen_num,)
        return gen_num

    #log_fn("[GEN DEBUG] Aucune génération trouvée dans le paragraphe #1.")
    return None

def canonical_type_name(raw_label: str) -> str | None:
    cleaned = re.sub(r"\s*\(.*?\)", "", raw_label or "").strip()
    cleaned = re.sub(
        r"^(?:type|double[-\s]?type)\s+", "", cleaned, flags=re.IGNORECASE
    ).strip()
    norm = normalize_text(cleaned)
    return KNOWN_TYPES.get(norm)


def type_from_href(href: str) -> str | None:
    if not href:
        return None
    slug = unquote(href.split("#")[0].rstrip("/").split("/")[-1])
    slug = re.sub(r"\s*\(type\)$", "", slug, flags=re.IGNORECASE)
    slug = re.sub(r"^Type[_\s]+", "", slug, flags=re.IGNORECASE)
    return canonical_type_name(slug.replace("_", " "))


def get_soup(url: str, max_retries: int = 3, timeout: int = 15) -> BeautifulSoup | None:
    for attempt in range(1, max_retries + 1):
        try:
            response = SESSION.get(url, timeout=timeout)
            response.raise_for_status()
            return BeautifulSoup(response.text, "html.parser")
        except requests.RequestException as exc:
            logger.warning(
                "Request failed for %s (attempt %d/%d): %s",
                url,
                attempt,
                max_retries,
                exc,
            )
            #time.sleep(1 + attempt)
    return None

def _is_excluded_form(name: str, row_text: str = "") -> bool:
    """Retourne True si l'entrée correspond à une forme Méga, Gigamax ou Dynamax."""
    combined = normalize_text(f"{name} {row_text}")
    return bool(
        re.search(
            r"\b(?:mega|gigamax|dynamax)\b",
            combined,
            flags=re.IGNORECASE,
        )
    )


def fetch_all_pokemon_entries() -> list[dict[str, Any]]:
    """Récupère automatiquement tous les Pokémon (numéro, nom, URL) depuis Poképédia,
    en excluant les formes Méga, Gigamax et Dynamax.
    """
    soup = get_soup(POKEDEX_LIST_URL)
    if not soup:
        raise RuntimeError(
            f"Impossible de charger la liste Pokédex : {POKEDEX_LIST_URL}"
        )

    content = soup.find("div", id="mw-content-text") or soup
    candidates_by_num: dict[int, list[dict[str, Any]]] = {}

    for table in content.find_all("table"):
        current_dex_num: int | None = None
        last_base_name: str = ""

        for row in table.find_all("tr"):
            cells = row.find_all(["th", "td"])
            if len(cells) < 2:
                continue

            row_dex_num: int | None = None
            for cell in cells[:3]:
                txt = re.sub(r"\s+", "", cell.get_text(" ", strip=True))
                match = re.fullmatch(r"#?0*(\d{1,4})", txt)
                if match:
                    candidate = int(match.group(1))
                    if 1 <= candidate <= 2000:
                        row_dex_num = candidate
                        break

            if row_dex_num is not None:
                current_dex_num = row_dex_num
            elif current_dex_num is None:
                continue

            chosen_link = None
            for cell in cells:
                for a_tag in cell.find_all("a", href=True):
                    href = a_tag["href"]
                    title = (a_tag.get("title") or a_tag.get_text(strip=True)).strip()
                    if not href.startswith("/") or ":" in href.split("/")[-1]:
                        continue
                    if not title or "page inexistante" in title.lower():
                        continue
                    chosen_link = (title, urljoin(BASE_POKEPEDIA, href))
                    break
                if chosen_link:
                    break

            row_text = " ".join(
                re.sub(r"\s+", " ", c.get_text(" ", strip=True)).strip()
                for c in cells[:5]
                if c.get_text(" ", strip=True)
            )

            if row_dex_num is None:
                row_norm = normalize_text(row_text)
                base_norm = normalize_text(last_base_name)
                is_variant_row = (
                    "forme " in row_norm
                    or "mega" in row_norm
                    or "gigamax" in row_norm
                    or "dynamax" in row_norm
                    or (base_norm and base_norm in row_norm)
                )
                if not is_variant_row:
                    continue

            if chosen_link:
                title, full_url = chosen_link
                if row_dex_num is not None:
                    last_base_name = title

                variant_hint = ""
                forme_match = re.search(
                    r"(forme\s+d'[^\s]+(?:\s+[^\s]+)?|forme\s+[^\s]+(?:\s+[^\s]+)?)",
                    row_text,
                    flags=re.IGNORECASE,
                )
                if forme_match:
                    variant_hint = forme_match.group(1).strip()

                display_name = (
                    f"{title} ({variant_hint})"
                    if variant_hint
                    and normalize_text(variant_hint) not in normalize_text(title)
                    else title
                )

                # Ignore directement toute ligne Méga / Gigamax / Dynamax
                if _is_excluded_form(display_name, row_text):
                    continue

                num_entries = candidates_by_num.setdefault(current_dex_num, [])
                dedup_key = (full_url, normalize_text(display_name))
                if not any(
                    (item["url"], normalize_text(item["nom_liste"])) == dedup_key
                    for item in num_entries
                ):
                    num_entries.append(
                        {
                            "numero": current_dex_num,
                            "nom_liste": display_name,
                            "url": full_url,
                        }
                    )

    entries: list[dict[str, Any]] = []
    for num in sorted(candidates_by_num):
        num_entries = [
            item
            for item in candidates_by_num[num]
            if not _is_excluded_form(item["nom_liste"])
        ]
        entries.extend(num_entries)

    logger.info("Découvert %d entrées Pokémon sur Poképédia", len(entries))
    return entries

def extract_number_from_text(text: str) -> float | None:
    if not text:
        return None
    cleaned = text.replace("\u00A0", " ")
    for pattern in (r"([\d\.,]+)\s*m\b", r"([\d\.,]+)\s*kg\b", r"([\d\.,]+)"):
        match = re.search(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            try:
                return float(match.group(1).replace(",", "."))
            except ValueError:
                return None
    return None


def find_infobox(soup: BeautifulSoup):
    for selector in (
        "table.roundy",
        "table.infobox",
        "table.floatright",
        "table.wikitable",
    ):
        box = soup.select_one(selector)
        if box:
            return box

    for table in soup.find_all("table"):
        if table.find("img") and len(table.find_all("tr")) >= 2:
            return table

    return None


def extract_types_from_links(container: Tag | None) -> list[str]:
    """Extrait les types ordonnés à partir des liens (<a href=...>) d'un conteneur."""
    if container is None:
        return []

    found: list[str] = []
    for a_tag in container.find_all("a", href=True):
        t_name = type_from_href(a_tag["href"])
        if not t_name:
            link_text = a_tag.get("title") or a_tag.get_text(" ", strip=True)
            t_name = canonical_type_name(link_text)
        if t_name and t_name not in found:
            found.append(t_name)
    return found


def extract_types_from_types_tab(
    soup: BeautifulSoup, infobox: Tag | None
) -> tuple[str, str]:
    """
    Cherche prioritairement les liens de types dans l'onglet / section / ligne « Types »
    sur la page du Pokémon, avec repli sur l'infobox si nécessaire.
    """
    content = soup.find("div", id="mw-content-text") or soup

    tab_candidates: list[Tag] = []
    for el in content.find_all(["a", "button", "label", "th", "div", "span", "li"]):
        txt_norm = normalize_text(el.get_text(" ", strip=True))
        if txt_norm in {"types", "type"}:
            tab_candidates.append(el)

    for el in tab_candidates:
        tr = el.find_parent("tr")
        if tr:
            td = tr.find("td")
            types = extract_types_from_links(td or tr)
            if types:
                return types[0], types[1] if len(types) > 1 else ""

        href_val = el.get("href")
        target_id = el.get("aria-controls") or (
            href_val[1:]
            if isinstance(href_val, str) and href_val.startswith("#")
            else None
        )
        if target_id:
            panel = soup.find(id=target_id)
            types = extract_types_from_links(panel)
            if types:
                return types[0], types[1] if len(types) > 1 else ""

        parent = el.find_parent(["div", "section", "table"])
        if parent:
            types = extract_types_from_links(parent)
            if 1 <= len(types) <= 2:
                return types[0], types[1] if len(types) > 1 else ""

    infobox_types = extract_types_from_links(infobox)
    if infobox_types:
        return infobox_types[0], infobox_types[1] if len(infobox_types) > 1 else ""

    return "", ""


def find_evolution_family_box(soup: BeautifulSoup) -> Tag | None:
    """Localise l'encart « Famille d'évolution » sur la page du Pokémon."""
    content = soup.find("div", id="mw-content-text") or soup

    matches: list[Tag] = []
    for el in content.find_all(
        ["caption", "th", "div", "span", "p", "h2", "h3", "h4", "li", "td"]
    ):
        text_norm = normalize_text(el.get_text(" ", strip=True))
        if "famille d'evolution" in text_norm or "famille evolution" in text_norm:
            matches.append(el)

    matches.sort(key=lambda tag: len(tag.get_text(" ", strip=True)))

    for el in matches:
        for parent in el.parents:
            if not isinstance(parent, Tag):
                continue
            links_count = len(parent.find_all("a", href=True))
            if parent.name in {"table", "div", "section"} and links_count >= 1:
                if parent.get("id") == "mw-content-text":
                    break
                text_len = len(parent.get_text(" ", strip=True))
                if text_len < 1500:
                    return parent

    return None


def _is_pokemon_anchor(a_tag: Tag) -> bool:
    href = a_tag.get("href") or ""
    if not href.startswith("/"):
        return False
    slug = unquote(href.split("#")[0].rstrip("/").split("/")[-1])
    if not slug or ":" in slug:
        return False
    norm_slug = normalize_text(slug.replace("_", " "))
    if any(
        blocked in norm_slug
        for blocked in ("famille", "evolution", "(type)", "categorie", "liste des")
    ):
        return False
    label = normalize_text(a_tag.get("title") or a_tag.get_text(" ", strip=True) or "")
    return bool(label)


def extract_evolution_stage(
    soup: BeautifulSoup, pokemon_name: str, fallback_name: str = ""
) -> int | None:
    """
    Détermine le stade d'évolution (1, 2, 3...) du Pokémon courant dans l'encart
    « Famille d'évolution ».
    Exemple : Bulbizarre -> 1, Herbizarre -> 2, Florizarre -> 3.
    """
    box = find_evolution_family_box(soup)
    if box is None:
        return None

    target_keys = {
        normalize_text(pokemon_name),
        normalize_text(fallback_name),
    }
    target_keys.discard("")

    def is_target_pokemon(label: str) -> bool:
        norm = normalize_text(label)
        if not norm:
            return False
        if norm in target_keys:
            return True
        return any(
            re.search(rf"(?:^|\b){re.escape(k)}(?:\b|$)", norm)
            for k in target_keys
            if len(k) >= 3
        )

    anchors = [a for a in box.find_all("a", href=True) if _is_pokemon_anchor(a)]
    if not anchors:
        return None

    stage = 1
    seen_pokemon: list[str] = []
    prev_anchor: Tag | None = None

    for anchor in anchors:
        raw_name = (
            anchor.get("title") or anchor.get_text(" ", strip=True) or ""
        ).strip()
        norm_name = normalize_text(raw_name)
        if not norm_name:
            continue

        if prev_anchor is not None and norm_name not in seen_pokemon:
            between_parts: list[str] = []
            for el in prev_anchor.find_all_next():
                if el is anchor:
                    break
                if isinstance(el, Tag) and el.name in {"a", "script", "style"}:
                    continue
                if isinstance(el, Tag):
                    if el.name == "img":
                        between_parts.append(el.get("alt") or "")
                    elif not el.find("a", href=True):
                        between_parts.append(el.get_text(" ", strip=True))

            between_norm = normalize_text(" ".join(between_parts))
            if TRANSITION_PATTERN.search(between_norm):
                stage += 1

        if norm_name not in seen_pokemon:
            seen_pokemon.append(norm_name)

        if is_target_pokemon(raw_name):
            return stage

        prev_anchor = anchor

    return 1


def parse_infobox_fields(infobox) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "couleur": "",
        "taille": None,
        "poids": None,
        "image_url": "",
    }
    if infobox is None:
        return fields

    img_link = infobox.find("a", class_="image")
    img_tag = img_link.find("img") if img_link else infobox.find("img")
    if img_tag:
        fields["image_url"] = img_tag.get("src") or ""

    for row in infobox.find_all("tr"):
        th = row.find("th")
        td = row.find("td")
        if not td:
            continue

        key_norm = normalize_text(th.get_text(" ", strip=True) if th else "")
        val_text = re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip()

        if "couleur" in key_norm:
            fields["couleur"] = val_text
        elif "taille" in key_norm:
            fields["taille"] = extract_number_from_text(val_text)
        elif "poids" in key_norm or "masse" in key_norm:
            fields["poids"] = extract_number_from_text(val_text)

    return fields


def scrape_pokemon_page(url: str, fallback_name: str = "") -> dict[str, Any] | None:
    soup = get_soup(url)
    if not soup:
        return None

    heading = soup.find(id="firstHeading")
    nom = (
        heading.get_text(strip=True)
        if heading
        else (fallback_name or (soup.title.get_text(strip=True) if soup.title else ""))
    )

    infobox = find_infobox(soup)
    fields = parse_infobox_fields(infobox)
    type1, type2 = extract_types_from_types_tab(soup, infobox)
    evolution_stage = extract_evolution_stage(
        soup, pokemon_name=nom, fallback_name=fallback_name
    )
    generation = extract_generation_from_intro(soup)

    img_url = fields.get("image_url") or ""
    if img_url.startswith("//"):
        img_url = "https:" + img_url
    elif img_url.startswith("/"):
        img_url = urljoin(BASE_POKEPEDIA, img_url)

    if fields["taille"] is None or fields["poids"] is None:
        page_text = soup.get_text(" ", strip=True)
        if fields["taille"] is None:
            match = re.search(
                r"taille[:\s]*([\d\.,]+)\s*m", page_text, flags=re.IGNORECASE
            )
            if match:
                fields["taille"] = extract_number_from_text(match.group(1))
        if fields["poids"] is None:
            match = re.search(
                r"poids[:\s]*([\d\.,]+)\s*kg", page_text, flags=re.IGNORECASE
            )
            if match:
                fields["poids"] = extract_number_from_text(match.group(1))

    return {
        "nom": nom,
        "type1": type1,
        "type2": type2,
        "evolution": evolution_stage,
        "couleur": fields["couleur"],
        "generation": generation,
        "taille": fields["taille"],
        "poids": fields["poids"],
        "image_url": img_url,
    }

def _count_existing_pokemon(json_path: Path) -> int:
    """Retourne le nombre de Pokémon déjà enregistrés dans le fichier JSON."""
    if not json_path.exists():
        return 0
    try:
        with json_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return len(data)
        logger.warning(
            "Le fichier %s ne contient pas une liste JSON valide ; comptage ignoré (0).",
            json_path,
        )
        return 0
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "Impossible de lire %s (%s) ; comptage ignoré (0).",
            json_path,
            exc,
        )
        return 0


def run(limit: int | None = None) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    output_json = DATA_DIR / "pokemon.json"
    entries = fetch_all_pokemon_entries()
    if limit is not None:
        entries = entries[:limit]

    existing_count = _count_existing_pokemon(output_json)
    detected_count = len(entries)

    if detected_count <= existing_count:
        logger.info(
            "Aucun nouveau Pokémon détecté (%d détectés <= %d enregistrés dans %s). Scraping annulé.",
            detected_count,
            existing_count,
            output_json,
        )
        return output_json

    logger.info(
        "Nouveaux Pokémon détectés (%d > %d enregistrés). Traitement de %d Pokémon.",
        detected_count,
        existing_count,
        detected_count,
    )

    results: list[dict[str, Any]] = []
    for entry in entries:
        dex_num = entry["numero"]
        fr_url = entry["url"]

        data = scrape_pokemon_page(fr_url, fallback_name=entry.get("nom_liste", ""))
        if not data:
            continue

        record = {"numero": dex_num, **data}
        ordered_record = {col: record.get(col) for col in OUTPUT_FIELDS}
        results.append(ordered_record)
        time.sleep(0.001)

    with output_json.open("w", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)

    logger.info("Enregistré %d entrées Pokémon dans %s", len(results), output_json)
    return output_json