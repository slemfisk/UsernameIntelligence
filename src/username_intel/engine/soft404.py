"""Generic "not found" phrases per language, and conservative phrase matching (Phase 8).

Which collections apply is decided by the site's declared ``languages`` (dataset metadata);
a site without that metadata gets English only (the pre-Phase-8 behaviour). Phrases are
matched on whole words in the page title or first heading, never as substrings: "404" inside
"Studio 4040" is not a match. A bare "404" counts only as the entire title.

Phase 10 (DET-5): matching ignores accents (NFKD, combining marks dropped) on both sides, so
"Page non trouvee" matches "page non trouvée", still whole-word and only for the site's
declared languages. A bare "404" also counts as a whole title SEGMENT between spaced
separators ("404 | Site", "Site - 404"), never inside a word or number.

Every phrase here is a constant; dataset-provided phrases (``soft_404.titles``) go through the
same escaped, literal matching, so no dataset text is ever compiled as a regex.
"""

import re
import unicodedata
from functools import lru_cache

MAX_TEXT = 300
"""Title/heading text considered (normalized), so matching cost is bounded."""

PHRASES: dict[str, tuple[str, ...]] = {
    "en": (
        "page not found",
        "not found",
        "404 not found",
        "error 404",
        "user not found",
        "profile not found",
        "no such user",
        "does not exist",
        "doesn't exist",
        "couldn't find",
        "could not be found",
        "page unavailable",
        "this page isn't available",
    ),
    "de": (
        "seite nicht gefunden",
        "nicht gefunden",
        "existiert nicht",
        "fehler 404",
        "seite existiert nicht",
    ),
    "fr": ("page introuvable", "introuvable", "page non trouvée", "n'existe pas", "erreur 404"),
    "es": ("página no encontrada", "no encontrado", "no encontrada", "no existe", "error 404"),
    "pt": ("página não encontrada", "não encontrado", "não encontrada", "não existe", "erro 404"),
    "it": ("pagina non trovata", "non trovato", "non trovata", "non esiste", "errore 404"),
    "nl": ("pagina niet gevonden", "niet gevonden", "bestaat niet"),
    "nb": ("siden finnes ikke", "fant ikke siden", "ikke funnet", "finnes ikke"),
    "sv": ("sidan hittades inte", "hittades inte", "finns inte"),
    "da": ("siden blev ikke fundet", "ikke fundet", "findes ikke"),
    "pl": ("nie znaleziono strony", "nie znaleziono", "nie istnieje"),
    "ru": ("страница не найдена", "не найдено", "не найдена", "не существует"),
}
EXACT_TITLES = frozenset({"404"})
"""Language-neutral whole-title matches that would be too broad as phrases."""


# | : - plus middle dot, bullet, en dash, em dash (code points: no look-alike characters in source)
_SEPARATORS = "|:-" + "".join(map(chr, (0xB7, 0x2022, 0x2013, 0x2014)))
_TITLE_SEPARATOR = re.compile(rf"\s+[{re.escape(_SEPARATORS)}]\s+")


def _unaccent(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalize(text: str) -> str:
    return _unaccent(" ".join(text[: MAX_TEXT * 4].split()).casefold())[:MAX_TEXT]


def exact_title(text: str, username: str) -> str | None:
    """A language-neutral not-found title ("404"), alone or as one separator-delimited segment."""
    name = normalize(username)
    for segment in _TITLE_SEPARATOR.split(normalize(text)):
        if segment in EXACT_TITLES and segment not in name:
            return segment
    return None


@lru_cache(maxsize=512)
def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    # escaped literal on word boundaries; linear time, whatever the phrase contains
    return re.compile(rf"(?<!\w){re.escape(normalize(phrase))}(?!\w)")


def phrases_for(languages: list[str] | None) -> tuple[str, ...]:
    """Phrase collections for the declared languages (primary subtag: "pt-BR" -> "pt")."""
    tags = [tag.split("-")[0].casefold() for tag in languages] if languages else ["en"]
    seen: dict[str, None] = {}
    for tag in tags:
        for phrase in PHRASES.get(tag, ()):
            seen.setdefault(phrase, None)
    return tuple(seen)


def find_phrase(text: str, phrases: tuple[str, ...] | list[str], username: str) -> str | None:
    """The first phrase found on word boundaries in ``text``, ignoring phrases that are part
    of the username itself (a user called "notfound" is not a not-found page)."""
    norm = normalize(text)
    if not norm:
        return None
    name = normalize(username)
    for phrase in phrases:
        if normalize(phrase) in name:
            continue
        if _phrase_pattern(phrase).search(norm):
            return phrase
    return None
