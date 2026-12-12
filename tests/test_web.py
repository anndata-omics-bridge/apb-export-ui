"""apb-export-web: upload, job, QC and downloads, on synthetic DIA-NN input."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from io import BytesIO
from pathlib import Path
from typing import IO, Any

import anndata as ad
import httpx
import mudata as md
import numpy as np
import pandas as pd
import polars as pl
import psutil
import pytest
from apb_export.api import Exporter
from fastapi.testclient import TestClient

from apb_export_ui.web.examples import (
    HEAD_LINES,
    Example,
    head,
    load_examples,
    read_examples,
    write_examples,
    write_previews,
)
from apb_export_ui.web.exports import Export, SoftwareHint, export_for, load_hints, rule_versions
from apb_export_ui.web.job import Runner, StepFailed, anndata_matrices, error_text, runner_for
from apb_export_ui.web.job import main as run_job
from apb_export_ui.web.options import (
    about,
    command,
    options_index,
    outputs,
    read_outputs,
    reads,
    write_options,
)
from apb_export_ui.web.qc import ALL_SAMPLES, Matrix, grouping_column, summarize
from apb_export_ui.web.server import Worker, create_app, kill_tree
from apb_export_ui.web.store import (
    DownloadFile,
    Job,
    JobStore,
    Output,
    Request,
    Status,
    safe_name,
    write_json,
)
from conftest import RUNS, DiannInput, write_diann

type Options = tuple[list[str], list[Output]]


@pytest.fixture(scope="module")
def index() -> dict[str, Any]:
    """What an examples index offers; built once, since it asks each target's --help."""
    return options_index()


