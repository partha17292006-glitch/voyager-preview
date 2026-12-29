# Voyager database access in Codex

On December 28, 2026, a fresh Codex session opened in this trusted workspace discovered 14 tools on `neon_voyager` through OAuth. The effective tool approval setting was `prompt`. Setup verified tool discovery without running a database query.

## Using the connection

Open this folder in Codex and start a fresh chat if the tools are missing. A useful first request is “Use neon_voyager to list only the table names in the public schema and confirm the database and branch. Do not read customer rows.” Review each request before approving it.

The local `.codex/config.toml` targets one Neon project with schema and SQL access, including writes. The project can contain multiple branches. Verify the branch and database before any change. Prefer aggregate counts for reporting. Review the SQL, affected rows and rollback plan before editing production. Test migrations on a separate branch first.

Neon hides setup secrets in tool results. SQL can still return private data. Keep credentials, recovery codes, session records and raw conversations out of chat. The MCP connection belongs to the developer workspace. Voyager's chatbot and hosted users have no access through it.

## Maintenance

In PowerShell, run `codex.cmd mcp login neon_voyager` from the project folder to renew authorization. Run `codex.cmd mcp logout neon_voyager` to sign out locally. The configuration is excluded from Git locally. A new checkout needs its own setup.

See [Neon's MCP access controls](https://neon.com/docs/ai/neon-mcp-server) and [Codex MCP configuration](https://developers.openai.com/codex/mcp/).
