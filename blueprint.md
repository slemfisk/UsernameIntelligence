# Blueprint: bygg et WhatsMyName-lignende verktøy for brukernavn-oppslag

> Skrevet for Thomas, 28. november 2026. Basert på analysen av whatsmyname.app, WebBreacher/WhatsMyName (arkivert 9. november 2026) og de åpne verktøyene rundt (Sherlock, Maigret, SpiderFoot).
> Kodeskissene i seksjon 5 er testet mot en lokal mock-server (kjent konto → `found`, tilfeldig konto → `not_found`, selvtest → `ok`). De er **skisser**, ikke ferdig produkt.

---

## 0. Kjerneideen i én setning

**Skill data fra motor.** En JSON-fil beskriver *hvordan* hver side sjekkes (URL-mal + hva en eksisterende/ikke-eksisterende konto ser ut som). En liten motor leser filen, sender HTTP-forespørsler og avgjør utfallet. Da kan community vedlikeholde data, mens hvem som helst kan bygge motor/UI oppå (README i WhatsMyName: «Tools read this file and do the actual checking»).

## 1. Hva du kan lære av WhatsMyName (virkelige tall, snapshot 9. nov 2026)

| Fakta | Verdi |
|---|---|
| Antall sider i `wmn-data.json` (siste versjon) | 691 |
| Kategorier | 21 (inkl. `xx NSFW xx` med 39 sider) |
| Største kategorier | social 195, gaming 69, tech 53, hobby 48, coding 46 |
| Sider med `post_body` (POST) | 23 |
| Sider med egne `headers` | 37 |
| Sider med `protection`-tag | 65 (cloudflare 33, other 17, cloudfront 6, user-agent 4, ddos-guard 3, anubis 1, captcha 1) |
| Sider der `e_code == m_code` (status alene er ubrukelig) | 169 (ca. 24 %) |
| Sider med tom `m_string` | 31 |
| Sider med `known`-kontoer | alle; 649 har nøyaktig 2 |
| Sider med `valid: false` | 1 |

Lærdommer:
1. **Statuskode alene er ikke nok.** Én av fire sider svarer likt (typisk 200) uansett. Du trenger tekst-signaturer.
2. **Hver side trenger testbare fasit-kontoer** (`known`), ellers vet du aldri om deteksjonen er råtnet.
3. **Sider endrer seg hele tiden.** README for den arkiverte versjonen sier selv at dataene blir mindre nøyaktige uten vedlikehold. Vedlikehold er den dyre delen, ikke koden.
4. **Beskyttelse (Cloudflare, captcha) er hovedfienden** for ren HTTP-sjekk. Ha en eksplisitt «blokkert/ukjent»-tilstand i stedet for å gjette.
5. Nettsidens klient implementerer **bare en forenklet versjon** av reglene (kun GET, ingen `headers`, ingen `strip_bad_char`, ingen URL-encoding). Gjør motoren din strengere enn det.

## 2. Arkitektur

```mermaid
flowchart LR
  subgraph Data["Data (git-repo, CC BY-SA / egen lisens)"]
    J[sites.json] --> S[schema.json]
  end
  subgraph CI["CI (GitHub Actions)"]
    V1[Schema-validering] --> V2[Format/sorter]
    V2 --> V3[Selvtest: known=found, random=not_found]
    V3 --> R[Rapport + auto-issue ved brudd]
  end
  subgraph Core["Motor (bibliotek)"]
    L[Loader + Pydantic] --> B[Request-bygger]
    B --> RL[Rate limiter: global + per domene]
    RL --> H[httpx async: timeout/retry]
    H --> D[Decide: found/not_found/unknown/error]
  end
  subgraph Front["Grensesnitt"]
    CLI[CLI] 
    API[FastAPI / SSE]
    UI[Web-UI: filter, tabell, eksport]
  end
  Data --> CI
  Data --> L
  D --> CLI
  D --> API --> UI
```