@pytest.fixture(scope="module")
def options(index: dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Options:
    """What the server offers, as it reads the index at startup."""
    write_options(tmp_path_factory.mktemp("options") / "options.json", index, 1 << 30)
    return read_outputs(index)


def test_an_index_from_another_installation_is_refused(index: dict[str, Any]) -> None:
    moved = {**index, "installed": {**index["installed"], "apb-export": "0" * 40}}

    with pytest.raises(ValueError, match="examples index"):
        read_outputs(moved)


@pytest.fixture
def client(tmp_path: Path, options: Options) -> Iterator[tuple[TestClient, Worker, JobStore]]:
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    write_json(store.options_path, {"software": software, "outputs": [asdict(o) for o in outputs]})
    worker = Worker(store, timeout_seconds=600)
    with TestClient(create_app(store, worker, outputs, software, 1 << 30)) as test_client:
        yield test_client, worker, store


def _annotation(folder: Path) -> Path:
    """A prolfquapp-style sample table: the run key, then one condition per run."""
    table = folder / "samples.tsv"
    rows = "".join(f"{run}\t{run[4]}\n" for run in RUNS)
    table.write_text("raw_file\tcondition\n" + rows, encoding="utf-8")
    return table


def _fasta(folder: Path) -> Path:
    """Two proteins: PEPTIDEK's, and a ProteoBench-style contaminant holding CONTPEPK."""
    fasta = folder / "proteins.fasta"
    fasta.write_text(
        ">sp|P1|ONE_HUMAN One OS=Homo sapiens OX=9606 GN=ONE\nMPEPTIDEKAACLLKR\n"
        ">sp|Cont_P4|FOUR_BOVIN Four OS=Bos taurus OX=9913 GN=FOUR\nMCONTPEPKR\n",
        encoding="utf-8",
    )
    return fasta


def _post(
    test_client: TestClient,
    diann: DiannInput,
    output: str,
    annotation: Path | None = None,
    fasta: Path | None = None,
) -> httpx.Response:
    files = {
        "data": (diann.report.name, diann.report.read_bytes()),
        "params": (diann.log.name, diann.log.read_bytes()),
    }
    for field, path in (("annotation", annotation), ("fasta", fasta)):
        if path is not None:
            files[field] = (path.name, path.read_bytes())
    return test_client.post("/api/jobs", data={"output": output}, files=files)


def _submit(
    test_client: TestClient,
    diann: DiannInput,
    output: str,
    annotation: Path | None = None,
    fasta: Path | None = None,
) -> str:
    response = _post(test_client, diann, output, annotation, fasta)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_options_list_targets_formats_and_annotation_support(options: Options) -> None:
    software, outputs = options
    by_id = {output.id: output for output in outputs}

    assert "DIA-NN" in software
    assert by_id["apb-export:prolfqua"].extension == ".h5ad"
    assert by_id["apb-export:prolfqua"].annotation
    assert not by_id["apb-export:msmu"].annotation, "msmu's command takes no --annotation"
    assert {"apb2:hdf5", "apb2:parquet", "apb2:duckdb"} <= by_id.keys()
    assert all(output.fasta for output in outputs), "every output takes an optional FASTA"
    assert reads(by_id["apb-export:perseus"]) == ["protein"], "the page refuses examples without it"
    assert reads(by_id["apb2:parquet"]) == [], "an APB2 format writes whichever levels it finds"


def test_an_msmu_job_flags_the_uploaded_fastas_contaminants(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:msmu", fasta=_fasta(tmp_path))
    worker.join()

    assert test_client.get(f"/api/jobs/{job}/status.json").json()["state"] == "done"
    content = test_client.get(f"/api/jobs/{job}/files/report_msmu.h5mu").content
    target = tmp_path / "out.h5mu"
    target.write_bytes(content)
    var = md.read_h5mu(target)["psm"].var
    assert isinstance(var, pd.DataFrame)
    assert var.loc["CONTPEPK/2", "contaminant"] == 1


def test_an_apb2_job_checks_the_peptides_against_the_uploaded_fasta(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, store = client
    job = _submit(test_client, diann, "apb2:hdf5", _annotation(tmp_path), _fasta(tmp_path))
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    assert [step["name"] for step in status["steps"]] == [
        "convert",
        "annotate",
        "verify-peptides",
        "qc",
        "package",
    ]
    assert all(step["started"] and step["seconds"] is not None for step in status["steps"])
    log = test_client.get(f"/api/jobs/{job}/job.log")
    assert log.headers["content-type"] == "text/plain; charset=utf-8", "the log opens as text"
    commands = [line for line in log.text.splitlines() if line.startswith("$ ")]
    assert [line.split()[1:3] for line in commands] == [
        ["apb2", "convert"],
        ["apb2", "annotate"],
        ["apb-fasta", "verify-peptides"],
    ], "commands are logged by name, without their directory"
    assert commands[0].startswith("$ apb2 convert input/data/report.tsv --format hdf5 --output ")
    assert not any(str(store.root.absolute()) in line for line in commands), (
        "the log anyone with the job link reads names no server directory"
    )


def test_a_proteopy_job_annotates_its_proteins_from_the_uploaded_fasta(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:proteopy", fasta=_fasta(tmp_path))
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    names = [item["name"] for item in status["files"] if item["name"].endswith(".h5ad")]
    assert "report_proteopy_protein.h5ad" in names, "one ProteoPy file per level"
    content = test_client.get(f"/api/jobs/{job}/files/report_proteopy_protein.h5ad").content
    target = tmp_path / "out.h5ad"
    target.write_bytes(content)
    assert "in_fasta" in ad.read_h5ad(target).var.columns


def test_an_explorede_job_offers_one_file_per_level(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:explorede", _annotation(tmp_path))
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    names = [item["name"] for item in status["files"]]
    assert [name for name in names if name.endswith(".h5ad")] == [
        "report_explorede_precursor.h5ad",
        "report_explorede_protein.h5ad",
    ]
    qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
    assert len(qc["matrices"]) == 2, "QC for each level's file"
    download = test_client.get(f"/api/jobs/{job}/files/report_explorede_protein.h5ad")
    assert download.content[:8] == b"\x89HDF\r\n\x1a\n"
    sidecar = test_client.get(f"/api/jobs/{job}/files/report_explorede_protein.h5ad.apb.json")
    assert sidecar.json()["artifact"]["name"] == "report_explorede_protein.h5ad", (
        "the sidecar names the file it was delivered with"
    )


def test_prolfqua_job_groups_cv_by_the_annotation(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:prolfqua", _annotation(tmp_path))
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    assert [step["name"] for step in status["steps"]] == ["convert", "qc", "package"]
    names = [item["name"] for item in status["files"]]
    assert names == ["report_prolfqua.h5ad", "report_prolfqua.h5ad.apb.json"]
    qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
    (matrix,) = qc["matrices"]
    assert matrix["cv"]["grouping"] == "condition"
    assert [series["group"] for series in matrix["cv"]["series"]] == ["A", "B"]
    assert [sample["group"] for sample in matrix["samples"]] == ["A", "A", "B", "B"]
    download = test_client.get(f"/api/jobs/{job}/files/report_prolfqua.h5ad")
    assert download.status_code == 200
    assert download.content[:8] == b"\x89HDF\r\n\x1a\n"


def test_msmu_ignores_the_annotation_and_uses_all_samples(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:msmu", _annotation(tmp_path))
    worker.join()

    assert test_client.get(f"/api/jobs/{job}/status.json").json()["state"] == "done"
    qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
    assert {matrix["cv"]["grouping"] for matrix in qc["matrices"]} == {ALL_SAMPLES}


def test_apb2_parquet_is_annotated_and_zipped(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb2:parquet", _annotation(tmp_path))
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    assert [step["name"] for step in status["steps"]] == ["convert", "annotate", "qc", "package"]
    archive = next(item["name"] for item in status["files"] if item["name"].endswith(".zip"))
    content = test_client.get(f"/api/jobs/{job}/files/{archive}").content
    assert any(
        name.endswith("manifest.json") for name in zipfile.ZipFile(BytesIO(content)).namelist()
    )
    qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
    assert {matrix["cv"]["grouping"] for matrix in qc["matrices"]} == {"condition"}


@pytest.mark.parametrize("variant", ["plain", "grouped", "no_rt", "fasta"])
def test_qpx_job_generates_a_report_and_downloadable_tables(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path, variant: str
) -> None:
    test_client, worker, _ = client
    if variant == "no_rt":
        table = pl.read_csv(diann.report, separator="\t").drop("RT")
        table.write_csv(diann.report, separator="\t")
    annotation = _annotation(tmp_path) if variant == "grouped" else None
    fasta = _fasta(tmp_path) if variant == "fasta" else None
    job = _submit(test_client, diann, "apb-export:qpx", annotation, fasta)
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    assert "pmultiqc" in [step["name"] for step in status["steps"]]
    assert {item["name"] for item in status["files"]} == {
        "report_pmultiqc.zip",
        "report_pmultiqc.html",
        "report_qpx.zip",
    }, "named after the input, as every other target's downloads"
    report = test_client.get(f"/api/jobs/{job}/report")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/html")
    assert report.headers["content-disposition"].startswith("inline;")
    assert len(report.content) > 100_000
    assert 'filename="report_pmultiqc.html"' in report.headers["content-disposition"]
    downloaded = test_client.get(f"/api/jobs/{job}/files/report_pmultiqc.html")
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert downloaded.content == report.content

    tables = test_client.get(f"/api/jobs/{job}/files/report_qpx.zip")
    with zipfile.ZipFile(BytesIO(tables.content)) as archive:
        features = pl.read_parquet(BytesIO(archive.read("data.qpx/apb.feature.parquet")))
        assert features.height == diann.cells
        if variant == "no_rt":
            assert features.get_column("rt").null_count() == diann.cells
        else:
            assert features.get_column("rt").min() == 10, "as DIA-NN reports it, in minutes"
        samples = pl.read_parquet(BytesIO(archive.read("data.qpx/apb.sample.parquet")))
        if variant == "grouped":
            assert samples.get_column("condition").to_list() == ["A", "A", "B", "B"]
    bundle = test_client.get(f"/api/jobs/{job}/files/report_pmultiqc.zip")
    with zipfile.ZipFile(BytesIO(bundle.content)) as archive:
        run = json.loads(archive.read("report_pmultiqc/run.json"))
        assert run["state"] == "complete" and run["multiqc_exit_code"] == 0
        assert "execution.log" in " ".join(archive.namelist())
        plots = json.loads(archive.read("report_pmultiqc/multiqc_data/multiqc_data.json"))[
            "report_plot_data"
        ]
        assert "identification_summary_table" in plots
    assert test_client.get(f"/api/jobs/{job}/qc.json").json()["matrices"]
    test_client.delete(f"/api/jobs/{job}")
    assert test_client.get(f"/api/jobs/{job}/report").status_code == 404


def test_a_failing_conversion_reports_the_commands_error(
    client: tuple[TestClient, Worker, JobStore], tmp_path: Path
) -> None:
    test_client, worker, _ = client
    data = tmp_path / "nonsense.tsv"
    data.write_text("a\tb\n1\t2\n", encoding="utf-8")
    response = test_client.post(
        "/api/jobs",
        data={"output": "apb2:duckdb", "software": "DIA-NN"},
        files={"data": (data.name, data.read_bytes())},
    )
    job = response.json()["id"]
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "failed"
    assert status["error"]
    assert status["files"] == []
    log = test_client.get(f"/api/jobs/{job}/job.log")
    assert log.status_code == 200
    assert log.headers["content-type"] == "text/plain; charset=utf-8"
    assert "content-disposition" not in log.headers, "the browser shows the log, not a download"


def test_uploads_are_validated_before_a_job_exists(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput
) -> None:
    test_client, _, store = client
    data = {"data": (diann.report.name, diann.report.read_bytes())}

    assert test_client.post("/api/jobs", data={"output": "nope"}, files=data).status_code == 400
    no_params = test_client.post("/api/jobs", data={"output": "apb2:hdf5"}, files=data)
    assert no_params.status_code == 400
    unknown = {"output": "apb2:hdf5", "software": "Excel"}
    assert test_client.post("/api/jobs", data=unknown, files=data).status_code == 400
    assert list(store.jobs.iterdir()) == []


def test_an_oversized_upload_leaves_no_job(
    tmp_path: Path, options: Options, diann: DiannInput
) -> None:
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    worker = Worker(store, timeout_seconds=60)
    with TestClient(create_app(store, worker, outputs, software, 10)) as test_client:
        response = test_client.post(
            "/api/jobs",
            data={"output": "apb2:hdf5", "software": "DIA-NN"},
            files={"data": (diann.report.name, diann.report.read_bytes())},
        )
    assert response.status_code == 413
    assert list(store.jobs.iterdir()) == []


def test_files_are_served_only_by_listed_name(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput
) -> None:
    test_client, worker, _ = client
    job = _submit(test_client, diann, "apb-export:proteopy")
    worker.join()

    assert test_client.get(f"/api/jobs/{job}/request.json").status_code == 404
    assert test_client.get(f"/api/jobs/{job}/files/..%2Fstatus.json").status_code == 404
    assert test_client.get("/api/jobs/not-a-job/status.json").status_code == 404
    assert test_client.delete(f"/api/jobs/{job}").status_code == 200
    assert test_client.get(f"/api/jobs/{job}/status.json").status_code == 404


def test_report_route_requires_a_finished_listed_report(
    client: tuple[TestClient, Worker, JobStore],
) -> None:
    test_client, _, store = client
    job = store.create()
    job.downloads.mkdir()
    report = job.downloads / "pmultiqc_report.html"
    report.write_text("<html>report</html>")
    job.write_status(Status(id=job.id, state="done"))
    assert test_client.get(f"/api/jobs/{job.id}/report").status_code == 404
    for state in ("queued", "running", "failed"):
        status = Status(
            id=job.id, state=state, files=[DownloadFile(report.name, report.stat().st_size)]
        )
        job.write_status(status)
        assert test_client.get(f"/api/jobs/{job.id}/report").status_code == 404
    assert test_client.get("/api/jobs/not-a-job/report").status_code == 404


def test_report_process_failure_is_a_failed_job(
    tmp_path: Path, diann: DiannInput, options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = subprocess.run

    def command(
        argv: list[str],
        cwd: Path,
        stdout: IO[bytes],
        stderr: int,
        env: dict[str, str],
        check: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        if Path(argv[0]).name == "apb-pmultiqc":
            stdout.write(b"MultiQC report generation failed")
            return subprocess.CompletedProcess(argv, 1)
        return original(argv, cwd=cwd, stdout=stdout, stderr=stderr, env=env, check=check)

    monkeypatch.setattr("subprocess.run", command)
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    job = store.create()
    (job.inputs / diann.report.name).write_bytes(diann.report.read_bytes())
    (job.inputs / diann.log.name).write_bytes(diann.log.read_bytes())
    output = next(o for o in options[1] if o.id == "apb-export:qpx")
    request = Request(
        data=f"input/{diann.report.name}",
        output=output,
        params=(f"input/{diann.log.name}",),
        software="DIA-NN",
    )
    write_json(job.request_path, asdict(request))
    job.write_status(Status(id=job.id, state="queued"))
    monkeypatch.setattr("sys.argv", ["job", str(job.root)])
    with pytest.raises(SystemExit) as error:
        run_job()
    assert error.value.code == 1
    status = job.status()
    assert status.state == "failed"
    assert status.steps[-1].name == "pmultiqc" and status.steps[-1].state == "failed"
    assert status.files == []
    assert status.error == "MultiQC report generation failed"


def _qpx_job(store: JobStore, diann: DiannInput, options: Options) -> Job:
    job = store.create()
    (job.inputs / diann.report.name).write_bytes(diann.report.read_bytes())
    (job.inputs / diann.log.name).write_bytes(diann.log.read_bytes())
    output = next(o for o in options[1] if o.id == "apb-export:qpx")
    request = Request(
        data=f"input/{diann.report.name}",
        output=output,
        params=(f"input/{diann.log.name}",),
        software="DIA-NN",
    )
    write_json(job.request_path, asdict(request))
    job.write_status(Status(id=job.id, state="queued"))
    return job


def test_qpx_without_the_report_application_exports_tables_only(
    tmp_path: Path, diann: DiannInput, options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("apb_export_ui.web.job.report_installed", lambda: False)
    job = _qpx_job(JobStore(tmp_path / "store", ttl_seconds=3600), diann, options)
    runner = runner_for(job)
    assert type(runner) is Runner

    runner.run()

    status = job.status()
    assert status.state == "done"
    assert [step.name for step in status.steps] == ["convert", "qc", "package"]
    (archive,) = [item.name for item in status.files]
    assert archive.endswith(".qpx.zip")
    with zipfile.ZipFile(job.downloads / archive) as tables:
        assert any(name.endswith("apb.feature.parquet") for name in tables.namelist())


def test_qpx_is_described_as_tables_only_without_the_report_application(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert about()["apb-export:qpx"]["title"] == "pMultiQC / QPX"
    monkeypatch.setattr("apb_export_ui.web.options.report_installed", lambda: False)

    qpx = about()["apb-export:qpx"]

    assert qpx["title"] == "QPX"
    assert "without_report" not in qpx
    assert qpx["links"], "the links stay"


def test_command_finds_scripts_beside_the_interpreter() -> None:
    assert command("apb-export").parent == Path(sys.executable).parent
    with pytest.raises(FileNotFoundError, match="not installed"):
        command("no-such-apb-command")


def test_kill_tree_stops_a_job_process_and_its_children() -> None:
    sleeper = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "time.sleep(60)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", sleeper])
    parent = psutil.Process(process.pid)
    deadline = time.monotonic() + 10
    while not parent.children() and time.monotonic() < deadline:
        time.sleep(0.05)
    (child,) = parent.children()

    kill_tree(process.pid)

    process.wait(timeout=10)
    child.wait(timeout=10)
    assert not child.is_running()


def _log(job: Job) -> str:
    return job.log_path.read_text(encoding="utf-8") if job.log_path.is_file() else ""


def test_a_running_command_streams_its_output_and_records_its_start(
    tmp_path: Path, options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = tmp_path / "go"
    fake = tmp_path / "fake-apb2"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys, time\n"
        "print('parsing the report')\n"
        f"sentinel = pathlib.Path({str(sentinel)!r})\n"
        "deadline = time.monotonic() + 30\n"
        "while not sentinel.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
        "print('2026-11-21 | ERROR | apb2 - boom', file=sys.stderr)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    def installed(name: str) -> Path:
        return fake

    monkeypatch.setattr("apb_export_ui.web.job.command", installed)
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    job = store.create()
    (job.inputs / "report.tsv").write_text("a\tb\n", encoding="utf-8")
    output = next(o for o in options[1] if o.id == "apb2:duckdb")
    write_json(job.request_path, asdict(Request(data="input/report.tsv", output=output)))
    job.write_status(Status(id=job.id, state="queued"))
    runner = Runner(job)

    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(runner.convert, job.root / "results")
        deadline = time.monotonic() + 30
        while "parsing the report" not in _log(job) and time.monotonic() < deadline:
            time.sleep(0.05)
        log, step = _log(job), job.status().steps[-1]
        sentinel.touch()
        with pytest.raises(StepFailed, match=r"^boom$"):
            running.result()

    assert "parsing the report" in log, "the output reaches the log while the command runs"
    assert (step.name, step.state, step.seconds) == ("convert", "running", None)
    assert step.started is not None and abs(time.time() - step.started) < 60
    failed = runner.status.steps[-1]
    assert failed.state == "failed" and failed.seconds is not None


def test_the_page_and_options_are_served(client: tuple[TestClient, Worker, JobStore]) -> None:
    test_client, _, _ = client
    assert "DIA-NN" in test_client.get("/api/options.json").json()["software"]
    page = test_client.get("/")
    assert page.status_code == 200
    assert "<apb-upload-form>" in page.text
    assert page.headers["cache-control"] == "no-cache", "a rebuild must never strand an old page"
    script = re.search(r'src="\./(assets/[^"]+\.js)"', page.text)
    assert script is not None
    assert test_client.get(f"/{script.group(1)}").status_code == 200


def test_unfinished_jobs_fail_when_a_new_server_starts(tmp_path: Path) -> None:
    store = JobStore(tmp_path, ttl_seconds=0)
    job = store.create()
    job.write_status(Status(id=job.id, state="running"))
    store.interrupt_unfinished()
    assert job.status().state == "failed"
    store.expire()
    assert not job.root.exists(), "finished jobs past their time-to-live are deleted"


def test_expired_jobs_are_deleted_on_a_timer_without_new_submissions(
    tmp_path: Path, options: Options
) -> None:
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=0)
    worker = Worker(store, timeout_seconds=60)
    finished, running = store.create(), store.create()
    finished.write_status(Status(id=finished.id, state="done"))
    running.write_status(Status(id=running.id, state="running"))
    app = create_app(store, worker, outputs, software, 1 << 20, sweep_seconds=0.05)
    with TestClient(app):
        deadline = time.monotonic() + 10
        while finished.root.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    assert not finished.root.exists(), "a finished job past its time-to-live is deleted"
    assert running.root.exists(), "an unfinished job is kept"


def test_a_job_keeps_the_description_its_page_sent(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput
) -> None:
    test_client, worker, _ = client
    said = "Converts your DIA-NN files to ProteoPy (.h5ad)."
    files = {
        "data": (diann.report.name, diann.report.read_bytes()),
        "params": (diann.log.name, diann.log.read_bytes()),
    }
    form = {"output": "apb-export:proteopy", "description": said}
    job = test_client.post("/api/jobs", data=form, files=files).json()["id"]
    worker.join()

    status = test_client.get(f"/api/jobs/{job}/status.json").json()
    assert status["state"] == "done", status
    assert status["description"] == said, "a shared job link shows what the job converts"
    too_long = {**form, "description": "x" * 501}
    assert test_client.post("/api/jobs", data=too_long, files=files).status_code == 422


def test_a_table_export_has_no_matrix_to_summarize(tmp_path: Path) -> None:
    """MSstats' and Perseus' tables are read by those tools, not summarized as matrices."""
    table = tmp_path / "report_msstats.csv"
    table.write_text("Run,ProteinName,Intensity\nrun_A1,P1,1000\n", encoding="utf-8")
    perseus = tmp_path / "report_perseus.txt"
    perseus.write_text("Protein IDs\tIntensity run_A1\n#!{Type}T\tE\nP1\t1000\n", encoding="utf-8")

    assert anndata_matrices(table, []) == []
    assert anndata_matrices(perseus, []) == []


def test_qc_counts_densities_and_cv_by_group() -> None:
    values = np.array(
        [
            [100.0, 110.0, 1000.0, np.nan],
            [200.0, 0.0, 2000.0, 2200.0],
            [300.0, 330.0, np.nan, np.nan],
        ]
    )
    matrix = Matrix(
        "peptidoform_ion",
        "Intensity",
        ["a1", "a2", "b1", "b2"],
        values,
        ["A", "A", "B", "B"],
        "condition",
    )

    summary = summarize(matrix)

    assert summary["features"] == 3
    samples = summary["samples"]
    assert isinstance(samples, list)
    assert [sample["detected"] for sample in samples] == [3, 2, 2, 1]
    cv = summary["cv"]
    assert isinstance(cv, dict)
    a, b = cv["series"]
    assert (a["group"], a["features"], b["features"]) == ("A", 2, 1), "zero and NaN are missing"
    assert a["median"] == pytest.approx(100 * np.std([100, 110], ddof=1) / 105, abs=1e-3)
    assert sum(a["counts"]) == 2


def test_cv_falls_back_to_all_samples() -> None:
    matrix = Matrix("peptidoform_ion", "Intensity", ["s1", "s2"], np.array([[1.0, 3.0]]))
    cv = summarize(matrix)["cv"]
    assert isinstance(cv, dict)
    assert cv["grouping"] == ALL_SAMPLES
    assert cv["series"][0]["features"] == 1


def test_grouping_needs_a_column_that_splits_samples() -> None:
    table = {"raw_file": ["r1", "r2", "r3"], "condition": ["A", "A", "B"]}
    assert grouping_column(["raw_file", "condition"], table) == ("condition", ["A", "A", "B"])
    assert grouping_column(["raw_file", "absent"], table) is None
    constant = {**table, "disease": ["not available"] * 3}
    assert grouping_column(["disease", "condition"], constant) == ("condition", ["A", "A", "B"])
    written = {**table, "factor_value_spike": ["x", "y", "y"]}
    chosen = grouping_column(["condition", "factor value[spike]"], written)
    assert chosen == ("factor_value_spike", ["x", "y", "y"]), "matched as apb2 writes it"


def test_upload_names_lose_their_directories() -> None:
    assert safe_name("../../etc/passwd", "data") == "passwd"
    assert safe_name("C:\\runs\\report.tsv", "data") == "report.tsv"
    assert safe_name("..", "data") == "data"
    assert safe_name(None, "params") == "params"


def test_error_text_prefers_logged_errors() -> None:
    logged = "x | INFO | m - fine\ny | ERROR | m:f:1 - no rule matches\n"
    assert error_text(logged) == "no rule matches"
    assert error_text("") == "the command failed without output"


def _corpus(root: Path) -> Path:
    """A one-row corpus CSV: a synthetic DIA-NN 1.8 run stored as ProteoBench stores uploads."""
    folder = root / "submissions" / "one"
    folder.mkdir(parents=True)
    diann = write_diann(folder)
    diann.report.rename(folder / "input_file.tsv")
    diann.log.rename(folder / "param_0..txt")
    _annotation(folder).rename(folder / "sdrf.tsv")
    corpus = root / "corpus.csv"
    corpus.write_text(
        "input_file,vendor_parameter_file,module,software_name\n"
        "submissions/one/input_file.tsv,submissions/one/param_0..txt,dia_test,DIA-NN\n",
        encoding="utf-8",
    )
    return corpus


def _load(corpus: Path, root: Path, sdrf: Path | None = None) -> list[Example]:
    """The corpus's examples, named as the page names them."""
    return load_examples(
        corpus, root, sdrf, ["DIA-NN", "FragPipe"], load_hints()[1], rule_versions()
    )


@pytest.fixture
def examples(tmp_path: Path) -> list[Example]:
    root = tmp_path / "data"
    return _load(_corpus(root), root)


def test_the_example_list_rebuilds_its_examples_without_reading_them_again(
    tmp_path: Path, examples: list[Example]
) -> None:
    write_examples(tmp_path / "examples.json", examples, tmp_path)

    assert read_examples(tmp_path / "examples.json", tmp_path) == examples


def test_an_example_links_every_parameter_file_in_order(
    tmp_path: Path, examples: list[Example]
) -> None:
    (example,) = examples
    first = example.params[0]
    second = first.with_name("param_1..txt")
    second.write_text("second\n", encoding="utf-8")
    two = replace(example, params=(first, second), export=None)

    linked = two.link(tmp_path / "job", {"data", "params"})

    assert [path.name for path in linked["params"]] == ["param_0..txt", "param_1..txt"]
    assert [path.resolve() for path in linked["params"]] == [first, second]
    assert two.describe()["params"] == ["param_0..txt", "param_1..txt"]
    write_examples(tmp_path / "examples.json", [two], tmp_path)
    assert read_examples(tmp_path / "examples.json", tmp_path) == [two]


def test_every_uploaded_parameter_file_reaches_the_converter(
    client: tuple[TestClient, Worker, JobStore], diann: DiannInput, tmp_path: Path
) -> None:
    test_client, worker, store = client
    second = tmp_path / "settings.yml"
    second.write_text("params: 2\n", encoding="utf-8")
    response = test_client.post(
        "/api/jobs",
        data={"output": "apb2:parquet", "software": "DIA-NN"},
        files=[
            ("data", (diann.report.name, diann.report.read_bytes())),
            ("params", (diann.log.name, diann.log.read_bytes())),
            ("params", (second.name, second.read_bytes())),
        ],
    )
    assert response.status_code == 200, response.text
    job = response.json()["id"]
    worker.join()

    request = json.loads((store.jobs / job / "request.json").read_text(encoding="utf-8"))
    assert request["params"] == [f"input/params/{diann.log.name}", "input/params/settings.yml"]
    command = (store.jobs / job / "job.log").read_text(encoding="utf-8").splitlines()[0]
    assert command.count("--params") == 2
    assert command.index(diann.log.name) < command.index("settings.yml")


def test_an_example_brings_the_fasta_its_corpus_row_names(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (example,) = _load(_with_fasta(_corpus(root), root), root)

    assert example.fasta == root / "module.fasta"
    assert example.describe()["fasta"] == "module.fasta"
    assert example.inputs()["fasta"] == [("module.fasta", root / "module.fasta")]


def test_examples_read_a_corpus_and_find_its_sdrf(examples: list[Example]) -> None:
    (example,) = examples
    described = example.describe()
    keys = ("software", "version", "module", "data", "stored_data", "params", "annotation")
    assert {key: described[key] for key in keys} == {
        "software": "DIA-NN",
        "version": "1.8.1",
        "module": "dia_test",
        "data": ["report.tsv"],
        "stored_data": ["input_file.tsv"],
        "params": ["report.log.txt"],
        "annotation": "sdrf.tsv",
    }, "the names DIA-NN wrote, not ProteoBench's storage names"
    assert set(example.files()) == {"report.tsv", "report.log.txt", "sdrf.tsv"}
    assert described["levels"] == ["peptidoform_ion", "protein"], "what apb2 finds in it"


def test_examples_under_a_relative_root_have_absolute_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(tmp_path / "data")
    monkeypatch.chdir(tmp_path)

    (example,) = _load(corpus, Path("data"))

    assert example.data.is_absolute(), "a job's link to a relative path would dangle"
    assert example.annotation is not None and example.annotation.is_absolute()


def test_a_corpus_naming_a_missing_input_is_refused(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.csv"
    corpus.write_text(
        "input_file,vendor_parameter_file,module,software_name\nabsent.tsv,,m,Sage\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not exist"):
        load_examples(corpus, tmp_path)


def test_an_example_runs_without_upload_and_brings_its_annotation(
    tmp_path: Path, options: Options, examples: list[Example]
) -> None:
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    write_examples(store.examples_path, examples, tmp_path)
    worker = Worker(store, timeout_seconds=600)
    (example,) = examples
    with TestClient(create_app(store, worker, outputs, software, 1 << 30, examples)) as test_client:
        listed = test_client.get("/api/examples.json").json()["examples"]
        assert [item["id"] for item in listed] == [example.id]
        sdrf = test_client.get(f"/api/examples/{example.id}/sdrf.tsv")
        assert sdrf.text.startswith("raw_file\tcondition")
        assert test_client.get(f"/api/examples/{example.id}/corpus.csv").status_code == 404

        response = test_client.post(
            "/api/jobs", data={"output": "apb-export:prolfqua", "example": example.id}
        )
        job = response.json()["id"]
        worker.join()
        status = test_client.get(f"/api/jobs/{job}/status.json").json()
        assert status["state"] == "done", status
        qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
        assert {matrix["cv"]["grouping"] for matrix in qc["matrices"]} == {"condition"}
        assert (store.jobs / job / "input" / "data" / "report.tsv").is_symlink()

        mixed = test_client.post(
            "/api/jobs",
            data={"output": "apb2:hdf5", "example": example.id},
            files={"data": ("x.tsv", b"a\n")},
        )
        assert mixed.status_code == 400
        unknown = test_client.post("/api/jobs", data={"output": "apb2:hdf5", "example": "nope"})
        assert unknown.status_code == 404
        nothing = test_client.post("/api/jobs", data={"output": "apb2:hdf5"})
        assert nothing.status_code == 400


def test_a_module_sdrf_annotates_examples_and_groups_by_its_factor(
    tmp_path: Path, options: Options
) -> None:
    root = tmp_path / "data"
    corpus = _corpus(root)
    (root / "submissions" / "one" / "sdrf.tsv").unlink()
    modules = tmp_path / "modules"
    modules.mkdir()
    rows = "".join(f"{run}\t{run}.raw\t{run[4]}\n" for run in RUNS)
    (modules / "dia_test.sdrf.tsv").write_text(
        "source name\tcomment[data file]\tfactor value[condition]\n" + rows, encoding="utf-8"
    )
    (example,) = _load(corpus, root, modules)
    assert example.annotation == modules / "dia_test.sdrf.tsv"

    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    worker = Worker(store, timeout_seconds=600)
    with TestClient(
        create_app(store, worker, outputs, software, 1 << 30, [example])
    ) as test_client:
        job = test_client.post(
            "/api/jobs", data={"output": "apb-export:prolfqua", "example": example.id}
        ).json()["id"]
        worker.join()
        status = test_client.get(f"/api/jobs/{job}/status.json").json()
        assert status["state"] == "done", status
        qc = test_client.get(f"/api/jobs/{job}/qc.json").json()
    (matrix,) = qc["matrices"]
    assert matrix["cv"]["grouping"] == "factor_value_condition"
    assert [series["group"] for series in matrix["cv"]["series"]] == ["A", "B"]


def test_hints_name_every_offered_software_and_packaged_rule(options: Options) -> None:
    software, _ = options
    _, hints = load_hints()
    patterns = rule_versions()
    named = {rule for hint in hints.values() for export in hint.exports for rule in export.rules}
    # An export may name a rule apb2 is renaming; one that names no packaged rule is stale.
    stale = [
        export.result
        for hint in hints.values()
        for export in hint.exports
        if not set(export.rules) & patterns.keys()
    ]

    assert set(software) <= set(hints)
    assert stale == [], f"exports read by no packaged apb2 rule: {stale}"
    # AlphaDIA 1.10's rule reads only a table ProteoBench joined; AlphaDIA never writes it.
    unoffered = {"alphadia/v1_10/rules.json"}
    missing = patterns.keys() - named - unoffered
    assert missing == set(), f"apb2 rules without a hint: {missing}"
    assert not unoffered & named, "the page claims a rule it leaves out"
    assert hints["Sage"].params_required, "apb2 refuses Sage without its parameter file"
    assert all(hint.sources for hint in hints.values()), (
        "every hint cites where its names come from"
    )


def _with_fasta(corpus: Path, root: Path) -> Path:
    """The corpus with its one row naming a module FASTA under ``root``."""
    _fasta(root).rename(root / "module.fasta")
    rows = corpus.read_text(encoding="utf-8").splitlines()
    corpus.write_text(f"{rows[0]},fasta\n{rows[1]},module.fasta\n", encoding="utf-8")
    return corpus


def _run_example(tmp_path: Path, options: Options, files: str) -> tuple[JobStore, str]:
    root = tmp_path / "data"
    (example,) = _load(_with_fasta(_corpus(root), root), root)
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    worker = Worker(store, timeout_seconds=600)
    with TestClient(
        create_app(store, worker, outputs, software, 1 << 30, [example])
    ) as test_client:
        form = {"output": "apb2:hdf5", "example": example.id, "example_files": files}
        job = test_client.post("/api/jobs", data=form).json()["id"]
        worker.join()
    return store, job


def test_a_result_only_example_sends_the_result_and_the_software(
    tmp_path: Path, options: Options
) -> None:
    store, job = _run_example(tmp_path, options, "data")

    request = json.loads((store.jobs / job / "request.json").read_text(encoding="utf-8"))
    assert (request["params"], request["annotation"], request["software"]) == ([], None, "DIA-NN")
    command = (store.jobs / job / "job.log").read_text(encoding="utf-8").splitlines()[0]
    assert "--software DIA-NN" in command
    assert "--params" not in command


@pytest.mark.parametrize(
    ("files", "steps", "grouping"),
    [
        ("data,params", ["convert", "qc", "package"], ALL_SAMPLES),
        ("data,params,annotation", ["convert", "annotate", "qc", "package"], "condition"),
        (
            "data,params,annotation,fasta",
            ["convert", "annotate", "verify-peptides", "qc", "package"],
            "condition",
        ),
        ("data,params,fasta", ["convert", "verify-peptides", "qc", "package"], ALL_SAMPLES),
    ],
)
def test_an_example_adds_params_then_annotation(
    tmp_path: Path, options: Options, files: str, steps: list[str], grouping: str
) -> None:
    store, job = _run_example(tmp_path, options, files)

    finished = store.get(job)
    assert finished is not None
    status = finished.status()
    assert status.state == "done", status
    assert [step.name for step in status.steps] == steps
    qc = json.loads(finished.qc_path.read_text(encoding="utf-8"))
    assert {matrix["cv"]["grouping"] for matrix in qc["matrices"]} == {grouping}


def test_example_file_choices_must_start_with_the_result(tmp_path: Path, options: Options) -> None:
    root = tmp_path / "data"
    corpus = _corpus(root)
    (root / "submissions" / "one" / "sdrf.tsv").unlink()
    (example,) = _load(corpus, root)
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    worker = Worker(store, timeout_seconds=60)
    with TestClient(
        create_app(store, worker, outputs, software, 1 << 30, [example])
    ) as test_client:
        for files in ("params", "data,fasta", "data,params,annotation"):
            form = {"output": "apb2:hdf5", "example": example.id, "example_files": files}
            assert test_client.post("/api/jobs", data=form).status_code == 400, files
    assert list(store.jobs.iterdir()) == []


def test_a_compound_corpus_name_splits_into_parameter_and_result_software(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    corpus = _corpus(root)
    corpus.write_text(
        corpus.read_text(encoding="utf-8").replace(",DIA-NN\n", ",FragPipe (DIA-NN quant)\n"),
        encoding="utf-8",
    )
    (example,) = load_examples(corpus, root, software=["DIA-NN", "FragPipe"])
    assert (example.label, example.software, example.result_software) == (
        "FragPipe (DIA-NN quant)",
        "FragPipe",
        "DIA-NN",
    )


def test_a_two_file_export_names_its_files_in_the_tools_order() -> None:
    export = Export(
        rules=("alphadia/v1_12/rules.json",),
        versions="1.12",
        result=("precursors.tsv", "precursor.matrix.tsv"),
        params="log.txt",
        kinds=(".tsv",),
    )

    assert export.result_names(2) == ["precursors.tsv", "precursor.matrix.tsv"]
    assert export.result_names(1) is None, "one file of a two-file export has no fixed name"


def test_without_a_version_the_file_kind_alone_must_pick_the_export(tmp_path: Path) -> None:
    hints, patterns = load_hints()[1], rule_versions()
    table = tmp_path / "table.tsv"
    table.write_text("Sequence\n", encoding="utf-8")

    custom = export_for(hints["pb_custom"], patterns, "pb_custom", None, table)
    peaks = export_for(hints["MetaMorpheus"], patterns, "MetaMorpheus", None, table)
    ambiguous = export_for(hints["DIA-NN"], patterns, "DIA-NN", None, tmp_path / "report.parquet")

    assert custom is not None and custom.rules == ("pb_custom/rules.json",)
    assert peaks is not None and peaks.result == ("Task1-SearchTask/AllQuantifiedPeaks.tsv",)
    assert ambiguous is None, "DIA-NN 1.9 and 2.x both write report.parquet"


def test_a_folder_example_lists_and_serves_every_file_in_it(tmp_path: Path) -> None:
    folder = tmp_path / "data" / "txt"
    folder.mkdir(parents=True)
    for name in ("evidence.txt", "peptides.txt", "mqpar.xml"):
        (folder / name).write_text(f"{name}\n", encoding="utf-8")
    corpus = tmp_path / "corpus.csv"
    corpus.write_text(
        "input_file,vendor_parameter_file,module,software_name\ntxt,txt/mqpar.xml,m,MaxQuant\n",
        encoding="utf-8",
    )

    (example,) = load_examples(corpus, tmp_path / "data")
    write_previews(tmp_path / "previews", [example])

    assert example.describe()["folder_files"] == ["evidence.txt", "mqpar.xml", "peptides.txt"]
    assert example.levels is None, "apb2 reads no level from placeholder tables; all are offered"
    assert set(example.files()) == {"evidence.txt", "mqpar.xml", "peptides.txt"}
    assert (tmp_path / "previews" / example.id / "peptides.txt.json").is_file()


def test_example_previews_show_the_first_lines_of_each_file(
    tmp_path: Path, options: Options, examples: list[Example]
) -> None:
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    write_previews(store.previews, examples)
    (example,) = examples
    with TestClient(
        create_app(store, Worker(store, 60), outputs, software, 1 << 30, examples)
    ) as test_client:
        preview = test_client.get(f"/api/examples/{example.id}/head/report.tsv").json()
        sdrf = test_client.get(f"/api/examples/{example.id}/head/sdrf.tsv").json()
        absent = test_client.get(f"/api/examples/{example.id}/head/corpus.csv")

    assert preview["name"] == "report.tsv", "the name the page serves, not the stored one"
    assert preview["format"] == "text"
    assert preview["lines"][0].startswith("Run\tModified.Sequence\t")
    assert len(preview["lines"]) == HEAD_LINES and not preview["complete"]
    assert sdrf["complete"] and sdrf["lines"][0].startswith("raw_file\tcondition")
    assert absent.status_code == 404


def test_a_parquet_head_is_its_first_rows_as_tab_separated_text(tmp_path: Path) -> None:
    path = tmp_path / "report.parquet"
    pl.DataFrame({"Run": ["a", "b", "c"], "Intensity": [1.0, 2.0, None]}).write_parquet(path)

    preview = head(path)

    assert preview["format"] == "parquet"
    assert preview["lines"] == ["Run\tIntensity", "a\t1.0", "b\t2.0", "c\t"]
    assert preview["complete"]


def test_a_row_no_hint_describes_is_no_example(tmp_path: Path) -> None:
    root = tmp_path / "data"
    corpus = _corpus(root)
    diann = load_hints()[1]["DIA-NN"]
    unclaimed = SoftwareHint(exports=(), params_required=False, sources=diann.sources)

    offered = load_examples(corpus, root, None, ["DIA-NN"], {"DIA-NN": unclaimed}, rule_versions())

    assert offered == [], "the row stays in the corpus, but the page claims no export for it"
    assert len(_load(corpus, root)) == 1


def test_an_example_brings_its_secondary_file_as_one_folder(
    tmp_path: Path, options: Options
) -> None:
    root = tmp_path / "data"
    corpus = _corpus(root)
    folder = root / "submissions" / "one"
    (folder / "input_file_secondary.tsv").write_text("x\n", encoding="utf-8")
    (example,) = _load(corpus, root)
    software, outputs = options
    store = JobStore(tmp_path / "store", ttl_seconds=3600)
    write_examples(store.examples_path, [example], tmp_path)
    worker = Worker(store, timeout_seconds=600)
    with TestClient(
        create_app(store, worker, outputs, software, 1 << 30, [example])
    ) as test_client:
        listed = test_client.get("/api/examples.json").json()
        form = {"output": "apb2:hdf5", "example": example.id, "example_files": "data"}
        job = test_client.post("/api/jobs", data=form).json()["id"]
        worker.join()

    assert example.secondary == (folder / "input_file_secondary.tsv",)
    request = json.loads((store.jobs / job / "request.json").read_text(encoding="utf-8"))
    linked = store.jobs / job / request["data"]
    assert linked.is_dir(), "two result files reach the converter as one folder"
    assert sorted(path.name for path in linked.iterdir()) == [
        "input_file.tsv",
        "input_file_secondary.tsv",
    ], "DIA-NN writes one file, so the stored names stay"
    assert listed["examples"][0]["stored_data"] == ["input_file.tsv", "input_file_secondary.tsv"]


def test_several_uploaded_result_files_become_one_folder(
    client: tuple[TestClient, Worker, JobStore], tmp_path: Path
) -> None:
    test_client, worker, store = client
    files = [
        ("data", ("precursors.tsv", b"a\tb\n1\t2\n")),
        ("data", ("precursor.matrix.tsv", b"a\tb\n1\t2\n")),
    ]
    form = {"output": "apb2:hdf5", "software": "AlphaDIA"}
    job = test_client.post("/api/jobs", data=form, files=files).json()["id"]
    worker.join()

    request = json.loads((store.jobs / job / "request.json").read_text(encoding="utf-8"))
    assert request["data"] == "input/data/precursors"
    names = sorted(path.name for path in (store.jobs / job / request["data"]).iterdir())
    assert names == ["precursor.matrix.tsv", "precursors.tsv"]

    twice = [("data", ("lfq.tsv", b"x\n")), ("data", ("lfq.tsv", b"y\n"))]
    assert test_client.post("/api/jobs", data=form, files=twice).status_code == 400
    assert len(list(store.jobs.iterdir())) == 1, "a refused upload leaves no job behind"


def test_every_offered_output_is_described_with_https_links(options: Options) -> None:
    _, outputs = options
    described = about()

    assert {output.id for output in outputs} == set(described), "no stale or missing entries"
    for entry in described.values():
        assert entry["what"] and entry["open"] and entry["links"]
        assert entry["group"] in {"tool", "apb2"}
        links = entry["links"]
        assert isinstance(links, list)
        assert all(str(link["url"]).startswith("https://") for link in links)


def test_the_web_page_offers_only_the_targets_it_describes(monkeypatch: pytest.MonkeyPatch) -> None:
    """An installed plugin target without a UI description stays outside the offered set."""
    monkeypatch.setattr(Exporter, "targets", staticmethod(lambda: ("msmu", "toy")))
    offered = {output.id for output in outputs()}
    assert "apb-export:toy" not in offered
    assert "apb-export:msmu" in offered
