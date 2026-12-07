# IndiaLens: build log and interview notes

This is what was built, in the order it was built, with the reason behind each decision.
Read it before an interview: most questions about the project are answered here.

---

## 1. The one-minute pitch

> IndiaLens is an MCP server that lets AI assistants like Claude answer everyday questions
> about India (mandi prices, weather, air quality, gold rates, pincodes) from free government
> and open data. The interesting part is the mandi data: the government API only gives
> today's prices, typed in by hand at thousands of markets, so I built a daily ingestion
> pipeline that stores history, cleans the data, catches typos statistically, maps
> local-language names like "thakkali" to official names, and geocodes markets for
> "near me" search.

Numbers you can quote (all true for v0.1):
- **19 MCP tools** across **5 modules**, built on **6 free data sources**
- **45 commodities** with **344 names** in English, Hindi, Malayalam and Tamil
- **47 automated tests**, all offline (network mocked), including end-to-end MCP protocol tests
- First real run: **610 Kerala price rows** from **61 mandis**, **72 commodities**, **14 districts**, 0 rejected
- ~2,000 lines of Python (source) + ~450 lines of tests
- Two transports: stdio (Claude Desktop/Code) and Streamable HTTP (remote clients)

---

## 2. Research: which free sources actually work

Every source was tested from a real machine before any code was written.

| Source | Result | Decision |
|---|---|---|
| data.gov.in mandi API (Agmarknet) | Works. Free key. **Only the latest day**, no history. Shared sample key is rate-limited. | Primary source. Store each day ourselves to build history. |
| data.gov.in CPCB air-quality API | Same key, hourly, no history | Add as "measured" station readings |
| Open-Meteo forecast, air quality, geocoding | Works, no key | Weather, modelled AQI, place → coordinates |
| gold-api.com | Works, no key, live XAU/XAG spot in USD | Gold/silver |
| Frankfurter (ECB rates) | Works, no key (redirects to frankfurter.dev) | USD→INR; open.er-api.com as fallback |
| api.postalpincode.in | Works, no key | Pincodes |
| Consumer Affairs retail prices (fcainfoweb.nic.in) | Reports are behind a **CAPTCHA** | **Not used.** A CAPTCHA is an access control; bypassing it is wrong. |
| NFDB fish price reports | Domain does not resolve (site down/moved) | Not used |
| CEDA Ashoka history API | Key by email OTP, endpoints not published | Not used; we build history ourselves |
| Fuel / trains / medicine / govt schemes | No free official API (only paid scrapers, PDFs, or nothing) | Out of scope, documented in README |

**Interview point:** "I evaluated sources before writing code and rejected some for legal
and ethical reasons, not just technical ones."

---

## 3. Architecture decisions

```
src/indialens/
  config.py       settings from env / .env (no dotenv dependency)
  http.py         shared get_json(): retries + backoff; TTLCache
  datagov.py      data.gov.in client: pagination, filters, missing-key message
  store.py        SQLite schema + upsert + run log
  geo.py          Open-Meteo geocoding (cached in SQLite) + haversine distance
  mandi/
    normalize.py  raw row -> clean record; commodity name resolution
    quality.py    outlier / consistency checks
    service.py    ingestion, queries, alerts (no MCP code)
    data/aliases.json
  weather.py  air.py  metals.py  pincode.py  notify.py
  server.py       MCP tool wrappers only
  cli.py          serve / ingest-mandi / locate-markets / snapshot-metals / seed-demo / status
```

| Decision | Why |
|---|---|
| **Python + official MCP SDK (v2.3, `MCPServer`)** | Python suits data cleaning. SDK v2 renamed `FastMCP` to `MCPServer`; I read the installed SDK source to confirm the API instead of guessing. |
| **Service layer separate from MCP layer** | Business logic is plain Python, so it is unit-tested without MCP; `server.py` is a thin wrapper. |
| **SQLite (WAL mode), not Postgres** | Zero setup for users installing a tool. WAL lets the ingestion job write while the server reads. Schema is plain SQL, so moving to Postgres is easy. |
| **Store history ourselves** | data.gov.in only returns today's data. The trend tool exists only because we save every day. |
| **Cache-aside for mandi queries** | If nothing recent is stored for a query, fetch it live once, store it, then answer. Fresh installs work immediately. |
| **In-memory TTL cache for live APIs** | Weather 10 min, AQI 15 min, gold 5 min, FX 6 h, pincodes 24 h. Respects free tiers; an LLM often calls the same tool repeatedly. |
| **Sync tools** | SDK v2 runs sync tools in a worker thread (`anyio.to_thread`), so blocking HTTP does not freeze the event loop. Verified in the SDK source. |
| **Two transports** | stdio for local clients; Streamable HTTP for remote ones. Same code, a CLI flag. |
| **Dependency injection** | `build_app(settings, transport)` takes an httpx transport, so tests inject `httpx.MockTransport` and never touch the network. |

