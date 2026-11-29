"""Turn `aws ssm get-parameters-by-path --output json` (stdin) into a Compose .env file.

/rootcause/ANTHROPIC_API_KEY -> ANTHROPIC_API_KEY=... . Refuses values that
would break the file (newlines) and fails if a required secret is missing.
Never prints a value.
    usage: ... | python3 write_env.py <output-path> <project>
"""
import json
import re
import sys

REQUIRED = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "API_SECRET_KEY", "POSTGRES_PASSWORD")
NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def main() -> int:
    out_path, project = sys.argv[1], sys.argv[2]
    params = json.load(sys.stdin).get("Parameters", [])
    prefix = f"/{project}/"
    values: dict[str, str] = {}
    for p in params:
        name = p["Name"].removeprefix(prefix)
        if not NAME.match(name):
            print(f"skipping parameter with an unusable name: {p['Name']}", file=sys.stderr)
            continue
        if "\n" in p["Value"] or "\r" in p["Value"]:
            print(f"refusing {name}: the value contains a newline", file=sys.stderr)
            return 1
        values[name] = p["Value"]
    missing = [k for k in REQUIRED if not values.get(k)]
    if missing:
        print(f"missing required parameters under /{project}: {', '.join(missing)}", file=sys.stderr)
        return 1
    with open(out_path, "w", encoding="utf-8") as f:
        for name in sorted(values):
            f.write(f"{name}={values[name]}\n")
    print(f"wrote {len(values)} settings: {', '.join(sorted(values))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
