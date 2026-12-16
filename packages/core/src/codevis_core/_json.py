"""Checks shared JSON syntax and containers before decoding observations."""

import json
from typing import Any

type _Record = dict[str, Any]


def _unique(pairs: list[tuple[str, Any]]) -> _Record:
    """Checks every JSON object before converting its entries to a mapping.

    Args:
        pairs: Entries in source order.

    Returns:
        A dictionary retaining all entries.

    Raises:
        ValueError: A key appears more than once, even inside extensions.
    """
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _invalid_number(token: str) -> None:
    """Rejects nonstandard JSON numbers in the parser.

    Args:
        token: A bare NaN or infinity token.

    Raises:
        ValueError: Always, since these tokens are not JSON.
    """
    raise ValueError(f"Invalid JSON number {token}")


def array(raw: Any) -> list:
    """Validates a JSON array without coercing strings or objects.

    Args:
        raw: Parsed input.

    Returns:
        The validated list.

    Raises:
        TypeError: The input is not an array.
    """
    if not isinstance(raw, list):
        raise TypeError("Expected a JSON array")
    return raw


def record(raw: Any) -> _Record:
    """Checks the container for a record or a map with arbitrary keys.

    Args:
        raw: Parsed input.

    Returns:
        The validated object.

    Raises:
        TypeError: The input is not an object.
    """
    if not isinstance(raw, dict):
        raise TypeError("Expected a JSON object")
    return raw


def parse(encoded_document: bytes | str) -> tuple[Any, bytes]:
    """Parses UTF-8 JSON once, rejecting duplicate keys at every level.

    Args:
        encoded_document: Original bytes or decoded text.

    Returns:
        The top-level value and original bytes for compatible resaves.

    Raises:
        TypeError: Input is neither bytes nor text.
        ValueError: The encoding or document is invalid.
    """
    if not isinstance(encoded_document, (bytes, str)):
        raise TypeError("Expected UTF-8 bytes or text")
    original = (
        encoded_document.encode()
        if isinstance(encoded_document, str)
        else encoded_document
    )
    doc = json.loads(
        original.decode("utf-8"),
        object_pairs_hook=_unique,
        parse_constant=_invalid_number,
    )
    return doc, original
