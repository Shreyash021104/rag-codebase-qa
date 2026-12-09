"""Fixture file for tests: a tiny 'repo' the MCP tests index."""


def parseConfig(path):
    """Read KEY=VALUE lines into a dict, skipping comments."""
    values = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values
