"""``python -m apb_export_ui.web.job <job-dir>``: convert, annotate, QC and package one upload.

Runs in its own process, one per job, so a crash or memory blow-up fails the job, not the
server. Conversion is the ``apb-export`` or ``apb2`` command itself; this module only orders
the commands, reads their results for QC, and writes ``status.json``, ``qc.json`` and the
downloads.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import override

import anndata as ad
import mudata as md
import numpy as np
import polars as pl
from apb2.api import ParsedLevel, read_parsed_levels, sidecar_path

from apb_export_ui.web.options import command, report_installed
from apb_export_ui.web.qc import Matrix, grouping_column, summarize
from apb_export_ui.web.store import DownloadFile, Job, Request, Step, write_json


class StepFailed(Exception):
    """A command exited non-zero; the message is what it reported."""


def error_text(output: str) -> str:
    """The ERROR messages a command logged, else the tail of its output."""
    errors = [line.split(" - ", 1)[-1] for line in output.splitlines() if "| ERROR" in line]
    if errors:
        return "\n".join(errors)
    lines = [line for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-5:]) or "the command failed without output"


class Runner:
    """One job's steps, each recorded in its status as it starts and ends."""

    __slots__ = ("job", "request", "status")

    def __init__(self, job: Job) -> None:
        self.job = job
        self.request = Request.read(job.request_path)
        self.status = job.status()

    def _path(self, relative: str | None) -> Path | None:
        return None if relative is None else self.job.root / relative

    def _step[T](self, name: str, action: Callable[[], T]) -> T:
        step = Step(name, "running", started=round(time.time(), 2))
        self.status.state = "running"
        self.status.steps.append(step)
        self.job.write_status(self.status)
        started = time.monotonic()
        try:
            result = action()
        except BaseException:
            step.state = "failed"
            step.seconds = round(time.monotonic() - started, 2)
            raise
        step.state = "done"
        step.seconds = round(time.monotonic() - started, 2)
        self.job.write_status(self.status)
        return result

    def _argument(self, part: str | Path) -> str:
        """A path inside the job folder relative to it; anything else as it is."""
        if isinstance(part, Path) and part.is_relative_to(self.job.root):
            return str(part.relative_to(self.job.root))
        return str(part)

    def _command(self, argv: list[str | Path]) -> None:
        """Run one CLI in the job folder with its output written straight into the job log, so
        the log shows the run as it happens; a failure reports what the command logged.

        Paths are passed relative to the job folder and the command is logged by name, so the
        commands in the log anyone with the job link can read name no server directory.
        """
        arguments = [self._argument(part) for part in argv]
        with self.job.log_path.open("a", encoding="utf-8") as log:
            log.write(f"$ {' '.join([Path(arguments[0]).name, *arguments[1:]])}\n")
        offset = self.job.log_path.stat().st_size
        with self.job.log_path.open("ab") as log:
            ran = subprocess.run(
                arguments,
                cwd=self.job.root,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                check=False,
            )
        with self.job.log_path.open("rb") as log:
            log.seek(offset)
            output = log.read().decode("utf-8", errors="replace")
        with self.job.log_path.open("a", encoding="utf-8") as log:
            log.write("\n")
        if ran.returncode != 0:
            raise StepFailed(error_text(output))

    def _vendor_options(self) -> list[str | Path]:
        software = self.request.software
        return [
            *(
                option
                for path in self.request.params
                for option in ("--params", self.job.root / path)
            ),
            *(["--software", software] if software is not None else []),
        ]

    def _base(self) -> str:
        """The input's name, which every download starts with; a folder input such as
        maxquant_v2.8.1.0 has no suffix to drop."""
        data = self.job.root / self.request.data
        return data.name if data.is_dir() else data.stem

    def convert(self, results: Path) -> None:
        """Write the chosen output into ``results``."""
        output, data = self.request.output, self.job.root / self.request.data
        base = self._base()
        annotation = self._path(self.request.annotation)
        fasta = self._path(self.request.fasta)
        results.mkdir()
        if output.command == "apb-export":
            target = results / f"{base}_{output.name}{output.extension}"
            annotated = (
                ["--annotation", annotation] if annotation is not None and output.annotation else []
            )
            checked = ["--fasta", fasta] if fasta is not None and output.fasta else []
            self._step(
                "convert",
                lambda: self._command(
                    [
                        command("apb-export"),
                        output.name,
                        data,
                        target,
                        *self._vendor_options(),
                        *annotated,
                        *checked,
                    ]
                ),
            )
            if target.suffix == ".h5ads":
                _unpack(target)
            return
        self._apb_result(results, output.name)

    def _apb_result(self, results: Path, format_name: str) -> None:
        """Convert once and apply the optional annotation and FASTA before consumption."""
        data, base = self.job.root / self.request.data, self._base()
        annotation = self._path(self.request.annotation)
        fasta = self._path(self.request.fasta)
        results.mkdir(exist_ok=True)
        annotated_dir = results if fasta is None else self.job.root / "annotated"
        converted = annotated_dir if annotation is None else self.job.root / "converted"
        converted.mkdir(exist_ok=True)
        self._step(
            "convert",
            lambda: self._command(
                [
                    command("apb2"),
                    "convert",
                    data,
                    "--format",
                    format_name,
                    "--output",
                    converted / base,
                    *self._vendor_options(),
                ]
            ),
        )
        if annotation is not None:
            annotated_dir.mkdir(exist_ok=True)
            self._step("annotate", lambda: self._annotate(converted, annotation, annotated_dir))
        if fasta is not None:
            self._step("verify-peptides", lambda: self._verify(annotated_dir, fasta, results))

    def _annotate(self, converted: Path, annotation: Path, results: Path) -> None:
        for source in result_paths(converted):
            self._command([command("apb2"), "annotate", source, annotation, results / source.name])

    def _verify(self, annotated: Path, fasta: Path, results: Path) -> None:
        """Check each result's peptides against the FASTA, as ``apb-fasta verify-peptides``."""
        for source in result_paths(annotated):
            self._command(
                [
                    command("apb-fasta"),
                    "verify-peptides",
                    source,
                    fasta,
                    "--output",
                    results / source.name,
                ]
            )

    def run(self) -> None:
        results = self.job.root / "results"
        self.convert(results)
        self._step("qc", lambda: write_json(self.job.qc_path, self.qc(results)))
        self._step("package", lambda: self.package(results))
        self.status.state = "done"
        self.job.write_status(self.status)

    def qc(self, results: Path) -> dict[str, object]:
        columns = annotation_columns(self._path(self.request.annotation))
        matrices = [
            {"file": path.name, **summarize(matrix)}
            for path in result_paths(results)
            for matrix in (
                anndata_matrices(path, columns)
                if self.request.output.command == "apb-export"
                else parsed_matrices(path, columns)
            )
        ]
        return {"matrices": matrices}

    def package(self, results: Path) -> None:
        """Move every file to the downloads, zipping folder results such as Parquet."""
        downloads = self.job.downloads
        downloads.mkdir()
        for entry in sorted(results.iterdir()):
            if entry.is_dir():
                shutil.make_archive(
                    str(downloads / entry.name), "zip", root_dir=results, base_dir=entry.name
                )
            else:
                entry.replace(downloads / entry.name)
        self.status.files = [
            DownloadFile(path.name, path.stat().st_size) for path in sorted(downloads.iterdir())
        ]


