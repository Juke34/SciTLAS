"""Shared utilities: config/CSV loading, key matching and value normalizers."""
from __future__ import annotations

import gzip
import importlib
import re
import unicodedata
from pathlib import Path

import polars as pl

def get_yaml():
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError as exc:
        raise RuntimeError("Missing PyYAML — run: pip install pyyaml") from exc


def load_config(path: Path) -> dict:
    yaml = get_yaml()
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_csv(file_path, **kwargs):
    """
    Load a CSV file, handling both compressed (.gz) and uncompressed files.
    """
    if file_path.endswith(".gz"):
        with gzip.open(file_path, "rb") as f:
            return pl.read_csv(f, **kwargs)
    else:
        return pl.read_csv(file_path, **kwargs)


# ──────────────────────────────────────────────────────────────────────────────
# Column-name matching
# ──────────────────────────────────────────────────────────────────────────────

def normalize_key(text: str | None) -> str:
    """Case-, space- and underscore-insensitive key: lowercase, alphanumerics only."""
    if text is None:
        return ""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


# ──────────────────────────────────────────────────────────────────────────────
# String normalizers
# ──────────────────────────────────────────────────────────────────────────────

def format_issn(issn: str) -> str | None:
    """Normalize an ISSN string to standard XXXX-XXXX format.
    - Strips whitespace and non-alphanumeric characters except dashes
    - If 8 consecutive digits (no dash), inserts dash at position 4
    - Returns None if the result is not a valid-looking ISSN (not 9 chars XXXX-XXXX)
    """
    if issn is None:
        return None
    s = str(issn).strip()
    if not s or s.upper() == "NA":
        return None
    # Remove all non-alphanumeric chars except dash
    s = re.sub(r"[^0-9Xx]", "", s)
    if len(s) == 8:
        s = s[:4] + "-" + s[4:]
    elif len(s) == 9 and s[4] == "-":
        pass  # already formatted
    else:
        return None
    # Validate: XXXX-XXXX where X is digit or 'X'
    if not re.match(r"^[0-9]{4}-[0-9]{3}[0-9Xx]$", s):
        return None
    return s.upper()


def ascii_fallbacks(s: str) -> str:
    """Repair known encoding artifacts and normalize dashes."""
    replacements = {
        "¬†": " ", "√°√±": "an", "√º": "u", "√§": "a",
        "√ß": "ç", "‚Äô": "'", "√©": "é", "√∫": "u",
        "√o": "u", "√≠": "i", "√†": "à", "Äö": "",
        "–": "-", "—": "-", "−": "-",
    }
    for original, replacement in replacements.items():
        s = s.replace(original, replacement)
    return s


