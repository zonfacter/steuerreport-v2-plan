#!/usr/bin/env python3
"""Read-only, aggregate storage diagnostics for a Steuerreport V2 operator.

The command reports filesystem capacity for explicitly selected paths and the
non-verbose aggregate from ``docker system df``. It does not enumerate files,
container names, image names, volume names, or perform cleanup operations.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Sequence


DOCKER_DF_FORMAT = "{{.Type}}|{{.TotalCount}}|{{.Active}}|{{.Size}}|{{.Reclaimable}}"
_SIZE = r"\d+(?:\.\d+)?\s*(?:B|kB|KB|MB|GB|TB|PB|KiB|MiB|GiB|TiB|PiB)"
_SIZE_RE = re.compile(rf"^{_SIZE}$")
_RECLAIMABLE_RE = re.compile(rf"^{_SIZE}(?:\s+\(\d+(?:\.\d+)?%\))?$")
_RESOURCE_TYPES = {
    "Images": "images",
    "Containers": "containers",
    "Local Volumes": "local_volumes",
    "Build Cache": "build_cache",
}

DockerRunner = Callable[..., subprocess.CompletedProcess[str]]
_CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
_IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
_VOLUME_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
CONTAINER_DEPENDENCY_FORMAT = (
    '{{.Id}}|{{.State.Running}}|{{.Image}}|'
    '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}};{{end}}{{end}}'
)


def _filesystem_capacity(label: str, path: Path) -> dict[str, Any]:
    try:
        stats = os.statvfs(path)
    except PermissionError:
        return {"label": label, "status": "unavailable", "reason": "permission_denied"}
    except FileNotFoundError:
        return {"label": label, "status": "unavailable", "reason": "path_not_found"}
    except (OSError, ValueError):
        return {"label": label, "status": "unavailable", "reason": "filesystem_query_failed"}

    block_size = stats.f_frsize or stats.f_bsize
    if block_size <= 0 or stats.f_blocks < 0 or stats.f_bfree < 0 or stats.f_bavail < 0:
        return {"label": label, "status": "unavailable", "reason": "filesystem_stats_invalid"}

    total = stats.f_blocks * block_size
    free = stats.f_bfree * block_size
    available = stats.f_bavail * block_size
    if free > total or available > total:
        return {"label": label, "status": "unavailable", "reason": "filesystem_stats_invalid"}
    inode_data: dict[str, Any] = {"status": "not_reported"}
    if stats.f_files > 0 and 0 <= stats.f_favail <= stats.f_ffree <= stats.f_files:
        inode_data = {
            "status": "available",
            "total": stats.f_files,
            "free": stats.f_ffree,
            "available_to_unprivileged": stats.f_favail,
        }
    return {
        "label": label,
        "status": "available",
        "basis": "statvfs",
        "total_bytes": total,
        "used_bytes": total - free,
        "free_bytes": free,
        "available_to_unprivileged_bytes": available,
        "inodes": inode_data,
    }


def _parse_docker_summary(output: str) -> list[dict[str, Any]] | None:
    resources: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in output.splitlines():
        if not line:
            continue
        fields = line.split("|")
        if len(fields) != 5:
            return None
        docker_type, total_text, active_text, size_text, reclaimable_text = fields
        resource_type = _RESOURCE_TYPES.get(docker_type)
        if resource_type is None or resource_type in seen:
            return None
        total_text = total_text.strip()
        if not total_text.isdecimal():
            return None
        active_count: int | None
        if active_text.strip().isdecimal():
            active_count = int(active_text)
        elif active_text.strip().lower() in {"n/a", "-"}:
            active_count = None
        else:
            return None
        if active_count is not None and active_count > int(total_text):
            return None
        if not _SIZE_RE.fullmatch(size_text.strip()):
            return None
        if not _RECLAIMABLE_RE.fullmatch(reclaimable_text.strip()):
            return None

        resources.append(
            {
                "type": resource_type,
                "total_count": int(total_text),
                "active_count": active_count,
                "docker_reported_size": size_text.strip(),
                "docker_reported_reclaimable": reclaimable_text.strip(),
                "reclaimable_is_safe_to_delete": False,
            }
        )
        seen.add(resource_type)

    return resources if seen == set(_RESOURCE_TYPES.values()) else None


def _docker_summary(runner: DockerRunner) -> dict[str, Any]:
    command = ["docker", "system", "df", "--format", DOCKER_DF_FORMAT]
    try:
        result = runner(
            command,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except FileNotFoundError:
        return {"status": "unavailable", "reason": "docker_cli_not_found", "resources": []}
    except subprocess.TimeoutExpired:
        return {"status": "unavailable", "reason": "docker_command_timeout", "resources": []}
    except OSError:
        return {"status": "unavailable", "reason": "docker_command_unavailable", "resources": []}

    if result.returncode != 0:
        return {"status": "unavailable", "reason": "docker_command_failed", "resources": []}

    resources = _parse_docker_summary(result.stdout or "")
    if resources is None:
        return {"status": "unavailable", "reason": "docker_output_unrecognized", "resources": []}
    return {
        "status": "available",
        "basis": "docker system df aggregate; Docker-reported human-readable sizes",
        "resources": resources,
        "reclaimable_note": "Docker-Schaetzung, keine Aussage zur sicheren Loeschbarkeit oder Rollback-Abhaengigkeit.",
    }


def _dependency_lines(runner: DockerRunner, args: list[str]) -> list[str]:
    result = runner(["docker", *args], capture_output=True, text=True, timeout=20, check=False)
    if result.returncode != 0:
        raise ValueError("docker_dependency_query_failed")
    return [line for line in (result.stdout or "").splitlines() if line]


def _dependency_names(runner: DockerRunner, args: list[str], pattern: re.Pattern) -> set[str]:
    names = set(_dependency_lines(runner, args))
    if not all(pattern.fullmatch(name) for name in names):
        raise ValueError("docker_dependency_output_unrecognized")
    return names


def _reference_totals(known: set[str], running: set[str], stopped: set[str]) -> dict[str, int]:
    return {
        "known_resources": len(known),
        "referenced_by_running_containers": len(known & running),
        "referenced_only_by_stopped_containers": len(known & (stopped - running)),
        "without_container_reference": len(known - running - stopped),
        "references_missing_from_listing": len((running | stopped) - known),
    }


def _docker_dependencies(runner: DockerRunner) -> dict[str, Any]:
    try:
        containers = _dependency_names(runner, ["container", "ls", "--all", "--quiet", "--no-trunc"], _CONTAINER_ID)
        images = _dependency_names(runner, ["image", "ls", "--all", "--quiet", "--no-trunc"], _IMAGE_ID)
        volumes = _dependency_names(runner, ["volume", "ls", "--quiet"], _VOLUME_NAME)
        known = sorted(containers)
        active = set()
        observed = set()
        image_refs = {True: set(), False: set()}
        volume_refs = {True: set(), False: set()}
        for start in range(0, len(known), 100):
            for line in _dependency_lines(runner, [
                "container", "inspect", "--format", CONTAINER_DEPENDENCY_FORMAT, *known[start:start + 100],
            ]):
                identifier, state, image, mount_text = line.split("|")
                mounts = set(mount_text.rstrip(";").split(";")) if mount_text else set()
                if (identifier not in containers or identifier in observed or state not in {"true", "false"}
                        or not _IMAGE_ID.fullmatch(image) or not all(_VOLUME_NAME.fullmatch(mount) for mount in mounts)):
                    raise ValueError("docker_dependency_output_unrecognized")
                observed.add(identifier)
                running = state == "true"
                if running:
                    active.add(identifier)
                image_refs[running].add(image)
                volume_refs[running].update(mounts)
        if observed != containers:
            raise ValueError("docker_dependency_output_unrecognized")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"status": "unavailable", "reason": "docker_dependency_query_incomplete"}
    return {
        "status": "available",
        "containers": {"running": len(active), "stopped": len(containers - active)},
        "images": _reference_totals(images, image_refs[True], image_refs[False]),
        "local_volumes": _reference_totals(volumes, volume_refs[True], volume_refs[False]),
        "build_cache": {"basis": "docker_system_df_aggregate"},
        "stopped_references_may_be_rollback_dependencies": True,
    }


def collect_inventory(
    paths: Sequence[tuple[str, Path]],
    docker_data_path: Path | None,
    runner: DockerRunner,
) -> dict[str, Any]:
    filesystems = [
        _filesystem_capacity(label, path) for label, path in paths
    ]
    if docker_data_path is not None:
        docker_filesystem = _filesystem_capacity("docker_data_path", docker_data_path)
        docker_filesystem["daemon_path_binding"] = "operator_supplied_unverified"
        filesystems.append(docker_filesystem)
    docker = _docker_summary(runner)
    complete = docker["status"] == "available" and all(
        filesystem["status"] == "available" for filesystem in filesystems
    )
    return {
        "status": "complete" if complete else "partial",
        "mode": "read_only",
        "filesystems": filesystems,
        "docker": docker,
        "scope_note": (
            "Die Ausgabe enthaelt keine Dateinamen oder Docker-Ressourcennamen. "
            "Es werden keine Bereinigungs- oder Schreibaktionen ausgefuehrt. "
            "Der Status bestaetigt nur die Abfragen, keine Speicherfreigabe; "
            "Quotas und der Docker-Daemon-Pfad sind nicht verifiziert."
        ),
    }


def _human_bytes(value: int) -> str:
    amount = float(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{value} B"


def _render_text(report: dict[str, Any]) -> str:
    lines = ["Speicherdiagnose (nur lesend)", f"Status: {report['status']}", "Dateisysteme:"]
    for filesystem in report["filesystems"]:
        label = filesystem["label"]
        if filesystem["status"] != "available":
            lines.append(f"  {label}: nicht verfuegbar ({filesystem['reason']})")
            continue
        lines.append(
            f"  {label}: frei {_human_bytes(filesystem['free_bytes'])}; "
            f"verfuegbar {_human_bytes(filesystem['available_to_unprivileged_bytes'])}; "
            f"belegt {_human_bytes(filesystem['used_bytes'])} von {_human_bytes(filesystem['total_bytes'])}"
        )
        inodes = filesystem["inodes"]
        if inodes["status"] == "available":
            lines.append(f"    Inodes verfuegbar: {inodes['available_to_unprivileged']} von {inodes['total']}")
        else:
            lines.append("    Inodes: nicht gemeldet")
        if filesystem.get("daemon_path_binding"):
            lines.append("    Docker-Pfad: Betreiberangabe, nicht mit dem Daemon abgeglichen")

    if gate := report.get("capacity_gate"):
        lines.append(f"Speichervorpruefung: {gate['status']}")

    dependency_report = report.get("docker_dependencies")
    if dependency_report:
        lines.append(f"Docker-Referenzen: {dependency_report['status']}")
        if dependency_report["status"] == "available":
            for resource in ("images", "local_volumes"):
                counts = dependency_report[resource]
                lines.append(
                    f"  {resource}: laufend referenziert {counts['referenced_by_running_containers']}; "
                    f"nur gestoppt referenziert {counts['referenced_only_by_stopped_containers']}; "
                    f"ohne Containerreferenz {counts['without_container_reference']}"
                )

    docker = report["docker"]
    lines.append("Docker:")
    if docker["status"] != "available":
        lines.append(f"  Zusammenfassung nicht verfuegbar ({docker['reason']})")
    else:
        for resource in docker["resources"]:
            active = "unbekannt" if resource["active_count"] is None else str(resource["active_count"])
            lines.append(
                f"  {resource['type']}: gesamt {resource['total_count']}, aktiv {active}; "
                f"Docker meldet {resource['docker_reported_size']}, "
                f"reclaimable {resource['docker_reported_reclaimable']}"
            )
        lines.append(f"  Hinweis: {docker['reclaimable_note']}")
    lines.append(report["scope_note"])
    return "\n".join(lines)


def _positive_budget(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 20 or int(value) == 0:
        raise argparse.ArgumentTypeError("Ganzzahliges Budget groesser als null erwartet")
    return int(value)


def _capacity_gate(report: dict[str, Any], required_bytes: int, required_inodes: int | None) -> dict[str, Any]:
    filesystem = next(row for row in report["filesystems"] if row["label"] == "docker_data_path")
    available = filesystem.get("available_to_unprivileged_bytes")
    inodes = filesystem.get("inodes", {}).get("available_to_unprivileged")
    if available is None or (required_inodes is not None and inodes is None):
        status = "unavailable"
    elif available < required_bytes or (required_inodes is not None and inodes < required_inodes):
        status = "insufficient"
    else:
        status = "passed"
    return {
        "status": status, "required_bytes": required_bytes, "available_bytes": available,
        "required_inodes": required_inodes, "available_inodes": inodes,
        "daemon_path_binding": filesystem["daemon_path_binding"],
    }


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        action="append",
        dest="paths",
        help="zusaetzliches Dateisystem pruefen; der Pfad wird nicht ausgegeben",
    )
    parser.add_argument(
        "--docker-data-path",
        help="bekannten lokalen Docker-Datenpfad pruefen; nicht fuer entfernte Daemons",
    )
    parser.add_argument("--min-docker-free-bytes", type=_positive_budget, help="Platzbudget auf dem angegebenen Docker-Dateisystem")
    parser.add_argument("--min-docker-free-inodes", type=_positive_budget, help="Optionales Inode-Budget fuer dieselbe Vorpruefung")
    parser.add_argument("--docker-dependencies", action="store_true", help="Aggregierte Referenzen laufender und gestoppter Container ermitteln")
    parser.add_argument("--json", action="store_true", help="strukturierte Ausgabe")
    args = parser.parse_args(argv)
    if args.min_docker_free_bytes is not None and not args.docker_data_path:
        parser.error("--min-docker-free-bytes erfordert --docker-data-path")
    if args.min_docker_free_inodes is not None and args.min_docker_free_bytes is None:
        parser.error("--min-docker-free-inodes erfordert --min-docker-free-bytes")
    return args


def main(
    argv: Sequence[str] | None = None,
    *,
    docker_runner: DockerRunner | None = None,
) -> int:
    args = _arguments(argv)
    if args.paths:
        paths = [(f"requested_path_{index}", Path(value)) for index, value in enumerate(args.paths, 1)]
    else:
        paths = [("current_directory", Path.cwd())]
    docker_data_path = Path(args.docker_data_path) if args.docker_data_path else None
    runner = docker_runner or subprocess.run
    report = collect_inventory(paths, docker_data_path, runner)
    if args.docker_dependencies:
        report["docker_dependencies"] = _docker_dependencies(runner)
        if report["docker_dependencies"]["status"] != "available":
            report["status"] = "partial"
    if args.min_docker_free_bytes is not None:
        report["capacity_gate"] = _capacity_gate(report, args.min_docker_free_bytes, args.min_docker_free_inodes)
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        print(_render_text(report))
    if "capacity_gate" in report and report["capacity_gate"]["status"] != "passed":
        return 2
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
