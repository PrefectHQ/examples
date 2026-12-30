# MCP authentication: API keys, OAuth and roles

Targets FastMCP 4.2.11, Keycloak 26.8.4 and Python 3.12+.

One [FastMCP](https://gofastmcp.com) server over a synthetic analytics warehouse (accounts, users, events, invoices), secured in three stages. It's the companion code for the article *MCP authentication: OAuth vs API keys, explained*.

| Folder | What changes | What it shows |
| --- | --- | --- |
| [`stage-1-api-key/`](stage-1-api-key/) | One shared key (`StaticTokenVerifier`) | Every caller is the same identity, and everyone can `delete_user` |
| [`stage-2-oauth/`](stage-2-oauth/) | Keycloak + `KeycloakAuthProvider` | Real per-user and per-service identity, still no limits |
| [`stage-3-authz/`](stage-3-authz/) | Roles, scope, tool visibility, `audit.log` | Each caller sees a different server |

Each stage folder is a complete, runnable copy of the server with its own README. `tools.py` is identical in every stage, so the security change is all that differs:

```bash
diff -ru stage-1-api-key/src stage-2-oauth/src
diff -ru stage-2-oauth/src stage-3-authz/src
```

## Run the offline tests

From this folder, run all three stages with [uv](https://docs.astral.sh/uv/) and the shared lockfile. You don't need Docker, credentials or a running server.

```bash
uv run --locked python verify.py
```

Each stage runs in a separate Python process with its own temporary DuckDB data.

- Stage 1 checks that callers share one identity and a wrong API key is rejected.
- Stage 2 checks the OAuth provider's issuer and audience without contacting Keycloak.
- Stage 3 starts a temporary local server and uses locally signed test tokens to check which tools each role can see and call. It also checks the audit log for allowed and denied calls.

## Run the demo

Needs [uv](https://docs.astral.sh/uv/) and, for stages 2 and 3, Docker. All three stages share this folder's `pyproject.toml` and `uv.lock`.

```bash
cd stage-1-api-key && make stage1 && cd ..
cd stage-2-oauth   && make up && make stage2 && cd ..
cd stage-3-authz   && make stage3 && make down    # Keycloak from `make up` still running
```

Each `make stageN` reseeds the local DuckDB data, starts the server, runs that stage's scripted demo, and stops the server. `make test` in any stage runs its tests without Keycloak.

The stage 2 and 3 demos log in to Keycloak automatically. To test browser sign-in yourself, follow the `--interactive` instructions in [stage 2](stage-2-oauth/) or [stage 3](stage-3-authz/).

Stage 3 also shows how to connect Claude Code, which signs in with a Client ID Metadata Document (CIMD), and an optional MotherDuck setup that adds a database-level permission layer.

The Keycloak users and secrets in the realm files are demo credentials for a local container. Don't reuse them anywhere.

Not included: FastMCP Gateway, TLS, secrets management, or anything production-grade.