class QpxRunner(Runner):
    """An APB result consumed by the installed report application, with QPX downloads named
    after the input as other targets' are: ``<input>_qpx.zip``, ``<input>_pmultiqc.html`` and
    the full report folder ``<input>_pmultiqc.zip``."""

    __slots__ = ()

    @override
    def convert(self, results: Path) -> None:
        self._apb_result(self.job.root / "apb", "parquet")
        (source,) = result_paths(self.job.root / "apb")
        results.mkdir()
        report = results / f"{self._base()}_pmultiqc"
        self._step("pmultiqc", lambda: self._command([command("apb-pmultiqc"), source, report]))

    @override
    def qc(self, results: Path) -> dict[str, object]:
        columns = annotation_columns(self._path(self.request.annotation))
        return {
            "matrices": [
                {"file": source.name, **summarize(matrix)}
                for source in result_paths(self.job.root / "apb")
                for matrix in parsed_matrices(source, columns)
            ]
        }

    @override
    def package(self, results: Path) -> None:
        report = results / f"{self._base()}_pmultiqc"
        shutil.copyfile(report / "multiqc_report.html", results / f"{report.name}.html")
        shutil.make_archive(
            str(results / f"{self._base()}_qpx"), "zip", root_dir=report, base_dir="data.qpx"
        )
        super().package(results)


def _unpack(folder: Path) -> None:
    """A directory of one ``.h5ad`` per level, as exploreDE's, as files named after it, so each
    level is its own download: ``report_explorede.h5ads/protein.h5ad`` becomes
    ``report_explorede_protein.h5ad``, its sidecar likewise, which then names the new file."""
    moved = []
    for entry in sorted(folder.iterdir()):
        target = folder.with_name(f"{folder.stem}_{entry.name}")
        entry.replace(target)
        moved.append(target)
    folder.rmdir()
    for target in moved:
        sidecar = sidecar_path(target)
        if sidecar.is_file():
            _rename_artifact(sidecar, target.name)


