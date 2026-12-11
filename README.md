# IndiaLens

**An MCP server that answers everyday questions about life in India, using free public data.**

**▶ Hosted MCP endpoint:** `https://indialens-mcp.onrender.com/mcp` · **PyPI:** [indialens-mcp](https://pypi.org/project/indialens-mcp/)

<!-- mcp-name: io.github.shibilbasith/indialens-mcp -->

Connect it to Claude Desktop, Claude Code or any MCP client and ask:

- *"Where are tomatoes cheapest near Kochi today?"* (or *"thakkali"*, *"टमाटर"*, *"തക്കാളി"*)
- *"Has onion got costlier this month in Kerala?"*
- *"Compare today's air quality in Kochi, Kozhikode and Bengaluru."*
- *"Price of a 10 g 22K gold chain with 12% making charge?"*
- *"Will it rain in Kozhikode tomorrow?"* · *"How far is 673001 from 682001?"*

## What it covers

| Module | Tools | Data source | Key |
|---|---|---|---|
| Mandi prices | `search_commodity`, `get_mandi_prices`, `find_cheapest_markets`, `compare_markets`, `get_price_trend`, `list_markets`, `create_price_alert`, `list_price_alerts`, `delete_price_alert` | Agmarknet via [data.gov.in](https://data.gov.in/resource/current-daily-price-various-commodities-various-markets-mandi) | free |
| Weather | `get_weather` | [Open-Meteo](https://open-meteo.com) | none |
| Air quality | `get_air_quality`, `compare_air_quality` | Open-Meteo / Copernicus CAMS, plus CPCB stations via data.gov.in | none / free |
| Gold & silver | `get_gold_silver_rates`, `estimate_jewellery_price`, `get_metal_price_history` | [gold-api.com](https://gold-api.com) spot, [Frankfurter](https://frankfurter.dev) FX | none |
| Pincodes | `lookup_pincode`, `find_pincode`, `distance_between_pincodes` | India Post via [postalpincode.in](http://www.postalpincode.in) | none |
| Housekeeping | `data_status` | local | none |

## Install

**Step-by-step setup for Claude Desktop, Claude Code, claude.ai, ChatGPT, Gemini, VS Code and Cursor:
[docs/CONNECT.md](docs/CONNECT.md).**

The quickest way is [uv](https://docs.astral.sh/uv/): no clone, no virtualenv. Add to
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "indialens": {
      "command": "uvx",
      "args": ["indialens-mcp"],
      "env": { "DATA_GOV_IN_API_KEY": "your-free-data.gov.in-key" }
    }
  }
}
```

Claude Code: `claude mcp add indialens -e DATA_GOV_IN_API_KEY=your-key -- uvx indialens-mcp`

Or install with pip: `pip install indialens-mcp`, which gives two commands:
`indialens-mcp` (starts the server) and `indialens` (data jobs, see below).

## Develop from source

```bash
git clone https://github.com/shibilbasith/indialens-mcp.git && cd indialens-mcp
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env          # paste your free data.gov.in key into DATA_GOV_IN_API_KEY

.venv/bin/indialens ingest-mandi --state Kerala   # fetch today's prices
.venv/bin/indialens locate-markets                # add coordinates for "near me" search
.venv/bin/indialens status
```

No key yet? Try every tool with clearly labelled **synthetic** prices:

```bash
INDIALENS_DB_PATH=./demo.db .venv/bin/indialens seed-demo
```

### Connect a source checkout to Claude Desktop

```json
{
  "mcpServers": {
    "indialens": {
      "command": "/absolute/path/to/indialens-mcp/.venv/bin/indialens",
      "args": ["serve"],
      "env": { "DATA_GOV_IN_API_KEY": "your-key" }
    }
  }
}
```

Claude Code: `claude mcp add indialens -- /absolute/path/.venv/bin/indialens serve`

Remote clients: `indialens serve --http --port 8000` serves Streamable HTTP at `/mcp`. Behind a tunnel
or proxy, add `--allowed-host your.public.host` (see [docs/CONNECT.md](docs/CONNECT.md)).

### Keep the data fresh (cron)

data.gov.in only serves *today's* mandi prices, so IndiaLens builds its own history by
saving each day. Schedule ingestion; Agmarknet fills in through the day:

```cron
30 13,20 * * *  cd /path/indialens-mcp && .venv/bin/indialens ingest-mandi >> ingest.log 2>&1
0  21    * * *  cd /path/indialens-mcp && .venv/bin/indialens locate-markets --limit 300
0  11    * * *  cd /path/indialens-mcp && .venv/bin/indialens snapshot-metals
```

## How it works

```
 cron ──► indialens ingest-mandi ──► data.gov.in (Agmarknet)
                 │   normalise ─► validate ─► upsert ─► flag outliers ─► check alerts ─► Telegram
                 ▼
          SQLite (WAL)  prices · market_locations · places · alerts · ingestion_runs · metal_snapshots
                 ▲
 MCP client ◄──► indialens serve (stdio | Streamable HTTP)
                 │   mandi tools read SQLite; if nothing recent is stored, fetch live once (cache-aside)
                 └── weather / air / gold / pincode: live APIs behind an in-memory TTL cache
```

- **Data quality:** Agmarknet is typed in by hand at ~4,000 mandis. Rows with min > max,
  a modal price outside min–max, or a price more than 3x off the day's median across markets
  (modified z-score > 3.5, using median/MAD so the outliers cannot skew the test) are
  flagged `suspect`, never deleted, and kept out of rankings and trends.
- **Names in four languages:** a curated alias table maps English, Hindi, Malayalam and Tamil
  names to Agmarknet's official names, with fuzzy matching for typos.
- **Honest answers:** every mandi response says prices are wholesale per quintal; AQI says it
  is modelled; gold says it is an estimate; distances say straight-line; demo data is labelled.
- **Reliability:** retries with exponential backoff (including data.gov.in's HTTP-200 rate-limit
  errors), TTL caching to respect free tiers, idempotent ingestion, an ingestion-run log, and
  expected failures returned to the model as readable tool errors.
- **Security:** the API key travels in data.gov.in URLs, so httpx request logging is turned down
  to keep it out of logs; unexpected exceptions are not exposed to the client.

## Limitations (and why some ideas are not included)

- Mandi prices are **wholesale**; shop prices are higher.
- Gold rates are **estimates** (spot × USD/INR × import duty). Jewellers price from a local board
  rate; pass it as `board_rate_per_gram` for an exact bill. Check the duty after each Budget.
- Air quality AQI is modelled; CPCB station readings (measured, but published unvalidated) are
  added when a key is set and a station is within 25 km.
- Not included, because there is no free official API: fuel prices (PPAC publishes reports only),
  train status (IRCTC/NTES have no public API), medicine ceiling prices (NPPA PDFs), government
  schemes (myScheme has no public API), retail essential-commodity prices (the Consumer Affairs
  portal is behind a CAPTCHA, which IndiaLens does not bypass).

## Development

```bash
.venv/bin/pytest -q      # 47 tests, no network: every API is mocked with httpx.MockTransport
```

`evals/questions.md` lists questions and the tool the model should pick.

## Data licences

Agmarknet and CPCB data: Government Open Data License – India (GODL), attribution to data.gov.in.
Open-Meteo: CC BY 4.0. India Post data via postalpincode.in. Gold spot from gold-api.com; FX from
Frankfurter (European Central Bank reference rates).

MIT licensed.
