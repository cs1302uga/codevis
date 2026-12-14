"""Models Python objects whose identities are separate from their values."""

import dataclasses


@dataclasses.dataclass(frozen=True, slots=True)
class Integer:
    """Contents of a Python integer object reached through a reference.

    Attributes:
        value: Arbitrary-precision integer.
    """

    value: int

    def __post_init__(self) -> None:
        """Checks that the contents represent a Python integer.

        Raises:
            ValueError: The payload is a boolean or another non-integer.
        """
        if type(self.value) is not int:
            raise ValueError("Expected an integer payload")


@dataclasses.dataclass(frozen=True, slots=True)
class NoneValue:
    """An observed Python None, distinct from a missing observation."""
