"""The synthetic, labeled evaluation corpus (version ``CORPUS_VERSION``).

Every fixture is a username on a synthetic site plus the exact HTTP responses that site gives,
with two labels:
- ``truth``: whether the account exists (or ``indeterminate`` when the response can't tell);
- ``expected``: what a correct, *conservative* detector should answer from that evidence alone.

The sites live under ``https://bench.test/<site id>/``. The benchmark replays the responses
through the real detection and confidence code; the test suite also serves them from a local
HTTPS mock server through the real transport. Nothing here contacts any real site.

The corpus is hand-written and small: it measures the detection *rules* against known
situations. It says nothing about how often each situation occurs on real sites.
"""

import json
from typing import Any

import httpx

from username_intel.engine.common import HttpResponse, Verdict
from username_intel.engine.detection import response_fingerprint
from username_intel.engine.transport import ErrorKind
from username_intel.evaluation.models import Corpus, Fixture, FixtureResponse, Truth
from username_intel.models import Site

CORPUS_VERSION = "1"
HOST = "bench.test"
CONTROL_NAME = "zqbenchcontrol7"
HTML = {"Content-Type": "text/html; charset=utf-8"}
JSON = {"Content-Type": "application/json"}

E, M, X = Truth.EXISTS, Truth.MISSING, Truth.INDETERMINATE
FOUND, NOT_FOUND, UNKNOWN = Verdict.FOUND, Verdict.NOT_FOUND, Verdict.UNKNOWN
BLOCKED, ERROR = Verdict.BLOCKED, Verdict.ERROR


def page(title: str, body: str = "", *, h1: str = "", head: str = "") -> str:
    heading = f"<h1>{h1}</h1>" if h1 else ""
    return (
        f"<!doctype html><html><head><title>{title}</title>{head}</head>"
        f"<body>{heading}{body}<footer>bench.test</footer></body></html>"
    )


def r(
    path: str, status: int, body: str = "", headers: dict[str, str] | None = None
) -> FixtureResponse:
    return FixtureResponse(path=path, status=status, headers=headers or {}, body=body)


def site(
    sid: str,
    cat: str,
    *,
    e_string: str,
    m_string: str = "",
    e_code: int = 200,
    m_code: int = 404,
    known: list[str],
    languages: list[str] | None = None,
    soft_404: dict[str, Any] | None = None,
) -> Site:
    data: dict[str, Any] = {
        "id": sid,
        "name": sid.title(),
        "uri_check": f"https://{HOST}/{sid}/{{account}}",
        "e_code": e_code,
        "e_string": e_string,
        "m_code": m_code,
        "m_string": m_string,
        "known": known,
        "cat": cat,
    }
    if languages:
        data["languages"] = languages
    if soft_404:
        data["soft_404"] = soft_404
    return Site.model_validate_json(json.dumps(data))


# --- a page whose fingerprint (not its wording) marks it as the not-found page ---------------

_FP_PAGE = page("Browse · request {rid}", '<div class="grid">Popular uploads</div>')


def _fingerprint_of_generic_page() -> str:
    body = _FP_PAGE.replace("{rid}", "a1b2c3d4e5f6")
    response = HttpResponse(
        f"https://{HOST}/fpsite/anyone", 200, httpx.Headers(HTML), body.encode()
    )
    return response_fingerprint(response, "anyone").digest


