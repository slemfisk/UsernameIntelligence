"""The holdout corpus (version ``HOLDOUT_VERSION``): written after the Phase 8 detection rules
were frozen, and never used to change them.

Its labels were assigned by asking "what should a careful, conservative detector answer from
this evidence?" BEFORE the detector was run on it. Disagreements are reported as findings, not
fixed by editing labels or rules. Honest scope: the same developer wrote both corpora, so this is
a holdout, not an externally sourced corpus; an external one is still needed.

Sites live under ``https://holdout.test/<site id>/``. Nothing here contacts a real site.
"""

import json
from typing import Any

from username_intel.engine.common import Verdict
from username_intel.engine.transport import ErrorKind
from username_intel.evaluation.corpus import CONTROL_NAME, HTML, JSON, page, r
from username_intel.evaluation.models import Corpus, Fixture, FixtureResponse, Truth
from username_intel.models import Site

HOLDOUT_VERSION = "holdout-1"
HOST = "holdout.test"
FIRST_RUN_DISAGREEMENTS: dict[str, str] = {
    # frozen evidence of the first run (docs/evidence/holdout-1-first-run.txt); never edited
    "h-jsonv2-truncated": "found",  # substring fallback answers on a malformed JSON body
    "h-dynamic-sidebar-conflict": "found",  # m_string at a non-m_code status only contradicts
    "h-softlike-404-pipe": "unknown",  # "404 | Site": a bare 404 counts only as the whole title
    "h-fr-missing-unaccented": "unknown",  # matching is accent-sensitive
    "h-pt-missing-unaccented": "unknown",  # matching is accent-sensitive
}
RESOLVED_FINDINGS: dict[str, str] = {
    # baseline update 1 (Phase 10, docs/detection-quality.md): the detector changed, the labels
    # did not (tests/test_quality.py checks the label digest). These four cases informed the
    # fixes, so they no longer count as unseen holdout evidence.
    "h-jsonv2-truncated": "DET-3: response integrity stage (rule response_truncated)",
    "h-softlike-404-pipe": "DET-5: 404 as a whole title segment",
    "h-fr-missing-unaccented": "DET-5: accent-insensitive phrase matching",
    "h-pt-missing-unaccented": "DET-5: accent-insensitive phrase matching",
}
KNOWN_DISAGREEMENTS: dict[str, str] = {
    k: v for k, v in FIRST_RUN_DISAGREEMENTS.items() if k not in RESOLVED_FINDINGS
}
"""Holdout cases the detector answers differently from the label, with what it answers."""

E, M, X = Truth.EXISTS, Truth.MISSING, Truth.INDETERMINATE
FOUND, NOT_FOUND, UNKNOWN = Verdict.FOUND, Verdict.NOT_FOUND, Verdict.UNKNOWN
BLOCKED, ERROR = Verdict.BLOCKED, Verdict.ERROR
MEMBER = '<div class="member-card">'


def _site(
    sid: str,
    cat: str,
    *,
    e_string: str,
    m_string: str = "",
    e_code: int = 200,
    m_code: int = 404,
    languages: list[str] | None = None,
) -> Site:
    data: dict[str, Any] = {
        "id": sid,
        "name": f"H-{sid}",
        "uri_check": f"https://{HOST}/{sid}/{{account}}",
        "e_code": e_code,
        "e_string": e_string,
        "m_code": m_code,
        "m_string": m_string,
        "known": ["alice"],
        "cat": cat,
    }
    if languages:
        data["languages"] = languages
    return Site.model_validate_json(json.dumps(data))


def _f(
    fid: str,
    sid: str,
    user: str,
    truth: Truth,
    expected: Verdict,
    scenario: str,
    *responses: FixtureResponse,
    **kw: Any,
) -> Fixture:
    return Fixture(
        id=f"h-{fid}",
        site_id=sid,
        username=user,
        truth=truth,
        expected=expected,
        scenario=scenario,
        responses=list(responses),
        **kw,
    )