---

## 4. What I built, step by step

1. **Verified data sources** (table above): curl'd each API and checked status codes, payloads and DNS.
2. **Checked the installed MCP SDK** (v2.3): found `FastMCP` was renamed `MCPServer`; read the
   `tool()` decorator, `run()` transports, the in-process `Client`, and how sync tools are run.
3. **Project skeleton:** `pyproject.toml` with a `indialens` console script, `src/` layout, venv.
4. **Shared HTTP layer (`http.py`):** one `get_json()` used by every module:
   - retries 429/5xx/network errors with exponential backoff (1.5 s, 3 s, 6 s)
   - handles data.gov.in returning **HTTP 200 with `{"error": "Rate limit exceeded"}`** in the body
   - does not retry other 4xx (retrying a bad request cannot help)
5. **SQLite store:** tables `prices` (unique on date+state+district+market+commodity+variety+grade),
   `market_locations`, `places` (geocode cache, misses cached too), `ingestion_runs`, `alerts`,
   `metal_snapshots`. Upsert with `ON CONFLICT DO UPDATE` makes ingestion **idempotent**.
6. **Normalization:** the two data.gov.in mandi resources name fields differently (`modal_price`
   vs `Modal_x0020_Price`): keys are lower-cased and `_x0020_` (an XML-escaped space) is undone.
   Rows with missing/zero/non-numeric prices or future dates are rejected and counted.
7. **Commodity names:** curated alias table, 45 commodities × 344 names in 4 languages/scripts.
   Resolution order: alias → exact → prefix → substring → fuzzy (`difflib`, cutoff 0.75).
