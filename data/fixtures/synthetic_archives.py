"""Deterministic, invented signals for ZIP validation. No measured data is used."""

from dataclasses import asdict
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from backend.app.archives import SYNTHETIC_PROVENANCE
from backend.app.compatibility import STARTING_PROFILE


def exchange_manifest() -> dict:
    manifest = asdict(STARTING_PROFILE)
    manifest["channels"] = list(manifest["channels"])
    manifest["provenance"] = SYNTHETIC_PROVENANCE
    manifest["domain_notes"] = "Synthetic fixture with invented values and pump-leakage labels."
    return manifest


def sample_rows(cycle_key: str) -> list[str]:
    return [
        f"{cycle_key},{channel.sensor_id},{index},{channel_number + (index % 13) / 4:.2f}\n"
        for channel_number, channel in enumerate(STARTING_PROFILE.channels, 1)
        for index in range(channel.samples_per_cycle)
    ]


def exchange_members(cycle_count: int = 1) -> dict[str, str]:
    cycle_keys = [f"synthetic-{number + 1}" for number in range(cycle_count)]
    return {
        "manifest.json": json.dumps(exchange_manifest()),
        "samples.csv": "cycle_id,sensor_id,sample_index,value\n" + "".join(
            row for cycle_key in cycle_keys for row in sample_rows(cycle_key)
        ),
        "labels.csv": "cycle_id,pump_leakage\n" + "".join(
            f"{cycle_key},{index % 3}\n" for index, cycle_key in enumerate(cycle_keys)
        ),
    }


def matrix_members() -> dict[str, str]:
    members = {"profile.txt": "100\t100\t0\t130\t0\n20\t90\t2\t115\t1\n"}
    for channel_number, channel in enumerate(STARTING_PROFILE.channels, 1):
        members[f"{channel.sensor_id}.txt"] = "".join(
            "\t".join(f"{cycle_number + channel_number + (index % 217) / 4:.2f}"
                      for index in range(channel.samples_per_cycle)) + "\n"
            for cycle_number in range(2)
        )
    return members


def write_synthetic_zip(path: Path, members: dict[str | ZipInfo, str | bytes]) -> Path:
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.comment = SYNTHETIC_PROVENANCE.encode("ascii")
        for member, content in members.items():
            info = ZipInfo(member) if isinstance(member, str) else member
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)
    return path