# --- multilingual: every implemented language ------------------------------------------------
# (language, canonical title, upper-case, with punctuation, similar-but-valid profile title)
LANGUAGE_CASES: list[tuple[str, str, str, str, str]] = [
    (
        "en",
        "Page not found",
        "PAGE NOT FOUND",
        "Sorry!—page not found.",
        "Notfound Records - alice",
    ),
    (
        "de",
        "Seite nicht gefunden",
        "SEITE NICHT GEFUNDEN",
        "»Seite nicht gefunden«",
        "Nichtgefundenes Glück - Profil",
    ),
    (
        "fr",
        "Page introuvable",
        "PAGE INTROUVABLE",
        "« Page introuvable » !",
        "Les Introuvables - collection",
    ),
    (
        "es",
        "Página no encontrada",
        "PÁGINA NO ENCONTRADA",
        "¡Página no encontrada!",
        "Noencontrado Studio - perfil",
    ),
    (
        "pt",
        "Página não encontrada",
        "PÁGINA NÃO ENCONTRADA",
        "Ops! Página não encontrada.",
        "Existe Arte - perfil",
    ),
    (
        "it",
        "Pagina non trovata",
        "PAGINA NON TROVATA",
        "Pagina non trovata :(",
        "Trovata la pagina di alice",
    ),
    (
        "nl",
        "Pagina niet gevonden",
        "PAGINA NIET GEVONDEN",
        "Oeps... pagina niet gevonden!",
        "Gevonden: profiel van alice",
    ),
    (
        "nb",
        "Siden finnes ikke",
        "SIDEN FINNES IKKE",
        "Oi! Siden finnes ikke.",
        "Finnes det? Profil",
    ),
    (
        "sv",
        "Sidan hittades inte",
        "SIDAN HITTADES INTE",
        "Hoppsan - sidan hittades inte!",
        "Hittades: alice profil",
    ),
    (
        "da",
        "Siden blev ikke fundet",
        "SIDEN BLEV IKKE FUNDET",
        "Ups: siden blev ikke fundet.",
        "Fundet - profil",
    ),
    (
        "pl",
        "Nie znaleziono strony",
        "NIE ZNALEZIONO STRONY",
        "Błąd: nie znaleziono strony.",
        "Znaleziono profil alice",
    ),
    (
        "ru",
        "Страница не найдена",
        "СТРАНИЦА НЕ НАЙДЕНА",
        "Ошибка: страница не найдена!",
        "Найдена новая музыка - профиль",
    ),
]
# accent-free spellings a site might serve; a careful detector would still call them not found
UNACCENTED = {"fr": "Page non trouvee", "pt": "Pagina nao encontrada", "es": "Pagina no encontrada"}