8. **Data-quality checks** (section 6).
9. **Mandi service:** ingestion, `get_prices`, `find_cheapest_markets` (SQL window function picks
   each market's latest report), `compare_markets`, `price_trend` (daily median), `list_markets`,
   alerts, `status`.
10. **Geocoding:** Open-Meteo geocoder, results cached in SQLite forever (places do not move),
    misses cached so we never re-ask. Market names are cleaned ("Kollam(Uzhavar Sandhai)" → "Kollam").
11. **Weather, air quality, gold, pincode modules** (sections 7–8).
12. **MCP server:** 19 tools with descriptions written for the model, plus read-only/destructive
    annotations and server-level instructions.
13. **CLI:** `serve [--http]`, `ingest-mandi`, `locate-markets`, `snapshot-metals`, `seed-demo`, `status`.
14. **Demo data:** synthetic prices for 13 markets × 6 commodities × 46 days with one planted typo,
    stored as `source='demo-synthetic'`; every response containing it carries a DEMO DATA warning,
    and `seed-demo` refuses to mix with real data.
15. **Tests** (section 9) and **end-to-end runs** over real stdio and HTTP.
16. **Docs:** README, this log, eval questions, `.env.example`.

---

## 5. Bugs found during testing, and fixes

These make good interview stories: "how did you debug it?"

| Bug | How it showed up | Fix |
|---|---|---|
| `ambiguous column name: state` | Smoke test of "cheapest near Kochi": joining `prices` with `market_locations` made `state` ambiguous | Filter helper got a table-prefix parameter |
| "pyaz" found Onion but not "Onion Green" | Unit test | Prefix/substring matching now also uses the resolved canonical name |
| **Model could not see error messages** | MCP protocol test: the model got "Error executing tool" instead of "call search_commodity" | SDK v2 hides messages of unexpected exceptions (good security default). Added an `@anticipated` decorator that converts expected errors (`ValueError`, `ApiError`) into the SDK's `ToolError`, whose message the model sees. Real crashes stay hidden. |
| **Pincode 673001 placed ~20 km off** | Live test: "Calicut" geocoded to Calicut University (in Malappuram district); distance 137 km instead of ~155 km | Geocoder now takes a district hint and only accepts results in that district, falling back to the district centre |
| **API key leaking into logs** | stdio run: httpx logs every request URL at INFO, and data.gov.in puts `api-key` in the URL | Set the `httpx` logger to WARNING; regression test added; verified 0 occurrences in server logs |
| Currency API redirect on every call | Logs showed 301 then 200 | Point at the final URL |
| SDK v2 uses snake_case (`is_error`) | Test failures | Updated tests |
| **`--state Kerala` returned 0 rows** | First real-data run: the feed now spells the state **"Keralam"** (official rename) | State aliases (Kerala↔Keralam, Orissa↔Odisha, …); ingestion retries with the alias; queries match typed names to the spellings in the data |
| Real names messier than expected | Data had "Kozhikode(Calicut)", "Palakad" (sic), "Perambra Market", "Elephant Yam(Suran)/Amorphophallus" | `resolve_place()`: exact → without brackets/"Market" → alias → prefix → fuzzy; commodity aliases now prefer the spelling actually stored |
| Kerala markets could never be geocoded | Geocoder filtered by state: "Keralam" never matched "Kerala" | State and district matching normalised (brackets, aliases, fuzzy) |
| API key log leak could return | httpx logs reappeared when the server was built outside the CLI: the SDK sets up its own logging | Log silencing moved into the app factory; test now proves the key is absent from captured logs, and fails if the fix is removed |
| data.gov.in down (HTTP 502 after 60 s) | Release day | 120 s timeout for data.gov.in; ingestion warns on 0 rows instead of looking successful |
| **Remote clients refused behind a tunnel** | Preparing for ChatGPT/claude.ai: a request with a public Host header got `421 Invalid Host header` | The SDK's DNS-rebinding protection only trusts localhost. Added `--allowed-host` (and `INDIALENS_ALLOWED_HOSTS`) that adds just the named host and keeps the protection on, rather than switching it off. Tested: localhost 200, named host 200, any other host 421 |

---

## 6. Data-quality algorithm (explain it simply)

Agmarknet is typed in by hand. A common error is a missing zero: Rs 260/quintal instead of
2,600. Left in, that row would "win" every *cheapest market* question.

For each commodity on each day, across all markets:
1. **Consistency:** min ≤ modal ≤ max (1% tolerance), else suspect.
2. **Outlier:** compute the **median** and **MAD** (median absolute deviation) of modal prices.
   Modified z-score = 0.6745 × (price − median) / MAD. Flag if |z| > 3.5 **and** the price is
   more than 3× above or below the median. Needs at least 5 markets.

Why median/MAD and not mean/std-dev? A single huge typo drags the mean and inflates the std-dev,
which hides the very outlier you are looking for. Median and MAD barely move.
(3.5 is the cut-off recommended by Iglewicz & Hoaglin.)

Example from the demo: Palakkad tomato at Rs 236/quintal when other markets were ~2,600 →
"0.1x the median price of other markets on this day (modified z=-8.3)". It is **flagged, not
deleted** (auditable), and excluded from cheapest/trend results unless `include_suspect=true`.

---

## 7. Gold maths

```
spot INR/gram (24K) = USD per troy ounce × USD→INR ÷ 31.1034768
India estimate      = spot × (1 + import duty%)          # duty default 6%, configurable
22K rate            = 24K × 0.916 / 0.999   (18K: 0.750, 14K: 0.585)
Jewellery bill      = weight × rate + making charges, then + 3% GST on the total
1 pavan / sovereign = 8 g   (how Kerala and Tamil Nadu buy gold)
```

Honest caveat built into the response: jewellers use a local board rate (IBJA / state
association) that can differ by 1–3%; the user can pass `board_rate_per_gram` for an exact bill.
Each fetch stores a snapshot, so `get_metal_price_history` builds up over time.

---

## 8. Air-quality maths

India's National AQI (CPCB) uses **24-hour averages**. IndiaLens requests 48 h of hourly
PM2.5/PM10 from Open-Meteo, averages the last 24 h, then maps them through CPCB's breakpoints
(e.g. PM2.5 30 → 50, 60 → 100, 90 → 200, 120 → 300, 250 → 400) by linear interpolation.
AQI = the worst sub-index. It is labelled **modelled/indicative**; CPCB station data (measured,
published unvalidated) is shown separately when a station is within 25 km.

---

## 9. Testing strategy

- **40 tests, ~0.5 s, no network.** Every API is faked with `httpx.MockTransport`, so tests are
  deterministic and do not burn free-tier quotas.
- Unit: normalization (both field styles, junk rows), name resolution (4 scripts, typos),
  pagination, retry/backoff timings, TTL expiry, CPCB breakpoints, gold maths, pincode validation.
- Behaviour: ingestion is idempotent; the typo is flagged and excluded from "cheapest";
  cache-aside fetches live when the store is empty; distance filtering; alert fires once per date.
- **Protocol-level:** an in-process MCP `Client` lists the 19 tools, checks annotations, calls a
  tool and gets structured content, and checks that errors reach the model as readable tool errors.
- Manual end-to-end: server launched as a subprocess over **stdio** and over **Streamable HTTP**.
- `evals/questions.md`: 18 user questions with the tool the model should choose.

---

## 10. Likely interview questions

**What is MCP?** An open protocol (by Anthropic) that lets AI apps connect to tools and data
through one standard interface. A server exposes tools (with JSON-schema inputs) and the client
(Claude Desktop, Claude Code, IDEs) lets the model call them. Transports: stdio for local,
Streamable HTTP for remote.

**Why not just call the APIs from a chatbot?** MCP makes the tools reusable by any MCP client,
and the model decides when to call which tool based on the descriptions.

**How do you make the model pick the right tool?** Clear tool names, descriptions that say what
the data is and is not, server instructions, annotations (read-only/destructive), errors that
say what to do next ("call search_commodity"), and an eval list to check it.

**How do you handle API failures?** Retries with exponential backoff for 429/5xx/network errors,
including data.gov.in's 200-with-error-body; no retry for other 4xx; TTL cache; cache-aside
serves stored data if the live call fails; failed ingestion runs are logged with the error.

**How would you scale it?** Move SQLite to Postgres, run ingestion as a scheduled job (cron,
GitHub Actions or a cloud scheduler), put the HTTP server behind a reverse proxy, add auth
(the SDK supports OAuth), move the TTL cache to Redis if there are several server instances.

**What would you do differently / next?** Backfill history from CEDA Ashoka (needs a key),
road distance via OpenRouteService, more alias coverage, publish to PyPI and the MCP Registry.

**What surprised you with real data?** The test data was too clean. The live feed spelled the state "Keralam", misspelled districts and used long commodity names, so `--state Kerala` silently returned nothing. I added a warning for empty runs, a name-matching layer, and regression tests built from the real names.

**How do people connect to it?** Local apps (Claude Desktop, Claude Code, VS Code, Cursor) start it
over stdio with `uvx indialens-mcp`. Cloud apps (claude.ai, ChatGPT, Gemini) need a public HTTPS
URL, so it also serves Streamable HTTP (`--http`) behind a tunnel or proxy. See `docs/CONNECT.md`.

**What is DNS rebinding and why did it matter?** A malicious web page can make a browser send
requests to a server on your own machine by pointing its domain at 127.0.0.1. Checking the Host
header blocks that, so the SDK accepts only localhost. Behind a tunnel the Host is the public name,
so I allow-listed that one name instead of disabling the check.

**Hardest problem?** Data quality: hand-typed prices with typos. Solved with robust statistics,
flag-don't-delete, and keeping suspects out of rankings.

**Any security concerns?** API keys in URLs leaking via logs (fixed and tested); not exposing
internal exceptions to the client; not bypassing CAPTCHAs; no personal data stored; generic
User-Agent.

---

## 11. Resume lines (pick 2–3)

- Built **IndiaLens**, an open-source **MCP server** (Python, MCP SDK) exposing **19 tools** that
  let AI assistants answer everyday Indian queries (mandi prices, weather, air quality, gold
  rates, pincodes) from **6 free government/open data sources**.
- Designed a daily **ingestion pipeline** for Agmarknet data (data.gov.in) with idempotent SQLite
  upserts, run logging and **statistical outlier detection (median/MAD)** that flags hand-entry
  errors before they reach price rankings.
- Added **multilingual commodity resolution** (344 names across English, Hindi, Malayalam and
  Tamil, with fuzzy matching), geocoded "near me" market search, and price alerts via Telegram.
- Wrote **47 offline tests** (mocked HTTP, in-process MCP protocol tests); supported stdio and
  Streamable HTTP transports; fixed an API-key log leak found during testing.

Once it is live, add real numbers you have measured: how many mandis and rows you ingest
per day, days of history, users or GitHub stars.

---

## 12. Next steps (to finish before putting it on the resume)

1. Get a free data.gov.in key, run `indialens ingest-mandi`, and check real field names match
   (tests cover both known formats).
2. Run `indialens locate-markets` (geocodes about 4,000 mandis gradually) and schedule the cron jobs.
3. Push to GitHub, publish to PyPI (`indialens-mcp`), list in the MCP Registry.
4. Record a 2-minute demo: "cheapest thakkali near Kochi", the typo being caught, a gold bill.
5. Run the 18 eval questions in Claude Desktop and note the score.
