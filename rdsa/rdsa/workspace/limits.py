"""Bounds for everything that reads input of unknown size."""
from __future__ import annotations

from dataclasses import dataclass

MIB = 1 << 20


@dataclass(frozen=True)
class Limits:
    max_files: int = 20_000  # files in a folder or members of an archive
    max_file_bytes: int = 256 * MIB  # one file, also one expanded archive member
    max_total_bytes: int = 2048 * MIB  # a folder or an expanded archive
    max_xml_bytes: int = 64 * MIB
    max_xml_depth: int = 200
    max_xml_elements: int = 2_000_000
    max_findings: int = 200
    max_log_bytes: int = 64 * 1024  # kept of a job's output, half from its start, half its end
    job_timeout_s: float = 1800.0
