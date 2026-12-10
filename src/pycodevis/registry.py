"""Thread-safe generic adapter registry for swappable ``pycodevis`` seams.

Registries enforce safe adapter identifiers so adapter names can appear
directly in CLI options and SVG ``data-codevis-palette`` CSS selectors without
escaping or injection hazards.
"""

import re
import threading
from typing import Protocol

from pycodevis import errors

_VALID_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class NamedAdapter(Protocol):
    """Structural interface for any adapter stored in a ``Registry``.

    Attributes:
        name: Lowercase identifier matching ``^[a-z0-9][a-z0-9_-]{0,63}$``.
    """

    @property
    def name(self) -> str:
        """Unique adapter identifier."""
        ...


class Registry[T: NamedAdapter]:
    """Thread-safe registry mapping validated names to adapters.

    Callers running parallel tests can invoke ``copy()`` to obtain an isolated
    registry instance instead of mutating module-level default registries.

    Attributes:
        kind: Human-readable category name used in error messages.
    """

    def __init__(self, kind: str) -> None:
        """Initialize an empty registry.

        Args:
            kind: Short label describing stored adapters (e.g., ``"layout"``).
        """
        self.kind: str = kind
        self._lock = threading.RLock()
        self._items: dict[str, T] = {}

    def register(self, adapter: T, *, replace: bool = False) -> None:
        """Register an adapter under its validated ``name``.

        Args:
            adapter: Adapter instance exposing a valid ``name`` attribute.
            replace: When ``True``, overwrite an existing registration with
                the same name.

        Raises:
            RegistryError: If ``adapter.name`` is invalid or already
                registered when ``replace`` is ``False``.
        """
        name = adapter.name
        if not isinstance(name, str) or not _VALID_NAME_RE.match(name):
            raise errors.RegistryError(
                f"Invalid {self.kind} name {name!r}; must match "
                f"{_VALID_NAME_RE.pattern!r}."
            )
        with self._lock:
            if name in self._items and not replace:
                raise errors.RegistryError(
                    f"{self.kind.capitalize()} {name!r} is already registered."
                )
            self._items[name] = adapter

    def unregister(self, name: str) -> None:
        """Remove a registered adapter by name.

        Args:
            name: Registered adapter name to remove.

        Raises:
            RegistryError: If ``name`` is not registered.
        """
        with self._lock:
            if name not in self._items:
                raise errors.RegistryError(
                    f"Unknown {self.kind} {name!r}; cannot unregister."
                )
            del self._items[name]

    def get(self, name: str) -> T:
        """Look up a registered adapter by name.

        Args:
            name: Registered adapter identifier.

        Returns:
            The adapter registered under ``name``.

        Raises:
            RegistryError: If ``name`` is not registered.
        """
        with self._lock:
            try:
                return self._items[name]
            except KeyError as exc:
                available = ", ".join(sorted(self._items)) or "(none)"
                raise errors.RegistryError(
                    f"Unknown {self.kind} {name!r}. Available: {available}."
                ) from exc

    def names(self) -> tuple[str, ...]:
        """Return registered adapter names in sorted order.

        Returns:
            Sorted tuple of registered adapter names.
        """
        with self._lock:
            return tuple(sorted(self._items))

    def copy(self) -> Registry[T]:
        """Create a shallow independent copy for isolated testing.

        Returns:
            New ``Registry`` containing the same current mappings.
        """
        clone: Registry[T] = Registry(self.kind)
        with self._lock:
            clone._items = dict(self._items)
        return clone