Designvalg (med begrunnelse):

| Valg | Anbefaling | Hvorfor |
|---|---|---|
| Hvor kjører sjekkene? | **Server- eller lokal motor**, ikke ren nettleser | Nettlesere blokkerer cross-origin-lesing (CORS) av profilsider. WhatsMyName.app løser det med egen server-proxy (`/wmn.php?uri=`), se rapporten. |
| Proxy-strategi | Egen proxy med **allowlist fra data-filen**, ikke åpen proxy | En åpen «hent hvilken som helst URL»-proxy er et SSRF-hull og misbrukes. |
| Datamodell | JSON + JSON Schema + Pydantic | Samme modell som WMN; enkelt for bidragsytere. |
| Resultat | 4 tilstander, ikke 2 | `unknown`/`error` forhindrer falske positive. |
| Sanntid | SSE (Server-Sent Events) | Enklere enn WebSocket for enveis strøm av resultater. |

## 3. Dataskjema

Start med WMN-feltene (kompatibilitet = du kan bruke deres data direkte, **husk CC BY-SA 4.0: kreditér og del like**). Utvid med noen felt:

```json
{
  "name": "GitHub",
  "uri_check": "https://api.github.com/users/{account}",
  "uri_pretty": "https://github.com/{account}",
  "headers": {"Accept": "application/vnd.github+json"},
  "e_code": 200,
  "e_string": "\"login\":",
  "m_code": 404,
  "m_string": "Not Found",
  "known": ["torvalds", "octocat"],
  "cat": "coding",
  "protection": [],

  "min_len": 1,
  "max_len": 39,
  "charset": "^[A-Za-z0-9-]+$",
  "rate": {"per_host_concurrency": 1, "min_gap_ms": 1000},
  "last_verified": "2026-11-28",
  "verified_by": "ci"
}
```

Foreslåtte tillegg utover WMN (egne ideer, ikke del av WMN):
- `charset`/`min_len`/`max_len`: hopp over sider der brukernavnet ikke kan være gyldig (færre unødige forespørsler og færre falske treff).
- `rate`: side-spesifikk høflighet.
- `last_verified`: lar UI vise «sist bekreftet» og skjule råtne oppføringer automatisk.
- `status` satt av CI: `ok | degraded | broken | blocked`.

Regler å kopiere fra WMN CONTRIBUTING (de har fungert i 11 år):
1. ≥ 2 `known`-kontoer, helst gamle og populære.
2. Foretrekk GET fremfor POST.
3. `e_string`/`m_string` må være strukturelle (JSON-nøkkel, id, class), ikke vanlige ord.
4. Faste kategorier (enum i schema), ikke fritekst.
5. Små PR-er (< 10 sider).
6. Fjern sider som er permanent døde.
7. Placeholder-erstatning med ren string-replace (ikke `.format()`), fordi `post_body` ofte er JSON med `{}`.

## 4. Deteksjonslogikk (anbefalt, strengere enn WMN)

```
bygg URL (strip_bad_char → URL-encode → replace {account})
send forespørsel (ingen automatisk redirect; timeout; retry på 429/5xx/timeout)
if nettverksfeil          → ERROR
if status == e_code AND e_string i body
       (og ikke også m_string når e_code == m_code)  → FOUND
if status == m_code AND (m_string tom ELLER i body)  → NOT_FOUND
ellers                    → UNKNOWN  (blokkert, endret side, uventet kode)
```

Forskjell fra whatsmyname.app-klienten (verifisert i deres `main.js`): der blir «riktig statuskode, men feil tekst» **stille droppet** (verken funnet, ikke funnet eller falsk positiv), og for sider med `e_code == m_code` kan «ikke funnet»-bøtta aldri fylles. Din motor skal alltid gi et eksplisitt utfall.