def _language_block() -> tuple[list[Site], list[Fixture]]:
    sites: list[Site] = []
    fx: list[Fixture] = []
    for lang, canonical, upper, punct, trap in LANGUAGE_CASES:
        sid = f"lang-{lang}"
        sites.append(_site(sid, "social", e_string=MEMBER, languages=[lang]))
        missing = [("canonical", canonical), ("case", upper), ("punctuation", punct)]
        if lang in UNACCENTED:
            missing.append(("unaccented", UNACCENTED[lang]))
        fx.append(
            _f(
                f"{lang}-found",
                sid,
                "alice",
                E,
                FOUND,
                f"lang_{lang}_found",
                r(f"/{sid}/alice", 200, page("alice", f"{MEMBER}alice</div>"), HTML),
            )
        )
        for i, (variant, title) in enumerate(missing):
            fx.append(
                _f(
                    f"{lang}-missing-{variant}",
                    sid,
                    f"miss{i}",
                    M,
                    NOT_FOUND,
                    f"lang_{lang}_{variant}",
                    r(f"/{sid}/miss{i}", 200, page(title, "<p>.</p>"), HTML),
                )
            )
        fx.append(
            _f(
                f"{lang}-trap",
                sid,
                "trapuser",
                E,
                FOUND,
                f"lang_{lang}_trap",
                r(f"/{sid}/trapuser", 200, page(trap, f"{MEMBER}trapuser</div>"), HTML),
                note="a valid profile whose title only resembles a not-found phrase",
            )
        )
    # no language metadata: English only
    sites.append(_site("nolang", "misc", e_string=MEMBER))
    for i, (lang, title) in enumerate(
        [
            ("de", "Seite nicht gefunden"),
            ("ru", "Страница не найдена"),
            ("pl", "Nie znaleziono strony"),
        ]
    ):
        fx.append(
            _f(
                f"nolang-{lang}",
                "nolang",
                f"u{i}",
                M,
                UNKNOWN,
                "undeclared_language",
                r(f"/nolang/u{i}", 200, page(title, "<p>.</p>"), HTML),
                note="no languages declared: only English phrases may be used",
            )
        )
    fx.append(
        _f(
            "nolang-en",
            "nolang",
            "u9",
            M,
            NOT_FOUND,
            "undeclared_language_english",
            r("/nolang/u9", 200, page("Page not found", "<p>.</p>"), HTML),
        )
    )
    # a declared language without a collection, and cross-language scoping
    sites.append(_site("lang-fi", "misc", e_string=MEMBER, languages=["fi"]))
    fx.append(
        _f(
            "fi-missing",
            "lang-fi",
            "u1",
            M,
            UNKNOWN,
            "unsupported_language",
            r("/lang-fi/u1", 200, page("Sivua ei löytynyt", "<p>.</p>"), HTML),
        )
    )
    fx.append(
        _f(
            "fi-english",
            "lang-fi",
            "u2",
            M,
            UNKNOWN,
            "unsupported_language",
            r("/lang-fi/u2", 200, page("Page not found", "<p>.</p>"), HTML),
            note="English is not applied to a site that declares only Finnish",
        )
    )
    fx.append(
        _f(
            "de-french-title",
            "lang-de",
            "u7",
            M,
            UNKNOWN,
            "language_scope",
            r("/lang-de/u7", 200, page("Page introuvable", "<p>.</p>"), HTML),
            note="a French phrase on a German-only site",
        )
    )
    return sites, fx


# --- general scenarios -------------------------------------------------------------------------