def _sites() -> list[Site]:
    return [
        site(
            "jsonapi",
            "coding",
            e_string='"login":',
            m_string='"message": "Not Found"',
            known=["alice", "carol"],
            languages=["en"],
        ),
        site(
            "htmlprofile",
            "social",
            e_string='<div class="profile-card">',
            m_string="Sorry, nobody by that name",
            known=["alice", "frank"],
            languages=["en"],
        ),
        site(
            "softpage", "blog", e_string='<article class="user">', known=["alice"], languages=["en"]
        ),
        site(
            "sharedstatus",
            "tech",
            e_code=200,
            m_code=200,
            e_string='"user":',
            m_string='"error": "no_user"',
            known=["alice"],
            languages=["en"],
        ),
        site(
            "redirects",
            "music",
            e_string='<main class="artist">',
            m_string="Not here",
            known=["alice", "dave"],
            languages=["en"],
        ),
        site(
            "deforum",
            "hobby",
            e_string='<section class="mitglied">',
            known=["alice"],
            languages=["de"],
        ),
        site(
            "frjournal", "news", e_string='<div class="auteur">', known=["alice"], languages=["fr"]
        ),
        site("esred", "social", e_string='<div class="perfil">', known=["alice"], languages=["es"]),
        site(
            "nbprofil",
            "social",
            e_string='<div class="profil">',
            known=["alice"],
            languages=["nb", "en"],
        ),
        site(
            "ptperfil", "art", e_string='<div class="artista">', known=["alice"], languages=["pt"]
        ),
        site(
            "rusocial",
            "social",
            e_string='<div class="polzovatel">',
            known=["alice"],
            languages=["ru"],
        ),
        site(
            "configured",
            "images",
            e_string='<div class="photostream">',
            known=["alice"],
            languages=["en"],
            soft_404={
                "titles": ["That picture went missing"],
                "redirect_paths": ["/configured-explore"],
                "canonical_paths": ["/configured-notfound"],
            },
        ),
        site(
            "fpsite",
            "images",
            e_string='<div class="uploader">',
            known=["alice"],
            languages=["en"],
            soft_404={"fingerprints": [_fingerprint_of_generic_page()]},
        ),
        site(
            "catchall",
            "misc",
            e_string='<div id="profile-root">',
            known=["alice"],
            languages=["en"],
        ),
        site(
            "weaksite",
            "shopping",
            e_string='<div class="seller">',
            known=["alice"],
            languages=["en"],
        ),
        site(
            "privatesite",
            "dating",
            e_string='<div class="member">',
            m_string="No member here",
            known=["alice", "bob"],
            languages=["en"],
        ),
    ]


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
        id=fid,
        site_id=sid,
        username=user,
        truth=truth,
        expected=expected,
        scenario=scenario,
        responses=list(responses),
        **kw,
    )


def _localized(sid: str, lang: str, e_marker: str, missing_title: str) -> list[Fixture]:
    found = page(f"alice - {sid}", f"{e_marker}<p>alice</p>")
    return [
        _f(f"{sid}-found", sid, "alice", E, FOUND, "found", r(f"/{sid}/alice", 200, found, HTML)),
        _f(
            f"{sid}-missing-{lang}",
            sid,
            "bob",
            M,
            NOT_FOUND,
            f"soft_404_{lang}",
            r(f"/{sid}/bob", 200, page(f"{missing_title} - {sid}", "<p>:(</p>"), HTML),
            note=f"200 with a localized ({lang}) not-found title",
        ),
    ]