Ekstra signaler som lønner seg:
- **Blokkeringsdeteksjon** (som i WMN sin egen `checker.py`): header `cf-mitigated: challenge`, `<title>` som «Just a moment…», body-markører for Turnstile/DDoS-Guard → `UNKNOWN(blocked)`.
- **Selvtest med tilfeldig brukernavn**: hvis en tilfeldig 10–14 tegns streng gir `FOUND`, er `e_string` for generisk (falsk positiv).
- **Entropi/lengde-heuristikk** (idé fra SpiderFoot `sfp_accounts`): ignorer svært korte eller vanlige-ord-brukernavn, og kjør evt. «brukernavnet må nevnes på siden».

## 5. Kodeskisser (Python, async httpx)

### 5.1 Motor (`engine.py`)

```python
"""Minimal WMN-style check engine (skisse). Python 3.11+, pip install httpx"""

from __future__ import annotations
import asyncio, random, string, time
from dataclasses import dataclass
from enum import Enum
from urllib.parse import quote, urlparse
import httpx


class Verdict(str, Enum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"  # blokkert, endret side, uventet kode
    ERROR = "error"  # nettverk/timeout/DNS


@dataclass
class Site:
    name: str
    uri_check: str
    e_code: int
    e_string: str
    m_code: int
    m_string: str
    known: list[str]
    cat: str
    uri_pretty: str | None = None
    post_body: str | None = None
    headers: dict[str, str] | None = None
    strip_bad_char: str = ""
    valid: bool = True


def build_request(site: Site, username: str):
    for ch in site.strip_bad_char:
        username = username.replace(ch, "")
    u = quote(username, safe="")  # URL-encode (WMN-klienten gjør det ikke)
    url = site.uri_check.replace("{account}", u)  # ren string-replace, IKKE str.format
    body = site.post_body.replace("{account}", username) if site.post_body else None
    return url, body


def decide(site: Site, status: int, text: str) -> Verdict:
    """Strengere enn nettsidens: begge betingelser må stemme, ellers UNKNOWN."""
    if status == site.e_code and site.e_string in text:
        # Hvis e_code == m_code og m_string finnes også -> tvetydig
        if site.m_string and site.m_string in text and site.e_code == site.m_code:
            return Verdict.UNKNOWN
        return Verdict.FOUND
    if status == site.m_code and (site.m_string == "" or site.m_string in text):
        return Verdict.NOT_FOUND
    return Verdict.UNKNOWN


class Limiter:
    """Global + per-domene samtidighet og minimumsavstand mellom kall."""

    def __init__(self, global_limit=20, per_host=2, min_gap=0.5):
        self.g = asyncio.Semaphore(global_limit)
        self.per_host, self.min_gap = per_host, min_gap
        self.hosts: dict[str, asyncio.Semaphore] = {}
        self.last: dict[str, float] = {}

    def slot(self, url: str):
        host = urlparse(url).hostname or ""
        sem = self.hosts.setdefault(host, asyncio.Semaphore(self.per_host))
        return self._ctx(host, sem)

    def _ctx(self, host, sem):
        limiter = self

        class C:
            async def __aenter__(s):
                await limiter.g.acquire()
                await sem.acquire()
                wait = limiter.last.get(host, 0) + limiter.min_gap - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)

            async def __aexit__(s, *a):
                limiter.last[host] = time.monotonic()
                sem.release()
                limiter.g.release()

        return C()


async def check(
    client: httpx.AsyncClient, lim: Limiter, site: Site, username: str, retries=2, timeout=10.0
) -> tuple[Verdict, int | None]:
    url, body = build_request(site, username)
    for attempt in range(retries + 1):
        try:
            async with lim.slot(url):
                r = await client.request(
                    "POST" if body else "GET",
                    url,
                    content=body,
                    headers=site.headers,
                    timeout=timeout,
                    follow_redirects=False,
                )
            if r.status_code in (429, 503):  # respekter rate limit
                ra = r.headers.get("retry-after", "")
                await asyncio.sleep(min(float(ra) if ra.isdigit() else 2**attempt * 2, 30))
                continue
            return decide(site, r.status_code, r.text), r.status_code
        except (httpx.TimeoutException, httpx.TransportError):
            await asyncio.sleep(2**attempt)
    return Verdict.ERROR, None


def random_username() -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=random.randint(10, 14)))


async def self_test(client, lim, site: Site) -> str:
    """Validering: kjent konto => FOUND, tilfeldig konto => NOT_FOUND."""
    hits = [await check(client, lim, site, u) for u in site.known]
    ok_known = any(v is Verdict.FOUND for v, _ in hits)
    v_rand, _ = await check(client, lim, site, random_username())
    if ok_known and v_rand is Verdict.NOT_FOUND:
        return "ok"
    if v_rand is Verdict.FOUND:
        return "false_positive"  # e_string for generisk
    if not ok_known:
        return "broken_or_blocked"
    return "bad_m_detection"
```