def _rename_artifact(sidecar: Path, name: str) -> None:
    """The sidecar's ``artifact.name`` set to the file it now sits beside."""
    record = json.loads(sidecar.read_text(encoding="utf-8"))
    artifact = record.get("artifact")
    if isinstance(artifact, dict):
        artifact["name"] = name
        sidecar.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def result_paths(folder: Path) -> list[Path]:
    """The results in a folder, without their APB sidecars."""
    entries = sorted(folder.iterdir())
    sidecars = {sidecar_path(entry) for entry in entries}
    return [entry for entry in entries if entry not in sidecars]


def annotation_columns(annotation: Path | None) -> list[str]:
    """The header of an uploaded CSV or TSV sample table, in file order."""
    if annotation is None:
        return []
    with annotation.open(encoding="utf-8-sig") as table:
        header = table.readline().rstrip("\r\n")
    separator = "\t" if "\t" in header else ","
    return [column.strip().strip('"') for column in header.split(separator)]


def _matrix(
    level: str,
    layer: str,
    samples: list[str],
    values: np.ndarray,
    sample_table: dict[str, list[str]],
    columns: list[str],
) -> Matrix:
    chosen = grouping_column(columns, sample_table)
    return Matrix(
        level=level,
        layer=layer,
        samples=samples,
        values=np.asarray(values, dtype=np.float64),
        groups=None if chosen is None else chosen[1],
        grouping=None if chosen is None else chosen[0],
    )


def _anndata_matrix(level: str, adata: ad.AnnData, columns: list[str]) -> Matrix:
    dense = adata.to_df().to_numpy()
    table = {str(column): adata.obs[column].astype(str).tolist() for column in adata.obs.columns}
    return _matrix(level, "X", [str(name) for name in adata.obs_names], dense.T, table, columns)


def anndata_matrices(path: Path, columns: list[str]) -> list[Matrix]:
    """X of an exported ``.h5ad``, or of each modality of an ``.h5mu``; a table export, such as
    MSstats' ``.csv`` or Perseus' ``.txt``, holds no matrix."""
    if path.suffix not in {".h5ad", ".h5mu"}:
        return []
    if path.suffix == ".h5mu":
        mdata = md.read_h5mu(path)
        return [
            _anndata_matrix(name, modality, columns)
            for name, modality in mdata.mod.items()
            if isinstance(modality, ad.AnnData)
        ]
    return [_anndata_matrix("X", ad.read_h5ad(path), columns)]


def _parsed_matrix(name: str, level: ParsedLevel, columns: list[str]) -> Matrix:
    obs = level.obs.frame.with_columns(pl.all().cast(pl.String).fill_null(""))
    samples = obs.select(pl.concat_str(level.obs.key_columns, separator=" | ")).to_series()
    values = level.layers[level.primary_layer_name].quantitative_values().to_numpy()
    table = {column: obs[column].to_list() for column in obs.columns}
    return _matrix(name, level.primary_layer_name, samples.to_list(), values, table, columns)


def parsed_matrices(path: Path, columns: list[str]) -> list[Matrix]:
    """The primary layer of every level of an APB2 result."""
    return [
        _parsed_matrix(name, level, columns)
        for name, level in read_parsed_levels(path).levels.items()
    ]


def runner_for(job: Job) -> Runner:
    """The job's runner: QPX makes a pMultiQC report where its application is installed; in a
    PyPI install, without it, QPX is an export like the others, tables only."""
    if Request.read(job.request_path).output.id == "apb-export:qpx" and report_installed():
        return QpxRunner(job)
    return Runner(job)


def main() -> None:
    """Run the job in ``sys.argv[1]`` and record its outcome; exit non-zero on failure."""
    job = Job(Path(sys.argv[1]))
    runner = runner_for(job)
    try:
        runner.run()
    except StepFailed as error:
        runner.status.state, runner.status.error = "failed", str(error)
        job.write_status(runner.status)
        sys.exit(1)
    except Exception as error:
        # The job's boundary: record the failure for the page, keep the trace in the log.
        with job.log_path.open("a", encoding="utf-8") as log:
            log.write(traceback.format_exc())
        runner.status.state, runner.status.error = "failed", f"{type(error).__name__}: {error}"
        job.write_status(runner.status)
        sys.exit(1)


if __name__ == "__main__":
    main()
