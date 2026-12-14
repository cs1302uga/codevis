"""Models Java values stored directly in a binding or object slot."""

import dataclasses
import re

_SIGNED_WIDTHS = {"byte": 8, "short": 16, "int": 32, "long": 64}


@dataclasses.dataclass(frozen=True, slots=True)
class Primitive:
    """A Java primitive stored by value.

    Attributes:
        type_name: Declared Java primitive type.
        value: Exact integer, boolean, character or floating-point bit string.
    """

    type_name: str
    value: int | bool | str

    def __post_init__(self) -> None:
        """Checks that the exact payload fits the declared Java type.

        Raises:
            ValueError: The type is unknown or the payload does not fit.
        """
        value = self.value
        if self.type_name in _SIGNED_WIDTHS:
            bound = 1 << (_SIGNED_WIDTHS[self.type_name] - 1)
            if type(value) is int and -bound <= value < bound:
                return
        elif self.type_name == "boolean" and type(value) is bool:
            return
        elif isinstance(value, str):
            if (
                self.type_name == "char"
                and len(value) == 1
                and ord(value) <= 65535
            ):
                return
            if self.type_name in ("float", "double"):
                digits = 8 if self.type_name == "float" else 16
                if len(value) == digits and re.fullmatch("[0-9a-fA-F]+", value):
                    return
        raise ValueError(f"Invalid Java primitive for {self.type_name!r}")


@dataclasses.dataclass(frozen=True, slots=True)
class Null:
    """An observed Java null with its declared reference type.

    Attributes:
        type_name: The declared class, interface or array type.
    """

    type_name: str

    def __post_init__(self) -> None:
        """Checks the declared reference type.

        Raises:
            ValueError: The type is missing or primitive.
        """
        if (
            not isinstance(self.type_name, str)
            or not self.type_name.strip()
            or self.type_name in _SIGNED_WIDTHS
            or self.type_name in ("boolean", "char", "float", "double", "void")
        ):
            raise ValueError("Expected a Java reference type")