def _fixtures() -> list[Fixture]:
    deep = "[" * 50_000 + "]" * 50_000
    fx = [
        # --- JSON API ------------------------------------------------------------------------
        _f(
            "jsonapi-found",
            "jsonapi",
            "alice",
            E,
            FOUND,
            "found",
            r("/jsonapi/alice", 200, '{"login": "{account}", "id": 42}', JSON),
        ),
        _f(
            "jsonapi-found-dynamic",
            "jsonapi",
            "carol",
            E,
            FOUND,
            "dynamic_template",
            r(
                "/jsonapi/carol",
                200,
                '{"request_id": "9f86d081884c7d65", "generated_at": "2026-11-30T10:00:00Z",'
                ' "data": {"login": "{account}"}}',
                JSON,
            ),
        ),
        _f(
            "jsonapi-missing",
            "jsonapi",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/jsonapi/bob", 404, '{"message": "Not Found", "documentation_url": "x"}', JSON),
        ),
        _f(
            "jsonapi-gateway-404",
            "jsonapi",
            "dave",
            M,
            UNKNOWN,
            "unexpected_format",
            r("/jsonapi/dave", 404, page("404 Not Found", "nginx"), HTML),
            note="the 404 comes from a gateway, not the API: the not-found signature is absent",
        ),
        _f(
            "jsonapi-changed",
            "jsonapi",
            "erin",
            E,
            UNKNOWN,
            "changed_format",
            r("/jsonapi/erin", 200, '{"username": "{account}"}', JSON),
            note="the API changed shape: the existence signature is gone",
        ),
        _f(
            "jsonapi-rate-limited",
            "jsonapi",
            "frank",
            X,
            BLOCKED,
            "rate_limited",
            r("/jsonapi/frank", 429, '{"message": "slow down"}', JSON | {"Retry-After": "120"}),
        ),
        _f(
            "jsonapi-deep-json",
            "jsonapi",
            "gina",
            X,
            UNKNOWN,
            "pathological_json",
            r("/jsonapi/gina", 200, deep, JSON),
            note="50 000 levels of nesting: must not crash detection",
        ),
        _f(
            "jsonapi-timeout",
            "jsonapi",
            "hank",
            X,
            ERROR,
            "transport_error",
            transport_error=ErrorKind.TIMEOUT,
            replay_only=True,
        ),
        # --- HTML profile pages, access control ------------------------------------------------
        _f(
            "htmlprofile-found",
            "htmlprofile",
            "alice",
            E,
            FOUND,
            "found",
            r(
                "/htmlprofile/alice",
                200,
                page("alice", '<div class="profile-card large"><p>alice</p></div>'),
                HTML,
            ),
        ),
        _f(
            "htmlprofile-missing",
            "htmlprofile",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/htmlprofile/bob", 404, page("Profile", "<p>Sorry, nobody by that name</p>"), HTML),
        ),
        _f(
            "htmlprofile-login-wall",
            "htmlprofile",
            "carol",
            X,
            BLOCKED,
            "login_wall",
            r("/htmlprofile/carol", 302, "", {"Location": "/login?next=/htmlprofile/carol"}),
            r("/login", 200, page("Sign in", "<form>password</form>"), HTML),
        ),
        _f(
            "htmlprofile-challenge",
            "htmlprofile",
            "dave",
            X,
            BLOCKED,
            "challenge",
            r(
                "/htmlprofile/dave",
                403,
                page("Just a moment..."),
                HTML | {"cf-mitigated": "challenge"},
            ),
        ),
        _f(
            "htmlprofile-captcha",
            "htmlprofile",
            "erin",
            X,
            BLOCKED,
            "captcha",
            r(
                "/htmlprofile/erin",
                403,
                page("Verify", '<div class="g-recaptcha" data-sitekey="x"></div>'),
                HTML,
            ),
        ),
        _f(
            "htmlprofile-suggestive-captcha",
            "htmlprofile",
            "frank",
            E,
            FOUND,
            "suggestive_block",
            r(
                "/htmlprofile/frank",
                200,
                page(
                    "frank",
                    '<div class="profile-card"><p>frank</p></div>'
                    '<script src="https://www.google.com/recaptcha/api.js"></script>',
                ),
                HTML,
            ),
            note="a CAPTCHA script on a normal profile page only lowers confidence",
        ),
        _f(
            "htmlprofile-case-redirect",
            "htmlprofile",
            "Gina",
            E,
            FOUND,
            "canonical_redirect",
            r("/htmlprofile/Gina", 301, "", {"Location": "/htmlprofile/gina"}),
            r("/htmlprofile/gina", 200, page("gina", '<div class="profile-card">gina</div>'), HTML),
        ),
        # --- soft 404 (200 for everything), English ---------------------------------------------
        _f(
            "softpage-found",
            "softpage",
            "alice",
            E,
            FOUND,
            "found",
            r(
                "/softpage/alice",
                200,
                page("alice - Softpage", '<article class="user">alice</article>'),
                HTML,
            ),
        ),
        _f(
            "softpage-missing-title",
            "softpage",
            "bob",
            M,
            NOT_FOUND,
            "soft_404_en",
            r("/softpage/bob", 200, page("Page not found | Softpage", "<p>Oops</p>"), HTML),
        ),
        _f(
            "softpage-missing-error404",
            "softpage",
            "carol",
            M,
            NOT_FOUND,
            "soft_404_en",
            r("/softpage/carol", 200, page("Error 404 - Softpage", "<p>Oops</p>"), HTML),
        ),
        _f(
            "softpage-studio-4040",
            "softpage",
            "dave",
            E,
            UNKNOWN,
            "soft_404_false_trigger",
            r("/softpage/dave", 200, page("dave — Studio 4040", "<p>new layout</p>"), HTML),
            note="a profile (redesigned, no signature) whose title merely contains '404' digits",
        ),
        _f(
            "softpage-band-name",
            "softpage",
            "erin",
            E,
            UNKNOWN,
            "soft_404_conflict",
            r(
                "/softpage/erin",
                200,
                page("Not Found Records - erin", '<article class="user">erin</article>'),
                HTML,
            ),
            note="existence signature AND a not-found phrase: conflicting, so unknown",
        ),
        # --- shared status codes (200/200) ------------------------------------------------------
        _f(
            "sharedstatus-found",
            "sharedstatus",
            "alice",
            E,
            FOUND,
            "found",
            r("/sharedstatus/alice", 200, '{"user": {"name": "{account}"}}', JSON),
        ),
        _f(
            "sharedstatus-missing",
            "sharedstatus",
            "bob",
            M,
            NOT_FOUND,
            "missing",
            r("/sharedstatus/bob", 200, '{"error": "no_user"}', JSON),
        ),
        _f(
            "sharedstatus-neither",
            "sharedstatus",
            "carol",
            M,
            UNKNOWN,
            "no_signature",
            r("/sharedstatus/carol", 200, '{"status": "ok"}', JSON),
        ),
        _f(
            "sharedstatus-both",
            "sharedstatus",
            "dave",
            M,
            UNKNOWN,
            "conflicting_signatures",
            r("/sharedstatus/dave", 200, '{"user": null, "error": "no_user"}', JSON),
        ),
        # --- redirects ---------------------------------------------------------------------------
        _f(
            "redirects-found",
            "redirects",
            "alice",
            E,
            FOUND,
            "found",
            r("/redirects/alice", 200, page("alice", '<main class="artist">alice</main>'), HTML),
        ),
        _f(
            "redirects-to-root",
            "redirects",
            "bob",
            M,
            NOT_FOUND,
            "redirect_root",
            r("/redirects/bob", 302, "", {"Location": "/"}),
            r("/", 200, page("Welcome", "<p>Home</p>"), HTML),
        ),
        _f(
            "redirects-to-search",
            "redirects",
            "carol",
            M,
            UNKNOWN,
            "redirect_search",
            r("/redirects/carol", 302, "", {"Location": "/redirects-search?q=carol"}),
            r("/redirects-search?q=carol", 200, page("Search", "<p>results for carol</p>"), HTML),
        ),
        _f(
            "redirects-numeric-id",
            "redirects",
            "dave",
            E,
            FOUND,
            "redirect_canonical_id",
            r("/redirects/dave", 301, "", {"Location": "/redirects-artist/48213"}),
            r(
                "/redirects-artist/48213",
                200,
                page("Artist", '<main class="artist">Dave</main>'),
                HTML,
            ),
            note="the site redirects names to numeric profile IDs; the profile signature is there",
        ),
        _f(
            "redirects-numeric-id-redesign",
            "redirects",
            "erin",
            E,
            UNKNOWN,
            "redirect_elsewhere",
            r("/redirects/erin", 301, "", {"Location": "/redirects-artist/90311"}),
            r("/redirects-artist/90311", 200, page("Artist", "<p>new layout</p>"), HTML),
            note="numeric-ID profile without the signature: a redirect away is not proof"
            " of absence",
        ),
        _f(
            "redirects-to-listing",
            "redirects",
            "frank",
            M,
            UNKNOWN,
            "redirect_elsewhere",
            r("/redirects/frank", 302, "", {"Location": "/redirects-artists"}),
            r("/redirects-artists", 200, page("All artists", "<p>list</p>"), HTML),
            note="indistinguishable from the numeric-ID case above without site-specific config",
        ),
        _f(
            "redirects-offsite",
            "redirects",
            "gina",
            X,
            UNKNOWN,
            "redirect_rejected",
            r("/redirects/gina", 302, "", {"Location": "https://elsewhere.test/x"}),
            redirect_rejected="https://elsewhere.test/x: host 'elsewhere.test' is not allowlisted",
        ),
        # --- localized soft 404 -----------------------------------------------------------------
        *_localized("deforum", "de", '<section class="mitglied">', "Seite nicht gefunden"),
        _f(
            "deforum-missing-h1",
            "deforum",
            "carol",
            M,
            NOT_FOUND,
            "soft_404_de",
            r(
                "/deforum/carol",
                200,
                page("Forum", "<p>:(</p>", h1="Dieses Mitglied existiert nicht"),
                HTML,
            ),
        ),
        *_localized("frjournal", "fr", '<div class="auteur">', "Page introuvable"),
        *_localized("esred", "es", '<div class="perfil">', "Página no encontrada"),
        *_localized("nbprofil", "nb", '<div class="profil">', "Siden finnes ikke"),
        _f(
            "nbprofil-missing-en",
            "nbprofil",
            "carol",
            M,
            NOT_FOUND,
            "soft_404_en",
            r("/nbprofil/carol", 200, page("Page not found", "<p>:(</p>"), HTML),
            note="the site declares nb and en; English phrases apply too",
        ),
        *_localized("ptperfil", "pt", '<div class="artista">', "Página não encontrada"),
        *_localized("rusocial", "ru", '<div class="polzovatel">', "Страница не найдена"),
        _f(
            "deforum-english-phrase",
            "deforum",
            "dave",
            M,
            UNKNOWN,
            "language_scope",
            r("/deforum/dave", 200, page("Not found", "<p>?</p>"), HTML),
            note="English phrase on a site declared German-only: not trusted, so unknown",
        ),
        # --- site-specific soft-404 configuration ------------------------------------------------
        _f(
            "configured-found",
            "configured",
            "alice",
            E,
            FOUND,
            "found",
            r(
                "/configured/alice",
                200,
                page("alice", '<div class="photostream">alice</div>'),
                HTML,
            ),
        ),
        _f(
            "configured-title",
            "configured",
            "bob",
            M,
            NOT_FOUND,
            "soft_404_site_title",
            r("/configured/bob", 200, page("Oops! That picture went missing", "<p>.</p>"), HTML),
        ),
        _f(
            "configured-redirect",
            "configured",
            "carol",
            M,
            NOT_FOUND,
            "soft_404_site_redirect",
            r("/configured/carol", 302, "", {"Location": "/configured-explore"}),
            r("/configured-explore", 200, page("Explore", "<p>photos</p>"), HTML),
        ),
        _f(
            "configured-canonical",
            "configured",
            "dave",
            M,
            NOT_FOUND,
            "soft_404_site_canonical",
            r(
                "/configured/dave",
                200,
                page(
                    "Gallery",
                    "<p>.</p>",
                    head='<link rel="canonical" href="https://bench.test/configured-notfound">',
                ),
                HTML,
            ),
        ),
        _f(
            "fpsite-found",
            "fpsite",
            "alice",
            E,
            FOUND,
            "found",
            r("/fpsite/alice", 200, page("alice", '<div class="uploader">alice</div>'), HTML),
        ),
        _f(
            "fpsite-fingerprint",
            "fpsite",
            "bob",
            M,
            NOT_FOUND,
            "soft_404_site_fingerprint",
            r("/fpsite/bob", 200, _FP_PAGE.replace("{rid}", "9f8e7d6c5b4a"), HTML),
            note="no wording to match; the page's fingerprint is configured (request ID varies)",
        ),
        # --- catch-all sites: only a control request can tell -------------------------------------
        _f(
            "catchall-exists",
            "catchall",
            "alice",
            E,
            UNKNOWN,
            "generic_catch_all",
            r(
                "/catchall/alice",
                200,
                page("App", '<div id="profile-root"></div><!-- n=5c1d -->'),
                HTML,
            ),
            control=[
                r(
                    f"/catchall/{CONTROL_NAME}",
                    200,
                    page("App", '<div id="profile-root"></div><!-- n=77ab -->'),
                    HTML,
                )
            ],
            note="the same shell for every name: a profile can't be told from a missing one",
        ),
        _f(
            "catchall-missing",
            "catchall",
            "bob",
            M,
            UNKNOWN,
            "generic_catch_all",
            r(
                "/catchall/bob",
                200,
                page("App", '<div id="profile-root"></div><!-- n=0e2f -->'),
                HTML,
            ),
            control=[
                r(
                    f"/catchall/{CONTROL_NAME}",
                    200,
                    page("App", '<div id="profile-root"></div><!-- n=91c3 -->'),
                    HTML,
                )
            ],
        ),
        # --- known dataset weaknesses (recorded on purpose) -------------------------------
        _f(
            "weaksite-found",
            "weaksite",
            "alice",
            E,
            FOUND,
            "found",
            r("/weaksite/alice", 200, page("alice", '<div class="seller">alice</div>'), HTML),
        ),
        _f(
            "weaksite-false-positive",
            "weaksite",
            "bob",
            M,
            FOUND,
            "weak_signature_false_positive",
            r(
                "/weaksite/bob",
                200,
                page(
                    "Seller", '<p>No seller named bob. Try these:</p><div class="seller">zed</div>'
                ),
                HTML,
            ),
            note="dataset weakness: the existence signature also appears on the not-found page;"
            " any detector using this definition reports found (a false positive)",
        ),
        _f(
            "privatesite-found",
            "privatesite",
            "alice",
            E,
            FOUND,
            "found",
            r("/privatesite/alice", 200, page("alice", '<div class="member">alice</div>'), HTML),
        ),
        _f(
            "privatesite-private",
            "privatesite",
            "bob",
            E,
            NOT_FOUND,
            "private_profile_false_negative",
            r("/privatesite/bob", 404, page("Members", "<p>No member here</p>"), HTML),
            note="private profiles answer exactly like missing ones: a false negative no detector"
            " can avoid with this site definition",
        ),
        _f(
            "privatesite-missing",
            "privatesite",
            "carol",
            M,
            NOT_FOUND,
            "missing",
            r("/privatesite/carol", 404, page("Members", "<p>No member here</p>"), HTML),
        ),
    ]
    return fx


def build_corpus() -> Corpus:
    corpus = Corpus(version=CORPUS_VERSION, sites=_sites(), fixtures=_fixtures())
    ids = [f.id for f in corpus.fixtures]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate fixture IDs")
    known = {s.id for s in corpus.sites}
    if missing := {f.site_id for f in corpus.fixtures} - known:
        raise ValueError(f"fixtures for unknown sites: {sorted(missing)}")
    return corpus
