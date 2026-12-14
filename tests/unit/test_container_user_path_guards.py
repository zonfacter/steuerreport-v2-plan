"""The end-to-end import must only target disposable offline Docker fixtures."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


def _script():
    script = Path(__file__).resolve().parents[2] / "scripts/check_container_user_path_v2.py"
    spec = spec_from_file_location("container_proof", script)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fixture():
    return {
        "Id": "c" * 64,
        "Config": {"Labels": {"org.opencontainers.image.version": "example",
                              "org.opencontainers.image.revision": "e" * 40,
                              "steuerreport.ci.synthetic": "1"}},
        "HostConfig": {"NetworkMode": "none", "ReadonlyRootfs": True, "PortBindings": {}},
        "Mounts": [{"Type": "volume", "Name": "f" * 64, "Destination": "/state", "RW": True}],
    }


def test_target_is_pinned_before_any_test_import():
    check = _script().synthetic_target
    info = _fixture()
    assert check(info, "e" * 40, "example") == "c" * 64
    with pytest.raises(ValueError, match="source_labels"):
        check(info, "a" * 40, "example")
    with pytest.raises(ValueError, match="source_labels"):
        check(info, "e" * 40, "older")
    del info["Config"]["Labels"]["steuerreport.ci.synthetic"]
    with pytest.raises(ValueError, match="require_isolated"):
        check(info, "e" * 40, "example")


@pytest.mark.parametrize("section,field,value", [
    ("HostConfig", "NetworkMode", "bridge"),
    ("HostConfig", "ReadonlyRootfs", False),
    ("HostConfig", "PortBindings", {"8010/tcp": [{}]}),
    ("Mount", "Name", "user-state"),
    ("Mount", "Type", "bind"),
    ("Mount", "RW", False),
    ("Mount", "Destination", "/var"),
    (None, "Mounts", []),
    (None, "Id", "floating-name"),
])
def test_refuse_non_test_container(section, field, value):
    info = _fixture()
    target = info["Mounts"][0] if section == "Mount" else info[section] if section else info
    target[field] = value
    with pytest.raises(ValueError, match="require_isolated"):
        _script().synthetic_target(info, "e" * 40, "example")
