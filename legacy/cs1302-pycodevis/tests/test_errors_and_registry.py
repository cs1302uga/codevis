import tomllib
from dataclasses import dataclass
from importlib import resources

import pytest

import pycodevis
from pycodevis import errors, registry


@dataclass(frozen=True)
class _DummyAdapter:
    name: str
    value: int


def test_version_and_error_hierarchy() -> None:
    assert pycodevis.__version__ == "0.1.0"
    err = errors.TraceError(
        "guest failed",
        stdout="out",
        stderr="err",
        returncode=1,
        batch_result={"stopReason": "guest_exception"},
        partial_trace={"format": "modern", "steps": []},
    )
    assert isinstance(err, errors.PyCodeVisError)
    assert err.stdout == "out"
    assert err.stderr == "err"
    assert err.returncode == 1
    assert err.batch_result == {"stopReason": "guest_exception"}
    assert err.partial_trace == {"format": "modern", "steps": []}


def test_registry_register_lookup_replace_and_copy() -> None:
    reg: registry.Registry[_DummyAdapter] = registry.Registry("layout")
    a1 = _DummyAdapter("row-packing", 1)
    a2 = _DummyAdapter("row-packing", 2)
    b1 = _DummyAdapter("layered", 3)

    reg.register(a1)
    reg.register(b1)
    assert reg.names() == ("layered", "row-packing")
    assert reg.get("row-packing") is a1

    with pytest.raises(errors.RegistryError):
        reg.register(a2)

    clone = reg.copy()
    clone.register(a2, replace=True)
    assert clone.get("row-packing") is a2
    assert reg.get("row-packing") is a1

    clone.unregister("layered")
    assert clone.names() == ("row-packing",)
    with pytest.raises(errors.RegistryError):
        clone.get("layered")
    with pytest.raises(errors.RegistryError):
        clone.unregister("layered")


@pytest.mark.parametrize(
    "bad_name",
    ["", "Upper", "has space", 'bad"quote', "a.b", "-leading", "a" * 65],
)
def test_registry_rejects_invalid_names(bad_name: str) -> None:
    reg: registry.Registry[_DummyAdapter] = registry.Registry("theme")
    with pytest.raises(errors.RegistryError):
        reg.register(_DummyAdapter(bad_name, 0))


def test_tracer_pin_resource_is_packaged() -> None:
    raw = (
        resources
        .files("pycodevis.tracing")
        .joinpath("_tracer.toml")
        .read_text(encoding="utf-8")
    )
    data = tomllib.loads(raw)
    commit = data["tracer"]["commit"]
    tree_sha256 = data["tracer"]["tree_sha256"]
    assert commit == "91c34ec80d095da946129f03346d82558ea56e53"
    assert (
        tree_sha256
        == "269562c593bae47ccda124dc4cf48aca0165b88765c0440760780eff022ddec7"
    )
    assert len(tree_sha256) == 64
    assert all(ch in "0123456789abcdef" for ch in tree_sha256)
