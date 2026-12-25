"""Where the files Muse ships with are: seed data, prompts, dictionaries."""

from lib.app_paths import resource_path


def data_path(*parts: str) -> str:
    """Absolute path of a read-only file or folder in src/muse/data."""
    return resource_path("src", "muse", "data", *parts)