### 5.2 Runner med innebygde vern (`runner.py`)

```python
import asyncio, json, httpx
from engine import Site, Limiter, check, Verdict

MAX_USERNAMES = 10  # samme tak som whatsmyname.app
UA = "UsernameCheck/0.1 (+kontakt: din@epost.no; formål: eget brukernavn/autorisert OSINT)"


def load_sites(path, categories=None, include_nsfw=False):
    data = json.load(open(path, encoding="utf-8"))
    for s in data["sites"]:
        if s.get("valid") is False:
            continue
        if s["cat"] == "xx NSFW xx" and not include_nsfw:
            continue  # NSFW av som standard
        if categories and s["cat"] not in categories:
            continue
        yield Site(**{k: v for k, v in s.items() if k in Site.__dataclass_fields__})


async def run(usernames, sites, purpose_confirmed: bool):
    if not purpose_confirmed:
        raise SystemExit(
            "Bekreft at du søker på eget brukernavn eller har lovlig grunnlag (--i-have-a-lawful-basis)."
        )
    usernames = usernames[:MAX_USERNAMES]
    lim = Limiter(global_limit=20, per_host=2, min_gap=0.5)
    async with httpx.AsyncClient(headers={"User-Agent": UA}, http2=False) as c:
        tasks = [(u, s, asyncio.create_task(check(c, lim, s, u))) for u in usernames for s in sites]
        for u, s, t in tasks:
            verdict, code = await t
            yield {
                "username": u,
                "site": s.name,
                "cat": s.cat,
                "verdict": verdict.value,
                "http": code,
                "url": (s.uri_pretty or s.uri_check).replace("{account}", u),
            }
```

Merk: `check()` bruker allerede per-domene-begrensning og `Retry-After`. En **ærlig User-Agent** med kontaktinfo er et bevisst valg (WMN-sin sjekker roterer derimot nettleser-UA-er for å komme forbi enkel blokkering; det er en etisk avveining du må ta selv, og for sider med `protection: user-agent` kan det være nødvendig).

### 5.3 API med strøm av resultater (FastAPI + SSE) – ikke kjørt, kun skisse

```python
from fastapi import FastAPI, Query
from fastapi.responses import StreamingResponse
from runner import load_sites, run
import json

app = FastAPI()
SITES = list(load_sites("data/sites.json"))  # allowlist: kun URL-er fra filen


@app.get("/api/search")
async def search(
    u: list[str] = Query(..., max_length=10),
    cat: list[str] | None = None,
    nsfw: bool = False,
    confirm: bool = False,
):
    sites = [s for s in SITES if (not cat or s.cat in cat)]

    async def gen():
        async for r in run(u, sites, purpose_confirmed=confirm):
            yield f"data: {json.dumps(r)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
```

Legg i tillegg til: IP-basert rate limit (f.eks. `slowapi`), captcha/Turnstile foran søk (whatsmyname.app bruker AWS WAF CAPTCHA), og ingen logging av søkte brukernavn.

