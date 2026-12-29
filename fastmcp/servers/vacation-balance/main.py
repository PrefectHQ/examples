"""Run the trip planner against the FastMCP server without opening a port."""

import asyncio

from server import mcp

from fastmcp.utilities.logging import configure_logging
from fastmcp.utilities.tests import asgi_server

WORKDAYS = 10  # Two Monday-to-Friday weeks with no holidays.


async def main() -> None:
    print("Chris asked, 'Can I take two weeks off for a trip to Japan?'")
    async with asgi_server(mcp) as app, app.client(auth="demo-chris") as client:
        # The planner discovers the tool and calls it on Chris's behalf.
        (tool,) = await client.list_tools()
        print(f"Discovered {tool.name}() — {tool.description}")
        balance = await client.call_tool(tool.name)
        print(f"Chris has {balance.data} vacation days left.")

        # Even if a prompt asks for someone else's balance, the server rejects it.
        other = await client.call_tool(
            tool.name, {"employee_id": "sam"}, raise_on_error=False
        )
        if not other.is_error:
            raise RuntimeError("The server accepted an employee ID.")
        print("Request for Sam's balance rejected. This tool accepts no employee ID.")

    shortfall = WORKDAYS - balance.data
    if shortfall > 0:
        print(f"The trip needs {WORKDAYS} workdays. Chris is {shortfall} days short.")
    else:
        print(f"Chris has enough time off for all {WORKDAYS} workdays.")


if __name__ == "__main__":
    # The rejected call is intentional. Show the plain-language result above.
    configure_logging(level="ERROR")
    asyncio.run(main())
