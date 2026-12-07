# Connecting IndiaLens to AI apps

IndiaLens can run in two ways, and which one an app needs decides everything else:

| How it runs | Apps | What you need |
|---|---|---|
| **Local (stdio)**: the app starts IndiaLens on your computer | Claude Desktop, Claude Code, VS Code (Copilot), Cursor, Gemini CLI, MCP Inspector | [uv](https://docs.astral.sh/uv/), nothing else |
| **Remote (HTTPS URL)**: the app's cloud calls IndiaLens over the internet | claude.ai (web and mobile), ChatGPT, Gemini app | IndiaLens running with `--http`, plus a public HTTPS address (a tunnel or a server) |

Get a free data.gov.in key first ([data.gov.in](https://data.gov.in) → sign up → My Account → API key).
Without it, weather, air quality, gold and pincode tools still work; mandi prices need the key.

## Part A: Local apps (easiest)

Install uv once:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh      # macOS / Linux
# Windows (PowerShell): powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Check it works: `uvx indialens-mcp --help` should print the server's options.

### Claude Desktop

Settings → Developer → **Edit Config** opens `claude_desktop_config.json`
(macOS `~/Library/Application Support/Claude/`, Windows `%APPDATA%\Claude\`). Add:

```json
{
  "mcpServers": {
    "indialens": {
      "command": "uvx",
      "args": ["indialens-mcp"],
      "env": { "DATA_GOV_IN_API_KEY": "your-key" }
    }
  }
}
```

Quit Claude Desktop fully and reopen it. The tools appear under the tools/connectors icon in a new chat.
If `uvx` is not found, use its full path (`which uvx` on macOS, `where uvx` on Windows).

### Claude Code

```bash
claude mcp add indialens -e DATA_GOV_IN_API_KEY=your-key -- uvx indialens-mcp
```

Run `/mcp` inside Claude Code to check that it is connected.

### VS Code (GitHub Copilot agent mode)

Create `.vscode/mcp.json` in a project (or run **MCP: Add Server** from the command palette):

```json
{
  "servers": {
    "indialens": {
      "type": "stdio",
      "command": "uvx",
      "args": ["indialens-mcp"],
      "env": { "DATA_GOV_IN_API_KEY": "your-key" }
    }
  }
}
```

### Cursor

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project) uses the same
`mcpServers` block as Claude Desktop above.

### Gemini CLI / Antigravity CLI

Google replaced Gemini CLI with **Antigravity CLI** for free and Google One accounts on
18 June 2026 ([migration guide](https://antigravity.google/docs/cli/gcli-migration)).
If you still have Gemini CLI (paid API key or Code Assist), run:

```bash
gemini mcp add -e DATA_GOV_IN_API_KEY=your-key indialens uvx indialens-mcp
```

or put the same `mcpServers` block as Claude Desktop into `~/.gemini/settings.json`.
Then run `/mcp` to list the tools. For Antigravity CLI, follow its migration guide for where
MCP servers are configured.

### MCP Inspector (test without any AI app)

```bash
npx @modelcontextprotocol/inspector uvx indialens-mcp
```

It opens a browser page where you can call each tool by hand. This is good for demos and debugging.

## Part B: Remote apps (claude.ai, ChatGPT, Gemini app)

These apps run in the cloud, so they cannot start a program on your computer. They need a
public **https://** URL that speaks MCP over Streamable HTTP.

### Step 1: Run IndiaLens with a public address

For a demo, use a free Cloudflare quick tunnel (no account needed).
[Install cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/), then:

```bash
# Terminal 1: get a public address; it prints something like https://abc-def.trycloudflare.com
cloudflared tunnel --url http://localhost:8000

# Terminal 2: start IndiaLens and allow that hostname
export DATA_GOV_IN_API_KEY=your-key
uvx indialens-mcp --http --port 8000 --allowed-host abc-def.trycloudflare.com
```

Your MCP URL is **`https://abc-def.trycloudflare.com/mcp`** (note the `/mcp`).

> **Why `--allowed-host`?** The MCP SDK protects local servers against DNS-rebinding attacks
> by accepting only `localhost` in the Host header. Behind a tunnel every request carries the
> tunnel's hostname and would be refused with `421 Invalid Host header`. `--allowed-host` adds
> just that one name and keeps the protection on. (`INDIALENS_ALLOWED_HOSTS=a.com,b.com` does
> the same through an environment variable.)

> **Security:** IndiaLens has no login. Anyone who has the URL can use the tools, which
> uses up your data.gov.in quota and lets them create price alerts. A quick tunnel is fine
> for a demo: the URL is random and dies when you press Ctrl+C. For a permanent deployment,
> put an authenticating proxy (OAuth or API key) in front of it.

Test it before adding it to an app:

```bash
npx @modelcontextprotocol/inspector     # choose "Streamable HTTP", paste the /mcp URL, Connect
```

### Step 2: Add the URL to the app

**claude.ai (web, desktop and mobile)**: all plans; Free allows one custom connector.
- Pro/Max: **Customize → Connectors → + Add → Add custom connector**, paste the URL,
  **Continue**, choose **No sign-in**, then **Add**.
- Team/Enterprise: an owner adds it under **Organization settings → Connectors → Add → Custom → Web**.
- In a chat, enable it from the connectors menu.

**ChatGPT** (web only): Business, Enterprise and Edu. OpenAI's FAQ says Pro can connect
custom servers with read/fetch permissions, but the same help article also lists only
Business/Enterprise/Edu, so check your plan.
- **Plugins** ([chatgpt.com/plugins](https://chatgpt.com/plugins)) → **+** → **Add custom MCP server**,
  give it a name, paste the URL under **Connection**, choose **No authentication**, accept the
  warning, then **Create as a plugin**.
- ChatGPT also offers a built-in **Tunnel** option for local servers, an alternative to cloudflared.
- IndiaLens marks its tools read-only or write (alerts) with MCP annotations, so ChatGPT
  knows which ones need confirmation.

**Gemini app**: only for personal Google accounts, age 18+, **in the US**, in English.
From India it will not be offered.
- gemini.google.com → **Settings → Connected Apps → Custom apps → Add a custom app**,
  paste the URL, then **Next**.
- Gemini expects OAuth by default, and IndiaLens has none, so this path is untested.

## Running the data jobs when installed with uvx

The `indialens` data commands ship in the same package:

```bash
uvx --from indialens-mcp indialens ingest-mandi --state Kerala
uvx --from indialens-mcp indialens locate-markets
uvx --from indialens-mcp indialens status
```

They share the database at `~/.indialens/indialens.db` with the server (change it with `INDIALENS_DB_PATH`).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `421 Invalid Host header` in the server log | Start with `--allowed-host <tunnel hostname>` |
| App says it cannot connect | The URL must end in `/mcp` and start with `https://`; the tunnel and the server must both be running |
| `uvx: command not found` in Claude Desktop | Desktop apps do not read your shell PATH: use the full path to `uvx` |
| Mandi tools say a key is missing | Set `DATA_GOV_IN_API_KEY` in the app's `env` block (or export it before `--http`) |
| Tools show old behaviour | `uvx` caches packages: run `uvx indialens-mcp@latest` once, or `uv cache clean indialens-mcp` |