### 5.4 Selvtest av hele datasettet (`selftest.py`)

```python
import asyncio, json, httpx
from engine import Site, Limiter, self_test


async def main():
    sites = [
        Site(**{k: v for k, v in s.items() if k in Site.__dataclass_fields__})
        for s in json.load(open("data/sites.json"))["sites"]
        if s.get("valid") is not False
    ]
    lim = Limiter(global_limit=10, per_host=1, min_gap=1.0)
    async with httpx.AsyncClient(headers={"User-Agent": "UsernameCheck-CI/0.1"}) as c:
        results = await asyncio.gather(*(self_test(c, lim, s) for s in sites))
    bad = [(s.name, r) for s, r in zip(sites, results) if r != "ok"]
    json.dump(bad, open("selftest-report.json", "w"), indent=2)
    print(f"{len(sites) - len(bad)}/{len(sites)} ok")
    raise SystemExit(
        1 if len(bad) > len(sites) * 0.2 else 0
    )  # terskel: ikke feil CI for hver blokkering


asyncio.run(main())
```

Resultatkoder: `ok`, `false_positive` (tilfeldig konto ble «funnet»), `broken_or_blocked` (kjent konto ikke funnet), `bad_m_detection`. Dette speiler kategoriene i WMN-sin `scripts/checker` (known + random-sjekk, `blocked`, `false_positive`, `site_down` osv.).

### 5.5 CI (GitHub Actions)

```yaml
name: validate-and-selftest
on:
  pull_request:
    paths: ['data/sites.json', 'data/schema.json']
  schedule:
    - cron: '0 4 * * 1'          # ukentlig selvtest av hele settet
jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }
      - run: pip install jsonschema httpx
      - run: python scripts/validate.py          # schema + unike navn + kategorier = enum
  selftest:
    if: github.event_name == 'schedule'
    needs: validate
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }
      - run: pip install httpx && python scripts/selftest.py
      - uses: actions/upload-artifact@v4
        with: { name: selftest-report, path: selftest-report.json }
```

`validate.py` bør (som WMN sin `scripts/validate_json.py`): validere mot schema, feile på duplikate `name`, og sjekke at kategori-listen matcher schema-enum. WMN kjørte også en bot som sorterer sider alfabetisk og tvinger felt-rekkefølge etter at en endring er pushet.

Advarsel: GitHub-runnere har datasenter-IP-er som mange sider blokkerer. Forvent at en andel «broken_or_blocked» er blokkering og ikke ekte brudd; derfor terskelen og `status: blocked` heller enn å slette oppføringer automatisk.

## 6. Frontend (UI)

Funksjoner å kopiere fra whatsmyname.app, med forbedringer:

| Funksjon | whatsmyname.app | Din versjon |
|---|---|---|
| Inndata | textarea, maks 10 brukernavn, én per linje | samme, men valider tegn og lengde |
| Kategorifilter | dropdown, standard «All (exclude NSFW)» | multivalg, NSFW av som standard |
| Resultat | kort (grønn/rød/gul) + DataTables-tabell | tabell med badge per utfall + «sist verifisert» |
| Utfall | funnet / ikke funnet / «potential false positive» | `found / not_found / unknown(blocked) / error` |
| Eksport | DataTables: Copy, CSV, PDF + utskrift | CSV, JSON, evt. PDF; inkluder tidsstempel, versjon av datasett og søkeparametre (nyttig som dokumentasjon) |
| Åpne alle lenker | modal med advarsel om attribusjon | behold advarselen (du avslører IP-en din til hver side) |
| Avbryt | AbortController | AbortController + serverside-avbrudd |
| Ekstra | Google CSE-iframes for dokument- og Google-søk | valgfritt, bak egen knapp |

