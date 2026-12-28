# Check your own vacation balance with FastMCP

FastMCP 4.2.12 · Python 3.12–3.14 · [uv](https://docs.astral.sh/uv/)

Chris wants to spend two weeks in Japan. A trip planner can suggest ramen
shops, but can it check whether Chris has enough time off?

Run this from the repository root. The first run installs the locked dependencies.

```sh
cd fastmcp/servers/vacation-balance
uv run --locked python main.py
```

```text
Chris asked, 'Can I take two weeks off for a trip to Japan?'
Discovered get_vacation_balance() — Return the signed-in employee's remaining vacation days.
Chris has 3 vacation days left.
Request for Sam's balance rejected. This tool accepts no employee ID.
The trip needs 10 workdays. Chris is 7 days short.
```

The trip assumes two Monday-to-Friday weeks without holidays. A scripted
MCP client plays the part of the assistant. FastMCP's `asgi_server` runs the
HTTP app in the same process, so the demo exercises authentication without
opening a port. All employees and balances are fictional. You don't need
an AI model, API key or company account.

## Follow the request

1. [time_off.py](time_off.py) stands in for the Python code behind a
   company's Time Off tab. Its function takes an employee ID.
2. [server.py](server.py) uses `@mcp.tool` to register
   `get_vacation_balance()`. The server requires `vacation:read` permission.
   It takes the employee ID from the verified token's subject (`sub`).
   Chris and Sam use the same application (`client_id`) but have different subjects.
3. [main.py](main.py) signs in with a simulated token. The client calls
   `list_tools()` to discover the tool and `call_tool()` to get the balance.
   The tool takes no arguments. When the client tries to pass
   `employee_id="sam"`, FastMCP rejects the extra argument before the
   lookup runs.

## Try it yourself

Change Chris's balance in [time_off.py](time_off.py) from `3` to `10` and
run the demo again. The trip now fits, and the request for Sam's balance
still fails. Restore the sample balance before running the tests.

```sh
uv run --locked python test_vacation.py
```

The tests exercise both employees on the same server. They also check
missing and invalid tokens, a token without permission, missing or unknown
employee identities, and the attempt to choose a coworker. Expect log
messages for deliberately rejected calls.

## Adapting the example

Anyone with this demo can use either sample token. Keep
[`StaticTokenVerifier`](https://gofastmcp.com/docs/servers/auth/token-verification)
for local testing only. In a deployed app, verify tokens from your identity
provider and map each [authenticated subject](https://gofastmcp.com/docs/servers/authorization)
to the employee record they're allowed to read. Keep that mapping on the server.
