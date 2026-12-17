"""Write the GraphQL schema to docs/schema.graphql (a test checks it is up to date).

    python scripts/export_schema.py
"""

from pathlib import Path

from drivemem.api.graphql_schema import schema

OUT = Path(__file__).resolve().parents[1] / "docs" / "schema.graphql"

if __name__ == "__main__":
    OUT.write_text(schema.as_str() + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT.name}")
