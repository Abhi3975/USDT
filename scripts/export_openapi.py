"""Write the API's OpenAPI document to docs/openapi.json (for client code generation).

uv run python scripts/export_openapi.py
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("JWT_SECRET", "openapi-export-only-not-a-real-secret-000")

from app.main import create_app  # noqa: E402

out = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
spec = create_app().openapi()
out.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n")
print(
    f"wrote {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}: "
    f"{len(spec['paths'])} paths"
)