Stack-forslag:
- **Enklest:** Python 3.12 + httpx + Typer (CLI) + FastAPI + vanilla JS/HTMX for UI.
- **Alternativ A (TypeScript):** Node 22 + `undici`/`fetch` + `p-limit` + Hono/Fastify + SvelteKit/React.
- **Alternativ B (desktop, ingen server):** Tauri (som NameSeeker), da slipper du CORS siden Rust-siden gjør forespørslene.
- Vanskelige sider: Playwright som *valgfri* reserve (som i WMN-sin checker), kjørt serialisert.

Node-skisse for kjernen (ikke kjørt):

```ts
import pLimit from "p-limit";
const limit = pLimit(20);
async function check(site: Site, user: string): Promise<Verdict> {
  const url = site.uri_check.replace("{account}", encodeURIComponent(user));
  const r = await fetch(url, { method: site.post_body ? "POST" : "GET",
    body: site.post_body?.replace("{account}", user), headers: site.headers,
    redirect: "manual", signal: AbortSignal.timeout(10_000) });
  const text = await r.text();
  if (r.status === site.e_code && text.includes(site.e_string)) return "found";
  if (r.status === site.m_code && (site.m_string === "" || text.includes(site.m_string))) return "not_found";
  return "unknown";
}
```

Merk `redirect: "manual"`: mange sider svarer 301/302 for «ikke funnet» (i WMN-data er `m_code` 302 for 43 sider og 301 for 20), så du må *se* redirecten i stedet for å følge den.

## 7. Mappestruktur

```
usernamecheck/
├─ README.md
├─ LICENSE                      # kode: MIT/Apache; data: CC BY-SA 4.0 hvis du bygger på WMN
├─ NOTICE.md                    # kreditering: WebBreacher/WhatsMyName m.fl.
├─ data/
│  ├─ sites.json
│  └─ schema.json
├─ src/usernamecheck/
│  ├─ models.py                 # Pydantic: Site, Result
│  ├─ engine.py                 # build_request, decide, check, Limiter
│  ├─ blocking.py               # blokkeringsdeteksjon
│  ├─ runner.py
│  ├─ cli.py                    # Typer
│  └─ api.py                    # FastAPI + SSE
├─ web/                         # statiske filer: index.html, app.js
├─ scripts/
│  ├─ validate.py
│  ├─ format.py                 # sorter sider + felt-rekkefølge
│  └─ selftest.py
├─ tests/
│  ├─ test_decide.py            # tabelltester av e_code/m_code-kombinasjoner
│  └─ test_engine_mock.py       # lokal mock-server
└─ .github/workflows/
   ├─ validate-and-selftest.yml
   └─ pr-template.md
```

## 8. Ansvarlig bruk: innebygde sikkerhetsmekanismer

Tekniske vern (bygg inn fra dag 1):
1. **Formålsbekreftelse** før søk (eget brukernavn / autorisert undersøkelse / lovlig grunnlag), og vis kort tekst om personvern.
2. **Rate limiting:** global + per domene + minimumsavstand; respekter `429`/`Retry-After`; maks 10 brukernavn per søk (som whatsmyname.app).
3. **Ingen åpen proxy:** kun URL-er konstruert fra datafilen; blokker private IP-er (SSRF); ikke følg redirects til interne adresser.
4. **NSFW av som standard**; kategorier eksplisitt valgt.
5. **Ingen lagring av søk** som standard; ingen logging av brukernavn; hvis eksport: lokal fil hos brukeren.
6. **Ærlig User-Agent** og kontaktadresse; ikke omgå captcha/innlogging/DRM (egen regel: sider med `protection: captcha|user-auth` hoppes over eller markeres «ikke sjekket», ikke omgås).
7. **Tydelig usikkerhet:** vis «funnet» som *lead som må verifiseres*, aldri som fakta. Samme kommentar står i WMN-README.
8. **Misbruksvern:** CAPTCHA/Turnstile foran offentlig instans, IP-rate limit, og vilkår om forbud mot trakassering/stalking.
9. **Respekter robots.txt/ToS** der det er relevant; sjekkene bør kun gå mot offentlige profil-URL-er eller offentlige API-endepunkt, aldri bak innlogging.

