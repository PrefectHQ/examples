"""Expose a personal vacation balance through FastMCP."""

from time_off import vacation_days_left

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token

# Demo only. Both people use the same app, but each token has its own subject.
auth = StaticTokenVerifier(
    tokens={
        "demo-chris": {
            "client_id": "trip-planner",
            "sub": "chris",
            "scopes": ["vacation:read"],
        },
        "demo-sam": {
            "client_id": "trip-planner",
            "sub": "sam",
            "scopes": ["vacation:read"],
        },
        "demo-no-consent": {"client_id": "trip-planner", "sub": "chris", "scopes": []},
    },
    required_scopes=["vacation:read"],
)
mcp = FastMCP("Time Off", auth=auth)


@mcp.tool
def get_vacation_balance() -> int:
    """Return the signed-in employee's remaining vacation days."""
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("Employee sign-in required.")

    remaining = vacation_days_left(token.subject)
    if remaining is None:
        raise ToolError("Vacation balance unavailable.")
    return remaining
