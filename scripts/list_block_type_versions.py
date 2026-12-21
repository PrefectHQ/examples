# /// script
# requires-python = ">=3.12"
# dependencies = ["prefect>=3.9.6"]
# ///

"""
Get the registered versions of each block type in a workspace.

This can be helpful to identify older block types.
"""

import asyncio

# Rich is already installed as dependency of prefect
from rich.console import Console
from rich.table import Table

from prefect.client.orchestration import get_client


async def main():
    table = Table(
        title="Installed Block Types",
        show_header=True,
        show_footer=False,
        show_lines=True,
        expand=True,
    )
    table.add_column("No")
    table.add_column("Slug")
    table.add_column("Version")
    table.add_column("Created")
    table.add_column("Updated")
    table.add_column("Checksum")

    async with get_client() as client:
        block_types = await client.read_block_types()
        block_types = sorted(block_types, key=lambda x: x.slug)

        # A block type can exist without a registered schema, for example a
        # custom type whose schema was never saved. The client returns None for
        # those, so keep the slug from the block type itself.
        block_schemas = await asyncio.gather(
            *(
                client.get_most_recent_block_schema_for_block_type(
                    block_type_id=block_type.id
                )
                for block_type in block_types
            )
        )

        for idx, (block_type, block_schema) in enumerate(
            zip(block_types, block_schemas), start=1
        ):
            if block_schema is None:
                table.add_row(str(idx), block_type.slug, "no schema", "", "", "")
                continue
            table.add_row(
                str(idx),
                block_type.slug,
                block_schema.version,
                str(block_schema.created),
                str(block_schema.updated),
                block_schema.checksum,
            )

    console = Console()
    console.print(table)


if __name__ == "__main__":
    asyncio.run(main())