Juridisk/etisk (Norge/EØS) – ikke juridisk rådgivning:
- Å samle og sammenstille opplysninger om en identifiserbar person er **behandling av personopplysninger** etter GDPR/personopplysningsloven, også når kilden er offentlig. At noe er offentlig gir ikke automatisk behandlingsgrunnlag. Du trenger et grunnlag etter art. 6 (f.eks. berettiget interesse med dokumentert interesseavveining), formålsbegrensning og dataminimering. Kilder: [Datatilsynet – behandlingsgrunnlag](https://www.datatilsynet.no/rettigheter-og-plikter/virksomhetenes-plikter/om-behandlingsgrunnlag/), [Datatilsynet – informasjon og åpenhet](https://www.datatilsynet.no/rettigheter-og-plikter/virksomhetenes-plikter/informasjon-og-apenhet/hva-skal-virksomheten-gi-informasjon-om/).
- Rent privat/personlig bruk (sjekke egne brukernavn) er det tryggeste bruksområdet.
- Hvis du lagrer resultater om andre: informer, begrens lagringstid, tillat sletting.
- Sjekk nettstedenes vilkår; automatiserte forespørsler kan bryte ToS.

## 9. Veikart

| Fase | Innhold | Resultat |
|---|---|---|
| 0 (1 dag) | Last ned `wmn-data.json`, valider mot schema, tell sider/kategorier | Datagrunnlag + kreditering på plass |
| 1 (2–3 dager) | `engine.py` + CLI + tabelltester + mock-server | Kan sjekke 1 brukernavn mot alle sider |
| 2 (2 dager) | Selvtest (`known` + random), blokkeringsdeteksjon, rapport | Vet hvilke sider som er råtne |
| 3 (3 dager) | FastAPI + SSE + enkel web-UI med filter og eksport | Brukbart verktøy lokalt |
| 4 (2 dager) | CI: PR-validering + ukentlig selvtest + auto-issue | Datasettet vedlikeholdes halvautomatisk |
| 5 (valgfritt) | Playwright-reserve, side-spesifikk rate, `last_verified` i UI, Docker | Høyere treffsikkerhet |
| 6 (valgfritt) | Egne sider/lokale norske tjenester som bidrag til datasettet | Differensiering |

## 10. Risiko og begrensninger å planlegge for

- **Vedlikehold** dominerer: WMN-prosjektet ble lagt ned av nettopp den grunnen (README, 9. nov 2026). Planlegg for automatisk degradering, ikke manuell oppfølging av 700 sider.
- **Anti-bot:** Cloudflare m.fl. gir falske «ukjent»; ikke prøv å omgå, merk som blokkert.
- **Falske positive** på sider som svarer 200 for alt; selvtest med tilfeldig konto fanger de fleste.
- **Brukernavn ≠ person:** samme navn på ulike sider kan være ulike mennesker.
- **Juridisk ansvar** ligger hos den som kjører søket.

## 11. Kilder

- WebBreacher/WhatsMyName: https://github.com/WebBreacher/WhatsMyName (data, schema, README; scripts/CI i historikken før commit `abcb19d`)
- whatsmyname.app (klientkode `main.js`, analysert lokalt): https://whatsmyname.app/
- Sherlock `sherlock.py`: https://github.com/sherlock-project/sherlock/blob/master/sherlock_project/sherlock.py
- Maigret docs: https://maigret.readthedocs.io/en/latest/development.html
- SpiderFoot `sfp_accounts`: https://github.com/smicallef/spiderfoot/blob/master/modules/sfp_accounts.py
- Naminter (async CLI for WMN-data): https://github.com/3xp0rt/Naminter
- CC BY-SA 4.0: http://creativecommons.org/licenses/by-sa/4.0/
