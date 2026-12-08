"""String ID mapping.

The contract uses string opaque IDs and a business_id query parameter.
Dograh uses integer IDs for workflows, campaigns and runs and takes the
org from the authenticated user. These helpers convert at the boundary,
and reject non-integer contract IDs with a contract 404 instead of a
Dograh 422.
"""

from api.services.omnibot.errors import contract_error


def str_id(value: int | str | None) -> str | None:
    """Render a Dograh integer id as a contract string id."""
    if value is None:
        return None
    return str(value)


def parse_int_id(value: str, what: str = "resource") -> int:
    """Parse a contract string id back to a Dograh integer id."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise contract_error(
            404, f"{what} {value} does not exist.", "not_found"
        ) from None


def parse_optional_int_id(value: str | None, what: str = "resource") -> int | None:
    """Parse an optional contract string id, None stays None."""
    if value is None or value == "":
        return None
    return parse_int_id(value, what)
