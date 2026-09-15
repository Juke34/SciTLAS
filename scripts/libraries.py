from __future__ import annotations

import polars as pl
import re
import unicodedata
import gzip
from pathlib import Path


def load_csv(file_path, **kwargs):
    """
    Load a CSV file, handling both compressed (.gz) and uncompressed files.
    By default, all columns are read as Utf8 to avoid type inference issues.
    """
    if file_path.endswith(".gz"):
        with gzip.open(file_path, "rb") as f:
            return pl.read_csv(f, **kwargs)
    else:
        return pl.read_csv(file_path, **kwargs)


def ascii_fallbacks(s: str) -> str:
    """Handle characters that are not removed by unicode normalization.
    """
    # e.g. bad decoding of UTF-8 as Latin-1 or similar
    mojibake = [("¬†", " "), ("√°√±", "an"), ("√º", "u"), ("√§", "a"),
                ("√ß", "ç"), ("‚Äô", "'"), ("√©", "é"), ("√∫", "u"),
                ("√o", "u"), ("√≠", "i"), ("√†", "à"), ("Äö", "")]
    for a, b in mojibake:
        if a in s:
            s = s.replace(a, b)
    # Normalize various dashes to ASCII hyphen
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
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
    """Normalize names for duplicate detection.
    - Lowercase
    - Remove diacritics
    - Replace any sequence of non-alphanumeric characters with a single space
    - Collapse multiple spaces, strip leading/trailing spaces
    """
    if text is None:
        return ""
    s = strip_diacritics(clean_string(text)).lower()
    if s.startswith("the "):
        s = s.replace("the ", "", 1)
    if s.startswith("la "):
        s = s.replace("la ", "", 1)
    if s.startswith("le "):
        s = s.replace("le ", "", 1)
    if s.startswith("les "):
        s = s.replace("les ", "", 1)
    if s.startswith("el "):
        s = s.replace("el ", "", 1)
    if s.startswith("los "):
        s = s.replace("los ", "", 1)
    if s.startswith("las "):
        s = s.replace("las ", "", 1)
    if s.startswith("a "):
        s = s.replace("a ", "", 1)
    if s.startswith("l'"):
        s = s.replace("l'", "", 1)
    if " an " in s:
        s = s.replace(" an ", " ")
    if " of " in s:
        s = s.replace(" of ", " ")
    if " l'" in s:
        s = s.replace(" l'", " ")
    if " and " in s:
        s = s.replace(" and ", " ")
    if "&" in s:
        s = s.replace("&", " ")
    # Remove anything between parentheses
    s = re.sub(r"\(.*?\)", "", s)
    # Remove any non [a-z0-9]
    s = re.sub(r"[^a-z0-9]+", "", s)
    # Collapse spaces and trim
    s = re.sub(r"\s+", " ", s).strip()
    return s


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


def format_Scimago_Rank(df: pl.DataFrame, col: str = "Scimago Rank") -> pl.DataFrame:
    """Format the 'Scimago Rank' column to be a float, removing non-numeric characters."""
    return df.with_columns(
        pl.col(col)
        .cast(pl.Utf8)
        .str.replace_all(",", ".")
        .str.replace_all(r"[^\d.]", "")
        .cast(pl.Float64, strict=True)
        .alias(col)
    )