def _general() -> tuple[list[Site], list[Fixture]]:
    sites = [
        _site(
            "socialx",
            "social",
            e_string="data-profile-id=",
            m_string="This account doesn't exist",
            languages=["en"],
        ),
        _site(
            "jsonv2", "coding", e_string='"id":', m_string='"error": "not_found"', languages=["en"]
        ),
        _site("catchall2", "misc", e_string='<div id="app-shell">', languages=["en"]),
        _site("softlike", "blog", e_string='<div class="author-bio">', languages=["en"]),
        _site("redir2", "music", e_string='<section id="artist">', languages=["en"]),
        _site("walls", "dating", e_string='<div class="match">', languages=["en"]),
        _site(
            "conflict2",
            "tech",
            e_code=200,
            m_code=200,
            e_string='"active": true',
            m_string='"active": false',
            languages=["en"],
        ),
        _site(
            "dynamic",
            "news",
            e_string='<span class="byline">',
            m_string="No such writer",
            languages=["en"],
        ),
        _site("transport", "misc", e_string='"id":', languages=["en"]),
        _site("weakdef", "shopping", e_string="Profile", languages=["en"]),
        _site(
            "private404",
            "social",
            e_string='<div class="wall">',
            m_string="Nobody here",
            languages=["en"],
        ),
    ]
    bio = '<div class="author-bio">'
    garbage = "".join(chr(c) for c in (0, 1, 2, 0xFFFD, 0x7F)) * 20
    fx = [
        # profiles: existing, missing, private, suspended, generic template
        _f(
            "socialx-found",
            "socialx",
            "alice",
            E,
            FOUND,
            "found",
            r("/socialx/alice", 200, page("alice", '<div data-profile-id="991">alice</div>'), HTML),
        ),
        _f(
            "socialx-missing",
            "socialx",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/socialx/bob", 404, page("X", "<p>This account doesn't exist</p>"), HTML),
        ),
        _f(
            "socialx-private",
            "socialx",
            "carol",
            E,
            UNKNOWN,
            "private_profile",
            r("/socialx/carol", 200, page("carol", "<p>This account is private</p>"), HTML),
            note="the account exists but shows nothing; no signature either way",
        ),
        _f(
            "socialx-suspended",
            "socialx",
            "dave",
            X,
            UNKNOWN,
            "suspended_profile",
            r("/socialx/dave", 200, page("Account suspended", "<p>suspended</p>"), HTML),
        ),
        _f(
            "socialx-generic-template",
            "socialx",
            "erin",
            M,
            UNKNOWN,
            "generic_profile_page",
            r(
                "/socialx/erin",
                200,
                page("Profile", '<div data-profile-id="">{account}</div>'),
                HTML,
            ),
            control=[
                r(
                    f"/socialx/{CONTROL_NAME}",
                    200,
                    page("Profile", '<div data-profile-id="">{account}</div>'),
                    HTML,
                )
            ],
            note="the same empty template for any name; the control reveals it",
        ),
        # malformed and odd responses
        _f(
            "jsonv2-found",
            "jsonv2",
            "alice",
            E,
            FOUND,
            "found",
            r("/jsonv2/alice", 200, '{"id": 7, "name": "{account}"}', JSON),
        ),
        _f(
            "jsonv2-missing",
            "jsonv2",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/jsonv2/bob", 404, '{"error": "not_found"}', JSON),
        ),
        _f(
            "jsonv2-truncated",
            "jsonv2",
            "carol",
            X,
            UNKNOWN,
            "malformed_json",
            r("/jsonv2/carol", 200, '{"id": 7, "na', JSON),
            note="a truncated body: the bytes contain the marker but the document is broken",
        ),
        _f(
            "jsonv2-wrong-type",
            "jsonv2",
            "dave",
            E,
            FOUND,
            "wrong_content_type",
            r("/jsonv2/dave", 200, '{"id": 8, "name": "{account}"}', HTML),
        ),
        _f(
            "jsonv2-empty",
            "jsonv2",
            "erin",
            X,
            UNKNOWN,
            "empty_body",
            r("/jsonv2/erin", 200, "", JSON),
        ),
        _f(
            "jsonv2-server-error",
            "jsonv2",
            "frank",
            X,
            UNKNOWN,
            "server_error",
            r("/jsonv2/frank", 500, '{"error": "internal"}', JSON),
        ),
        _f(
            "jsonv2-garbage",
            "jsonv2",
            "gina",
            X,
            UNKNOWN,
            "binary_garbage",
            r("/jsonv2/gina", 200, garbage, {"Content-Type": "application/octet-stream"}),
        ),
        # catch-all with differing CSRF tokens and hydration data
        _f(
            "catchall2-exists",
            "catchall2",
            "alice",
            E,
            UNKNOWN,
            "catch_all",
            r(
                "/catchall2/alice",
                200,
                page(
                    "{account} | App", '<div id="app-shell"></div><input name=csrf value="Ab9xQ7">'
                ),
                HTML,
            ),
            control=[
                r(
                    f"/catchall2/{CONTROL_NAME}",
                    200,
                    page(
                        "{account} | App",
                        '<div id="app-shell"></div><input name=csrf value="Zt3kL2">',
                    ),
                    HTML,
                )
            ],
        ),
        _f(
            "catchall2-missing",
            "catchall2",
            "bob",
            M,
            UNKNOWN,
            "catch_all",
            r(
                "/catchall2/bob",
                200,
                page(
                    "{account} | App", '<div id="app-shell"></div><input name=csrf value="Qq1wE5">'
                ),
                HTML,
            ),
            control=[
                r(
                    f"/catchall2/{CONTROL_NAME}",
                    200,
                    page(
                        "{account} | App",
                        '<div id="app-shell"></div><input name=csrf value="Mm8nB4">',
                    ),
                    HTML,
                )
            ],
        ),
        # soft 404 variants
        _f(
            "softlike-404-pipe",
            "softlike",
            "bob",
            M,
            NOT_FOUND,
            "soft_404_title",
            r("/softlike/bob", 200, page("404 | Softlike", "<p>.</p>"), HTML),
            note="'404 | Site' is a classic not-found title",
        ),
        _f(
            "softlike-could-not",
            "softlike",
            "carol",
            M,
            NOT_FOUND,
            "soft_404_title",
            r("/softlike/carol", 200, page("Oops, this page could not be found", "<p>.</p>"), HTML),
        ),
        _f(
            "softlike-h1",
            "softlike",
            "dave",
            M,
            NOT_FOUND,
            "soft_404_heading",
            r(
                "/softlike/dave",
                200,
                page("Softlike", "<p>.</p>", h1="Sorry, we couldn't find that page"),
                HTML,
            ),
        ),
        _f(
            "softlike-title-trap",
            "softlike",
            "erin",
            E,
            UNKNOWN,
            "soft_404_conflict",
            r("/softlike/erin", 200, page("Things not found in nature", f"{bio}erin</div>"), HTML),
            note="signature present but the title contains 'not found': conflicting, so unknown",
        ),
        _f(
            "softlike-redesign",
            "softlike",
            "frank",
            E,
            UNKNOWN,
            "changed_layout",
            r("/softlike/frank", 200, page("frank's notes", "<p>new layout</p>"), HTML),
        ),
        # redirects
        _f(
            "redir2-trailing-slash",
            "redir2",
            "alice",
            E,
            FOUND,
            "redirect_trailing_slash",
            r("/redir2/alice", 301, "", {"Location": "/redir2/alice/"}),
            r("/redir2/alice/", 200, page("alice", '<section id="artist">alice</section>'), HTML),
        ),
        _f(
            "redir2-two-hops",
            "redir2",
            "bob",
            E,
            FOUND,
            "redirect_chain",
            r("/redir2/bob", 301, "", {"Location": "/r/bob"}),
            r("/r/bob", 302, "", {"Location": "/artist/bob"}),
            r("/artist/bob", 200, page("bob", '<section id="artist">bob</section>'), HTML),
        ),
        _f(
            "redir2-home-query",
            "redir2",
            "carol",
            M,
            NOT_FOUND,
            "redirect_root",
            r("/redir2/carol", 302, "", {"Location": "/?notfound=1"}),
            r("/?notfound=1", 200, page("Welcome", "<p>home</p>"), HTML),
        ),
        _f(
            "redir2-signup",
            "redir2",
            "dave",
            M,
            UNKNOWN,
            "redirect_elsewhere",
            r("/redir2/dave", 302, "", {"Location": "/signup"}),
            r("/signup", 200, page("Join", "<p>sign up</p>"), HTML),
        ),
        _f(
            "redir2-login",
            "redir2",
            "erin",
            X,
            BLOCKED,
            "login_wall",
            r("/redir2/erin", 302, "", {"Location": "/account/login?r=1"}),
            r("/account/login", 200, page("Log in", "<form></form>"), HTML),
        ),
        _f(
            "redir2-loop",
            "redir2",
            "frank",
            X,
            ERROR,
            "redirect_loop",
            transport_error=ErrorKind.REDIRECT_LOOP,
            replay_only=True,
        ),
        # access control
        _f("walls-401", "walls", "a1", X, BLOCKED, "auth_required", r("/walls/a1", 401, "", HTML)),
        _f(
            "walls-waf",
            "walls",
            "a2",
            X,
            BLOCKED,
            "waf_captcha",
            r("/walls/a2", 405, "", {"x-amzn-waf-action": "captcha"}),
        ),
        _f(
            "walls-challenge",
            "walls",
            "a3",
            X,
            BLOCKED,
            "challenge",
            r("/walls/a3", 503, page("Just a moment..."), HTML),
        ),
        _f("walls-429", "walls", "a4", X, BLOCKED, "rate_limited", r("/walls/a4", 429, "", HTML)),
        _f(
            "walls-datadome",
            "walls",
            "a5",
            X,
            BLOCKED,
            "captcha",
            r("/walls/a5", 403, "blocked", {"x-datadome": "protected"}),
        ),
        _f(
            "walls-turnstile-profile",
            "walls",
            "a6",
            E,
            FOUND,
            "suggestive_block",
            r(
                "/walls/a6",
                200,
                page("a6", '<div class="match">a6</div><div class="cf-turnstile"></div>'),
                HTML,
            ),
        ),
        _f(
            "walls-plain-403",
            "walls",
            "a7",
            X,
            UNKNOWN,
            "plain_forbidden",
            r("/walls/a7", 403, page("Forbidden", "<p>no</p>"), HTML),
        ),
        # conflicting JSON signals on shared status codes
        _f(
            "conflict2-active",
            "conflict2",
            "alice",
            E,
            FOUND,
            "found",
            r("/conflict2/alice", 200, '{"user": {"active": true}}', JSON),
        ),
        _f(
            "conflict2-inactive",
            "conflict2",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/conflict2/bob", 200, '{"user": {"active": false}}', JSON),
        ),
        _f(
            "conflict2-string-true",
            "conflict2",
            "carol",
            X,
            UNKNOWN,
            "type_mismatch",
            r("/conflict2/carol", 200, '{"user": {"active": "true"}}', JSON),
        ),
        _f(
            "conflict2-both",
            "conflict2",
            "dave",
            X,
            UNKNOWN,
            "conflicting_signatures",
            r("/conflict2/dave", 200, '{"a": {"active": true}, "b": {"active": false}}', JSON),
        ),
        # dynamic content
        _f(
            "dynamic-found",
            "dynamic",
            "alice",
            E,
            FOUND,
            "dynamic_template",
            r(
                "/dynamic/alice",
                200,
                page("alice", '<span class="byline">alice</span><div>ad 88213 at 1764500000</div>'),
                HTML,
            ),
        ),
        _f(
            "dynamic-missing",
            "dynamic",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/dynamic/bob", 404, page("x", "<p>No such writer</p><!-- req 7f3a9c -->"), HTML),
        ),
        _f(
            "dynamic-sidebar-conflict",
            "dynamic",
            "carol",
            E,
            UNKNOWN,
            "conflicting_signatures",
            r(
                "/dynamic/carol",
                200,
                page(
                    "carol", '<span class="byline">carol</span><aside>No such writer: dan</aside>'
                ),
                HTML,
            ),
        ),
        # transport failures
        *[
            _f(
                f"transport-{kind.value}",
                "transport",
                f"t{i}",
                X,
                ERROR,
                "transport_error",
                transport_error=kind,
                replay_only=True,
            )
            for i, kind in enumerate(
                (
                    ErrorKind.CONNECT,
                    ErrorKind.TLS,
                    ErrorKind.DNS,
                    ErrorKind.TOO_LARGE,
                    ErrorKind.POLICY,
                )
            )
        ],
        # dataset limits (recorded on purpose)
        _f(
            "weakdef-found",
            "weakdef",
            "alice",
            E,
            FOUND,
            "found",
            r("/weakdef/alice", 200, page("Profile", "<p>alice</p>"), HTML),
        ),
        _f(
            "weakdef-false-positive",
            "weakdef",
            "bob",
            M,
            FOUND,
            "weak_signature_false_positive",
            r("/weakdef/bob", 200, page("Profile", "<p>no such user</p>"), HTML),
            note="the signature 'Profile' is on every page: a definition problem",
        ),
        _f(
            "private404-found",
            "private404",
            "alice",
            E,
            FOUND,
            "found",
            r("/private404/alice", 200, page("alice", '<div class="wall">alice</div>'), HTML),
        ),
        _f(
            "private404-private",
            "private404",
            "bob",
            E,
            NOT_FOUND,
            "private_profile_false_negative",
            r("/private404/bob", 404, page("x", "<p>Nobody here</p>"), HTML),
            note="private profiles answer like missing ones: a definition limit",
        ),
    ]
    return sites, fx


def build_holdout() -> Corpus:
    lang_sites, lang_fx = _language_block()
    gen_sites, gen_fx = _general()
    corpus = Corpus(
        version=HOLDOUT_VERSION, sites=gen_sites + lang_sites, fixtures=gen_fx + lang_fx
    )
    ids = [f.id for f in corpus.fixtures]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate holdout fixture IDs")
    return corpus
