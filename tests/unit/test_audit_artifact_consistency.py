"""Consistency of bounded report reads when a filesystem reuses its timestamps."""

import os

import pytest

from steuerreport_v2.domain import audit_artifacts as artifacts
from steuerreport_v2.domain.audit_artifacts import (
    ArtifactIntegrityError,
    read_regular_bytes,
    write_once,
)


def _change_after_eof(path, replacement, monkeypatch):
    snapshot = path.stat()
    original_read = os.read
    original_fstat = os.fstat
    changed = False

    def unchanged_metadata(descriptor):
        current = original_fstat(descriptor)
        if os.path.samestat(snapshot, current):
            return snapshot
        return current

    def read(descriptor, size):
        nonlocal changed
        block = original_read(descriptor, size)
        if not block and not changed and os.path.samestat(snapshot, original_fstat(descriptor)):
            changed = True
            path.write_bytes(replacement)
        return block

    monkeypatch.setattr(artifacts.os, "read", read)
    monkeypatch.setattr(artifacts.os, "fstat", unchanged_metadata)


@pytest.mark.parametrize(("initial", "replacement"), [
    (b"original", b"modified"),
    (b"A" * 65537, b"B" + b"A" * 65536),
    (b"A" * 65537, b"A" * 65536 + b"B"),
    (b"", b"x"),
    (b"end", b"en"),
])
def test_read_confirms_every_byte_even_if_file_metadata_is_unchanged(
    tmp_path, monkeypatch, initial, replacement,
):
    path = tmp_path / "report"
    path.write_bytes(initial)
    _change_after_eof(path, replacement, monkeypatch)

    with pytest.raises(ArtifactIntegrityError, match="^artifact_changed_during_read$"):
        read_regular_bytes(path, len(initial))
    assert path.read_bytes() == replacement


def test_repeated_publication_rechecks_existing_content_without_repair(tmp_path, monkeypatch):
    path = tmp_path / "report"
    write_once(path, b"original", mode=0o600)
    _change_after_eof(path, b"modified", monkeypatch)

    with pytest.raises(ArtifactIntegrityError, match="^artifact_changed_during_read$"):
        write_once(path, b"original", mode=0o600)
    assert path.read_bytes() == b"modified"
    assert list(tmp_path.iterdir()) == [path]


def test_short_verification_reads_are_bounded_on_the_same_open_file(tmp_path, monkeypatch):
    path = tmp_path / "report"
    content = b"abc" * 21847
    path.write_bytes(content)
    pread = os.pread
    offsets = []
    descriptors = set()

    def short_read(descriptor, size, offset):
        assert 0 < size <= 65536
        assert offset + size <= len(content) + 1
        descriptors.add(descriptor)
        offsets.append(offset)
        return pread(descriptor, min(997, size), offset)

    monkeypatch.setattr(artifacts.os, "pread", short_read)
    assert read_regular_bytes(path, len(content)) == content
    assert len(descriptors) == 1
    assert offsets[0] == 0 and offsets[-1] == len(content)
    assert len(offsets) == len(set(offsets))
    with pytest.raises(OSError):
        os.fstat(descriptors.pop())


def test_error_during_comparison_closes_descriptor_and_redacts_details(tmp_path, monkeypatch):
    path = tmp_path / "report"
    path.write_bytes(b"ok")
    opened = []

    def fail(descriptor, size, offset):
        opened.append(descriptor)
        raise OSError("private test detail")

    monkeypatch.setattr(artifacts.os, "pread", fail)
    with pytest.raises(ArtifactIntegrityError, match="^artifact_read_failed$") as caught:
        read_regular_bytes(path, 2)
    assert caught.value.__suppress_context__
    assert len(opened) == 1
    with pytest.raises(OSError):
        os.fstat(opened[0])


@pytest.mark.parametrize(("opening", "closing"), [(b"[", b"]"), (b'{"v":', b"}")])
def test_report_json_uses_the_same_nesting_limit_across_python_versions(opening, closing):
    def nested(levels):
        return b'{"value":' + opening * (levels - 1) + b'"[{]"' + closing * (levels - 1) + b"}"

    assert "value" in artifacts.read_json_object(nested(512))
    with pytest.raises(ArtifactIntegrityError, match="^artifact_invalid_json_object$"):
        artifacts.read_json_object(nested(513))


def test_json_nesting_counts_containers_on_one_path_only():
    raw = b'{"brackets":"' + b"[{" * 1000 + b'","siblings":[' + b"{}," * 2000 + b"[]]}"
    parsed = artifacts.read_json_object(raw)
    assert len(parsed["siblings"]) == 2001
    assert parsed["brackets"] == "[{" * 1000