def normalize_publisher(name: str) -> str:
    """
    Normalize publisher names to standard forms.
    1. Map known variants to standard names.
    2. Remove " Inc." suffix.
    3. Handle specific known encoding issues.
    4. Trim leading/trailing spaces.
    5. Return empty string if name is None.
    """
    if name is None:
        return ""
    name_lower = name.lower()
    if "BMC" in name or "biomed central" in name_lower:
        return "Springer Nature (BioMed Central)"
    elif "springer" in name_lower or "nature" == name_lower or "nature publishing group" in name_lower or "nature research" in name_lower or "nature portfolio" in name_lower:
        return "Springer Nature"
    elif "wiley" in name_lower:
        return "John Wiley & Sons"
    elif "de gruyter" in name_lower or "brill" in name_lower:
        return "De Gruyter Brill"
    elif "karger" in name_lower:
        return "Karger Publishers"
    elif "inderscience" in name_lower:
        return "Inderscience Publishers"
    elif ("taylor" in name_lower) and ("francis" in name_lower) and ("(" not in name_lower):
        return "Taylor & Francis Group"
    elif ("taylor" in name_lower) and ("francis" in name_lower):
        return "Taylor & Francis Group (" + name.split("(", 1)[1]
    elif "PeerJ" in name:
        return "Taylor & Francis Group (PeerJ)"
    elif ("sage" in name_lower) and ("(" not in name_lower):
        return "Sage Publishing"
    elif "sage publishing" in name_lower:
        return "Sage Publishing (" + name.split("(", 1)[1]
    elif "Cell" == name or "cell press" in name_lower:
        return "Elsevier (Cell Press)"
    elif "academic press" in name_lower:
        return "Elsevier (Academic Press)"
    elif "elsevier" in name_lower:
        return "Elsevier"
    elif "frontiers" in name_lower:
        return "Frontiers Media SA"
    elif "BMJ" in name:
        return "BMJ Group"
    elif "BioOne Complete" in name:
        return "BioOne"
    elif "OUP" in name or "oxford university press" in name_lower:
        return "Oxford University Press (OUP)"
    elif "CUP" in name or "cambridge university press" in name_lower:
        return "Cambridge University Press (CUP)"
    elif "AAAS" in name or "american association for the advancement of science" in name_lower:
        return "American Association for the Advancement of Science (AAAS)"
    elif "AACR" in name or "american association for cancer research" in name_lower:
        return "American Association for Cancer Research (AACR)"
    elif "ACS" in name or "american chemical society" in name_lower:
        return "American Chemical Society (ACS)"
    elif "AMA" in name or "american medical association" in name_lower:
        return "American Medical Association (AMA)"
    elif "APA" in name or "american psychological association" in name_lower:
        return "American Psychological Association (APA)"
    elif "APS" in name or "american physiological society" in name_lower:
        return "American Physiological Society (APS)"
    elif "ASM" in name or "american society for microbiology" in name_lower:
        return "American Society for Microbiology (ASM)"
    elif "ERS" in name or "european respiratory society" in name_lower:
        return "European Respiratory Society (ERS)"
    elif "public library of science" in name_lower or "plos" in name_lower:
        return "Public Library of Science (PLoS)"
    elif "PCI" in name or "peer community in" in name_lower:
        return "Peer Community In"
    elif "annual reviews" in name_lower:
        return "Annual Reviews"
    elif "lippincott" in name_lower and "williams" in name_lower and "wilkins" in name_lower:
        return "Wolters Kluwer (Lippincott)"
    elif "ovid technologies" in name_lower:
        return "Wolters Kluwer (Ovid Technologies)"
    elif "wolters kluwer" in name_lower and "(" not in name_lower and ")" not in name_lower:
        return "Wolters Kluwer"
    elif "bioscientifica" in name_lower:
        return "Bioscientifica Ltd"
    elif "mary ann liebert" in name_lower:
        return "Sage Publishing (Mary Ann Liebert)"
    elif "pensoft publishers" in name_lower or "pensoft" in name_lower:
        return "Pensoft Publishers"
    elif "CSIRO" in name or "commonwealth scientific and industrial research organisation" in name_lower:
        return "CSIRO Publishing"
    elif "MIT" in name and "mit press" in name_lower:
        return "MIT Press"
    elif "john libbey" in name_lower or "JLE" in name:
        return "John Libbey Eurotext"
    elif "national" in name_lower and "histoire" in name_lower and "naturelle" in name_lower:
        return "Muséum national d'Histoire naturelle (MNHN)"
    elif "korean society for microbiology and biotechnology" in name_lower or "KSBMB" in name:
        return "Korean Society for Microbiology and Biotechnology (KSBMB)"
    elif "cold spring harbor" in name_lower:
        return "Cold Spring Harbor (CSH) Laboratory Press"
    elif "pagepress" in name_lower or "page press publications" in name_lower:
        return "PAGEPress Publications"
    elif "PUF" in name or "presses universitaires de france" in name_lower:
        return "Presses Universitaires de France (PUF)"
    elif "company of biologists" in name_lower:
        return "The Company of Biologists"
    elif "royal society publishing" in name_lower or "the royal society" in name_lower:
        return "The Royal Society"
    elif "EDP Sciences" in name or "china science publishing & media" in name_lower:
        return "China Science Publishing & Media (EDP Sciences)"
    return str(clean_string(name))


def standardize_country_name(name: str) -> str:
    """Standardize country names to common abbreviations and names.
    Maps various country name variants to standard forms.
    """
    if name is None:
        return ""
    s = str(name).strip()
    if not s:
        return ""

    s_lower = s.lower()
    mapping = {
        "united states": "USA",
        "united states of america": "USA",
        "us": "USA",
        "usa": "USA",
        "united kingdom": "UK",
        "great britain": "UK",
        "uk": "UK",
        "england": "UK",
        "netherlands": "Netherlands",
        "the netherlands": "Netherlands",
        "holland": "Netherlands",
        "germany": "Germany",
        "deutschland": "Germany",
        "uk / germany": "Germany / UK",
        "france": "France",
        "switzerland": "Switzerland",
        "swiss": "Switzerland",
        "spain": "Spain",
        "españa": "Spain",
        "italy": "Italy",
        "italia": "Italy",
        "canada": "Canada",
        "australia": "Australia",
        "china": "China",
        "japan": "Japan",
        "india": "India",
        "brazil": "Brazil",
        "brasil": "Brazil",
        "mexico": "Mexico",
        "méxico": "Mexico",
        "argentina": "Argentina",
        "russia": "Russia",
        "russian federation": "Russia",
        "south korea": "Republic of Korea (South Korea)",
        "republic of Korea (south korea)": "Republic of Korea (South Korea)",
        "korea": "Republic of Korea (South Korea)",
        "republic of korea": "Republic of Korea (South Korea)",
        "(republic of) korea": "Republic of Korea (South Korea)",
        "new zealand": "New Zealand",
        "poland": "Poland",
        "portugal": "Portugal",
        "austria": "Austria",
        "belgium": "Belgium",
        "denmark": "Denmark",
        "finland": "Finland",
        "sweden": "Sweden",
        "norway": "Norway",
        "ireland": "Ireland",
        "czech republic": "Czech Republic",
        "czechia": "Czech Republic",
        "hungary": "Hungary",
        "romania": "Romania",
        "greece": "Greece",
        "turkey": "Turkey",
        "türkiye": "Turkey",
        "south africa": "South Africa",
        "egypt": "Egypt",
        "iran": "Iran",
        "islamic republic of iran": "Iran",
        "israel": "Israel",
        "saudi arabia": "Saudi Arabia",
    }

    if s_lower in mapping:
        return mapping[s_lower]
    # Return capitalized version if not in mapping
    return s


def normalize_institution(name: str) -> str:
    """ Normalize institution names by stripping leading/trailing spaces.
    Return empty string if name is None.
    """
    if name is None:
        return ""
    return str(clean_string(name))