def clean_string(name: str) -> str:
    """General-purpose string cleaner for display/storage.
    - Return empty string for None
    - Unicode normalize to NFKC (compatibility decomposition + composition)
    - Remove control and formatting characters (categories Cc, Cf)
    - Replace non-breaking spaces with regular spaces
    - Apply ASCII fallbacks for special letters and mojibake
    - Collapse all whitespace runs to a single space and trim
    """
    if name is None:
        return ""
    s = str(name)
    # Normalize the text to handle compatibility characters
    s = unicodedata.normalize("NFKC", s)
    # Remove control and formatting characters (e.g., zero-width joiners)
    s = "".join(ch for ch in s if unicodedata.category(ch) not in {"Cc", "Cf"})
    # Normalize various space types
    s = s.replace("\u00A0", " ")  # non-breaking space to regular space
    # Apply ASCII fallbacks and dash normalization (also fixes mojibake)
    s = ascii_fallbacks(s)
    # Collapse whitespace and trim
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_diacritics(text: str) -> str:
    """Remove diacritics from a unicode string using NFKD normalization."""
    if text is None:
        return ""
    norm = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def norm_name(text: str) -> str:
    """Normalize names for duplicate detection, removing accents and punctuation."""
    if text is None:
        return ""
    s = strip_diacritics(clean_string(text)).lower()
    for prefix in ("the ", "la ", "le ", "les ", "el ", "los ", "las ", "a ", "l'"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    for word in (" an ", " of ", " l'", " and ", "&"):
        s = s.replace(word, " ")
    s = re.sub(r"\(.*?\)", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def format_url(url: str) -> str:
    """Format a single URL to normalized form."""
    # Add https:// if http/https scheme is missing
    if url is None:
        return ""
    s = str(url).strip()
    if not re.match(r"^https?://", s, re.IGNORECASE):
        s = "https://" + s
    # if http instead of https, convert to https
    if s.lower().startswith("http://"):
        s = "https://" + s[7:]
    return s


def format_APC(apc: str) -> str:
    """Format a single APC value to extract the integer part before any comma or period, removing non-digit characters."""
    if apc is None:
        return ""
    s = str(apc)
    # Their can be ";" as separator for multiple values, take the one that contains EUR
    if ";" in s:
        parts = s.split(";")
        eur_parts = [p for p in parts if "eur" in p.lower()]
        if eur_parts:
            s = eur_parts[0]
        else:
            s = parts[0]
    # Extract part before comma or period
    s = re.split(r"[,.]", s)[0]
    # Remove non-digit characters
    s = re.sub(r"[^\d]", "", s)
    return s


def format_APC_Euros(df: pl.DataFrame, col: str = "APC Euros") -> pl.DataFrame:
    """Format the 'APC Euros' column to be integer, extracting only the part before any comma or period, then removing non-digit characters."""
    df = df.with_columns(
        pl.col(col).map_elements(format_APC, return_dtype=pl.Utf8).cast(pl.Int64, strict=True)
        .alias(col)
    )
    # assert there is no APC < 0 and APC > 20000
    filter_invalid = df.filter((pl.col(col).is_not_null()) & ((pl.col(col) < 0) | (pl.col(col) > 20000)))
    if filter_invalid.height > 0:
        print("Invalid APC Euros values found:")
        print(filter_invalid)
    return df


def format_Scimago_Rank(df: pl.DataFrame, col: str = "scimago_rank") -> pl.DataFrame:
    """Format the Scimago rank column to be a float, removing non-numeric characters."""
    return df.with_columns(
        pl.col(col)
        .cast(pl.Utf8)
        .str.replace_all(",", ".")
        .str.replace_all(r"[^\d.]", "")
        .cast(pl.Float64, strict=True)
        .alias(col)
    )


def normalize_publisher(name: str) -> str:
    """Normalize known publisher variants, or clean an unrecognized name."""
    if name is None:
        return ""
    name_lower = name.lower()
    parenthetical = " (" + name.split("(", 1)[1] if "(" in name else ""
    rules = (
        ("BMC" in name or "biomed central" in name_lower, "Springer Nature (BioMed Central)"),
        (name_lower == "nature" or any(term in name_lower for term in
         ("springer", "nature publishing group", "nature research", "nature portfolio")), "Springer Nature"),
        ("wiley" in name_lower, "John Wiley & Sons"),
        ("de gruyter" in name_lower or "brill" in name_lower, "De Gruyter Brill"),
        ("karger" in name_lower, "Karger Publishers"),
        ("inderscience" in name_lower, "Inderscience Publishers"),
        ("taylor" in name_lower and "francis" in name_lower, "Taylor & Francis Group" + parenthetical),
        ("PeerJ" in name, "Taylor & Francis Group (PeerJ)"),
        (("sage" in name_lower and not parenthetical) or "sage publishing" in name_lower,
         "Sage Publishing" + parenthetical),
        (name == "Cell" or "cell press" in name_lower, "Elsevier (Cell Press)"),
        ("academic press" in name_lower, "Elsevier (Academic Press)"),
        ("elsevier" in name_lower, "Elsevier"),
        ("frontiers" in name_lower, "Frontiers Media SA"),
        ("BMJ" in name, "BMJ Group"),
        ("BioOne Complete" in name, "BioOne"),
        ("OUP" in name or "oxford university press" in name_lower, "Oxford University Press (OUP)"),
        ("CUP" in name or "cambridge university press" in name_lower, "Cambridge University Press (CUP)"),
        ("AAAS" in name or "american association for the advancement of science" in name_lower,
         "American Association for the Advancement of Science (AAAS)"),
        ("AACR" in name or "american association for cancer research" in name_lower,
         "American Association for Cancer Research (AACR)"),
        ("ACS" in name or "american chemical society" in name_lower, "American Chemical Society (ACS)"),
        ("AMA" in name or "american medical association" in name_lower, "American Medical Association (AMA)"),
        ("APA" in name or "american psychological association" in name_lower, "American Psychological Association (APA)"),
        ("APS" in name or "american physiological society" in name_lower, "American Physiological Society (APS)"),
        ("ASM" in name or "american society for microbiology" in name_lower, "American Society for Microbiology (ASM)"),
        ("ERS" in name or "european respiratory society" in name_lower, "European Respiratory Society (ERS)"),
        ("public library of science" in name_lower or "plos" in name_lower, "Public Library of Science (PLoS)"),
        ("PCI" in name or "peer community in" in name_lower, "Peer Community In"),
        ("annual reviews" in name_lower, "Annual Reviews"),
        (all(term in name_lower for term in ("lippincott", "williams", "wilkins")), "Wolters Kluwer (Lippincott)"),
        ("ovid technologies" in name_lower, "Wolters Kluwer (Ovid Technologies)"),
        ("wolters kluwer" in name_lower and "(" not in name_lower and ")" not in name_lower, "Wolters Kluwer"),
        ("bioscientifica" in name_lower, "Bioscientifica Ltd"),
        ("mary ann liebert" in name_lower, "Sage Publishing (Mary Ann Liebert)"),
        ("pensoft" in name_lower, "Pensoft Publishers"),
        ("CSIRO" in name or "commonwealth scientific and industrial research organisation" in name_lower,
         "CSIRO Publishing"),
        ("MIT" in name and "mit press" in name_lower, "MIT Press"),
        ("john libbey" in name_lower or "JLE" in name, "John Libbey Eurotext"),
        (all(term in name_lower for term in ("national", "histoire", "naturelle")),
         "Muséum national d'Histoire naturelle (MNHN)"),
        ("korean society for microbiology and biotechnology" in name_lower or "KSBMB" in name,
         "Korean Society for Microbiology and Biotechnology (KSBMB)"),
        ("cold spring harbor" in name_lower, "Cold Spring Harbor (CSH) Laboratory Press"),
        ("pagepress" in name_lower or "page press publications" in name_lower, "PAGEPress Publications"),
        ("PUF" in name or "presses universitaires de france" in name_lower, "Presses Universitaires de France (PUF)"),
        ("company of biologists" in name_lower, "The Company of Biologists"),
        ("royal society publishing" in name_lower or "the royal society" in name_lower, "The Royal Society"),
        ("EDP Sciences" in name or "china science publishing & media" in name_lower,
         "China Science Publishing & Media (EDP Sciences)"),
    )
    for matches, publisher in rules:
        if matches:
            return publisher
    return clean_string(name)


def standardize_country_name(name: str) -> str:
    """Title-case country names, keeping 'of' lowercase and resolving aliases."""
    if name is None:
        return ""
    s = str(name).strip()
    if not s:
        return ""

    mapping = {
        "united states": "USA",
        "united states of america": "USA",
        "us": "USA",
        "usa": "USA",
        "united kingdom": "UK",
        "great britain": "UK",
        "uk": "UK",
        "england": "UK",
        "the netherlands": "Netherlands",
        "holland": "Netherlands",
        "deutschland": "Germany",
        "swiss": "Switzerland",
        "españa": "Spain",
        "italia": "Italy",
        "brasil": "Brazil",
        "méxico": "Mexico",
        "russian federation": "Russia",
        "south korea": "Republic of Korea (South Korea)",
        "korea": "Republic of Korea (South Korea)",
        "republic of korea": "Republic of Korea (South Korea)",
        "(republic of) korea": "Republic of Korea (South Korea)",
        "czechia": "Czech Republic",
        "türkiye": "Turkey",
        "islamic republic of iran": "Iran",
    }
    # "Of" in the title-cased string is replaced with "of"
    return mapping.get(s.lower(), re.sub(r"\bOf\b", "of", s.title()))


def normalize_institution(name: str) -> str:
    """ Normalize institution names by stripping leading/trailing spaces.
    Return empty string if name is None.
    """
    if name is None:
        return ""
    return str(clean_string(name))
