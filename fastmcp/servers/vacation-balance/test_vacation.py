"""Exercise discovery, access control and the trip planner through FastMCP."""

import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from server import auth, mcp

from fastmcp.utilities.tests import asgi_server
from main import main


class VacationTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_tool_returns_each_employees_own_balance(self):
        async with (
            asgi_server(mcp) as app,
            app.client(auth="demo-chris") as chris,
            app.client(auth="demo-sam") as sam,
        ):
            (tool,) = await chris.list_tools()
            self.assertEqual(tool.name, "get_vacation_balance")
            self.assertEqual(tool.input_schema["properties"], {})
            for client, days in [(chris, 3), (sam, 12), (chris, 3)]:
                result = await client.call_tool(tool.name)
                self.assertEqual(result.data, days)

    async def test_client_cannot_choose_a_coworker(self):
        async with asgi_server(mcp) as app, app.client(auth="demo-chris") as client:
            with patch("server.vacation_days_left") as lookup:
                denied = await client.call_tool(
                    "get_vacation_balance", {"employee_id": "sam"}, raise_on_error=False
                )
                self.assertTrue(denied.is_error)
                self.assertIsNone(denied.data)
                lookup.assert_not_called()

    async def test_missing_invalid_and_unapproved_tokens_are_rejected(self):
        async with asgi_server(mcp) as app, app.http_client() as client:
            for token in (None, "invalid", "demo-no-consent"):
                with (
                    self.subTest(token=token),
                    patch("server.vacation_days_left") as lookup,
                ):
                    headers = {"Authorization": f"Bearer {token}"} if token else {}
                    response = await client.post(
                        app.url,
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": "get_vacation_balance", "arguments": {}},
                        },
                    )
                    self.assertEqual(response.status_code, 401)
                    lookup.assert_not_called()

    async def test_no_balance_for_a_missing_or_unknown_employee(self):
        for subject in (None, "unknown"):
            token = {
                "client_id": "trip-planner",
                "sub": subject,
                "scopes": ["vacation:read"],
            }
            with (
                self.subTest(subject=subject),
                patch.dict(auth.tokens, {"demo-other": token}),
            ):
                async with (
                    asgi_server(mcp) as app,
                    app.client(auth="demo-other") as client,
                ):
                    result = await client.call_tool(
                        "get_vacation_balance", raise_on_error=False
                    )
                    self.assertTrue(result.is_error)
                    self.assertIsNone(result.data)

    async def test_trip_planner(self):
        output = StringIO()
        with redirect_stdout(output):
            await main()
        self.assertIn("Chris has 3 vacation days left.", output.getvalue())
        self.assertIn("Chris is 7 days short.", output.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
