"""The REST server: stores uploads, queues jobs, serves the files jobs write.

No route computes an answer. ``POST /api/jobs`` writes the upload and a queued status; one
worker thread runs each job as its own process; every ``GET`` serves a file from disk.
"""

from __future__ import annotations

import contextlib
import queue
import subprocess
import sys
import threading
from collections.abc import AsyncGenerator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, BinaryIO

import psutil
from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from apb_export_ui.web.examples import Example
from apb_export_ui.web.store import (
    TERMINAL,
    Job,
    JobStore,
    Output,
    Request,
    Status,
    safe_name,
    write_json,
)

STATIC = Path(__file__).parent / "static"
_JOB_FILES = frozenset({"status.json", "qc.json", "job.log"})
_CHUNK = 1 << 20
# The page's one-line summary of a job, kept with it.
_DESCRIPTION_LENGTH = 500
# How often expired jobs are deleted besides on each submission.
SWEEP_SECONDS = 600.0


def _first(saved: dict[str, list[str]], field: str) -> str | None:
    """A single-file field's saved path; None when it was not sent."""
    paths = saved.get(field)
    return paths[0] if paths else None


def kill_tree(pid: int) -> None:
    """Kill a job process and every process it started; Windows has no process groups."""
    root = psutil.Process(pid)
    for process in [*root.children(recursive=True), root]:
        with contextlib.suppress(psutil.NoSuchProcess):
            process.kill()


def fail(job: Job, message: str) -> None:
    status = job.status()
    status.state, status.error = "failed", message
    job.write_status(status)


class Worker:
    """One thread running queued jobs one at a time, each in its own process group."""

    __slots__ = ("_queue", "_thread", "running", "store", "timeout_seconds")

    def __init__(self, store: JobStore, timeout_seconds: float) -> None:
        self.store = store
        self.timeout_seconds = timeout_seconds
        self.running: str | None = None
        self._queue: queue.Queue[Job] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="apb-export-web-jobs", daemon=True)
        self._thread.start()

    def submit(self, job: Job) -> None:
        self._queue.put(job)

    def join(self) -> None:
        """Wait until every submitted job has finished."""
        self._queue.join()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            self.running = job.id
            try:
                self.run(job)
            finally:
                self.running = None
                self._queue.task_done()

    def run(self, job: Job) -> None:
        with job.log_path.open("a", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "apb_export_ui.web.job", str(job.root)],
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                code = process.wait(timeout=self.timeout_seconds)
            except subprocess.TimeoutExpired:
                kill_tree(process.pid)
                process.wait()
                fail(job, f"timed out after {self.timeout_seconds:.0f} s")
                return
        if job.status().state not in TERMINAL:
            fail(job, f"the job process exited with code {code} before it finished")


def _save(upload: UploadFile, target: Path, budget: int) -> int:
    """Copy an upload to disk and return the bytes written; stop past ``budget``."""
    written = 0
    source: BinaryIO = upload.file
    with target.open("wb") as sink:
        while chunk := source.read(_CHUNK):
            written += len(chunk)
            if written > budget:
                raise HTTPException(413, "the upload exceeds this server's limit")
            sink.write(chunk)
    return written


class Api:
    """The route handlers, bound to one store, worker and offer."""

    __slots__ = ("examples", "max_upload_bytes", "offered", "software", "store", "worker")

    def __init__(
        self,
        store: JobStore,
        worker: Worker,
        outputs: list[Output],
        software: list[str],
        max_upload_bytes: int,
        examples: list[Example],
    ) -> None:
        self.store = store
        self.worker = worker
        self.offered = {output.id: output for output in outputs}
        self.software = software
        self.max_upload_bytes = max_upload_bytes
        self.examples = {example.id: example for example in examples}

    def _job(self, job_id: str) -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise HTTPException(404, "no such job")
        return job

    def options(self) -> FileResponse:
        return FileResponse(self.store.options_path, headers={"Cache-Control": "no-store"})

    def _chosen(self, output: str, software: str, has_params: bool) -> Output:
        chosen = self.offered.get(output)
        if chosen is None:
            raise HTTPException(400, f"unknown output {output!r}")
        if software and software not in self.software:
            raise HTTPException(400, f"unknown software {software!r}")
        if not has_params and not software:
            raise HTTPException(400, "choose the software or upload its parameter file")
        return chosen

    def _save_all(self, job: Job, uploads: dict[str, list[UploadFile]]) -> dict[str, list[str]]:
        """Each field's uploads under their own names, within the size limit.

        Several result files go into one folder named after the first, which the
        converter reads as one vendor result; several parameter files stay separate files.
        """
        budget = self.max_upload_bytes
        saved: dict[str, list[str]] = {}
        for field, files in uploads.items():
            if not files:
                continue
            names = [safe_name(upload.filename, field) for upload in files]
            if len(set(names)) != len(names):
                raise HTTPException(400, f"two {field} files share a name: {sorted(names)}")
            folder = job.inputs / field
            joined = field == "data" and len(files) > 1
            if joined:
                folder = folder / Path(names[0]).stem
            folder.mkdir(parents=True)
            for upload, name in zip(files, names, strict=True):
                budget -= _save(upload, folder / name, budget)
            targets = [folder] if joined else [folder / name for name in names]
            saved[field] = [str(target.relative_to(job.root)) for target in targets]
        return saved

    def _example(self, example_id: str) -> Example:
        example = self.examples.get(example_id)
        if example is None:
            raise HTTPException(404, "no such example")
        return example

    def examples_file(self) -> FileResponse:
        return FileResponse(self.store.examples_path, headers={"Cache-Control": "no-store"})

    def example_file(self, example_id: str, name: str) -> FileResponse:
        path = self._example(example_id).files().get(name)
        if path is None:
            raise HTTPException(404, "no such file")
        return FileResponse(path, filename=name)

    def example_head(self, example_id: str, name: str) -> FileResponse:
        """The head of an example file, written at startup."""
        if name not in self._example(example_id).files():
            raise HTTPException(404, "no such file")
        path = self.store.previews / example_id / f"{name}.json"
        if not path.is_file():
            raise HTTPException(404, "no preview of this file")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    def _link_example(self, job: Job, example: Example, fields: set[str]) -> dict[str, list[str]]:
        """The chosen example files, linked into the job under the names the tool wrote."""
        linked = example.link(job.inputs, fields)
        return {
            field: [str(path.relative_to(job.root)) for path in paths]
            for field, paths in linked.items()
        }

    def _inputs(
        self,
        job: Job,
        example: str,
        fields: set[str],
        uploads: dict[str, list[UploadFile]],
    ) -> dict[str, list[str]]:
        if example:
            return self._link_example(job, self._example(example), fields)
        return self._save_all(job, uploads)

    def _example_fields(self, example: Example, example_files: str) -> set[str]:
        """Which of the example's files to use: the result, parameters, annotation and FASTA."""
        fields = {field for field in example_files.split(",") if field} or {
            "data",
            "params",
            "annotation",
        }
        held = {"data"} | {
            field
            for field, present in (
                ("params", bool(example.params)),
                ("annotation", example.annotation is not None),
                ("fasta", example.fasta is not None),
            )
            if present
        }
        if "data" not in fields or not fields <= {"data", "params", "annotation", "fasta"}:
            raise HTTPException(400, "example files are data, params, annotation and fasta")
        if not fields <= held:
            raise HTTPException(400, f"this example has no {sorted(fields - held)}")
        return fields

    def submit(
        self,
        output: Annotated[str, Form()],
        data: list[UploadFile] | None = None,
        example: Annotated[str, Form()] = "",
        example_files: Annotated[str, Form()] = "",
        software: Annotated[str, Form()] = "",
        params: list[UploadFile] | None = None,
        annotation: UploadFile | None = None,
        fasta: UploadFile | None = None,
        description: Annotated[str, Form(max_length=_DESCRIPTION_LENGTH)] = "",
    ) -> dict[str, str]:
        uploads = {
            "data": data or [],
            "params": params or [],
            "annotation": [] if annotation is None else [annotation],
            "fasta": [] if fasta is None else [fasta],
        }
        fields: set[str] = set()
        if example:
            if any(uploads.values()):
                raise HTTPException(400, "an example brings its own files; upload none")
            chosen_example = self._example(example)
            fields = self._example_fields(chosen_example, example_files)
            # Read alone, a result names its own producer; with parameters, their software.
            named = (
                chosen_example.software if "params" in fields else chosen_example.result_software
            )
            software = named if named in self.software else ""
            has_params = "params" in fields
        elif not data:
            raise HTTPException(400, "upload a vendor result or choose an example")
        else:
            has_params = bool(params)
        chosen = self._chosen(output, software, has_params)
        if (fasta is not None or "fasta" in fields) and not chosen.fasta:
            raise HTTPException(400, f"{chosen.label} takes no FASTA")
        self.store.expire()
        job = self.store.create()
        try:
            saved = self._inputs(job, example, fields, uploads)
        except HTTPException:
            self.store.remove(job)
            raise
        request = Request(
            data=saved["data"][0],
            output=chosen,
            params=tuple(saved.get("params", [])),
            annotation=_first(saved, "annotation"),
            software=software or None,
            fasta=_first(saved, "fasta"),
        )
        write_json(job.request_path, asdict(request))
        job.write_status(Status(id=job.id, state="queued", description=description or None))
        self.worker.submit(job)
        return {"id": job.id}

    def download(self, job_id: str, name: str) -> FileResponse:
        path = self._job(job_id).download(name)
        if path is None or not path.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(path, filename=name)

    def report(self, job_id: str) -> FileResponse:
        """Open only a completed job's packaged HTML report, the one HTML file it lists,
        without forcing a download."""
        job = self._job(job_id)
        status = job.status()
        pages = [item.name for item in status.files if item.name.endswith(".html")]
        path = job.download(pages[0]) if pages else None
        if status.state != "done" or path is None or not path.is_file():
            raise HTTPException(404, "no report for this job")
        return FileResponse(
            path,
            media_type="text/html",
            filename=path.name,
            content_disposition_type="inline",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    def job_file(self, job_id: str, name: str) -> FileResponse:
        path = self._job(job_id).root / name
        if name not in _JOB_FILES or not path.is_file():
            raise HTTPException(404, "no such file")
        # The log opens as text in the browser rather than downloading.
        media_type = "text/plain; charset=utf-8" if name == "job.log" else None
        return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})

    def remove(self, job_id: str) -> dict[str, str]:
        job = self._job(job_id)
        if self.worker.running == job.id or job.status().state == "queued":
            raise HTTPException(409, "the job has not finished")
        self.store.remove(job)
        return {"id": job_id}


def sweep(store: JobStore, interval_seconds: float, stop: threading.Event) -> None:
    """Delete expired jobs every ``interval_seconds`` until ``stop`` is set, so a job is
    deleted on time even when nobody submits another."""
    while not stop.wait(interval_seconds):
        store.expire()


def create_app(
    store: JobStore,
    worker: Worker,
    outputs: list[Output],
    software: list[str],
    max_upload_bytes: int,
    examples: list[Example] | None = None,
    static: Path = STATIC,
    sweep_seconds: float = SWEEP_SECONDS,
) -> FastAPI:
    """The API routes, then the built page at ``/``; while the app runs, expired jobs are
    deleted every ``sweep_seconds``."""
    api = Api(store, worker, outputs, software, max_upload_bytes, examples or [])

    @contextlib.asynccontextmanager
    async def sweeping(_: FastAPI) -> AsyncGenerator[None]:
        stop = threading.Event()
        thread = threading.Thread(
            target=sweep, args=(store, sweep_seconds, stop), name="apb-export-web-expiry"
        )
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()

    app = FastAPI(title="apb-export-web", docs_url=None, redoc_url=None, lifespan=sweeping)
    app.add_api_route("/api/options.json", api.options, methods=["GET"])
    app.add_api_route("/api/examples.json", api.examples_file, methods=["GET"])
    app.add_api_route("/api/examples/{example_id}/{name}", api.example_file, methods=["GET"])
    app.add_api_route("/api/examples/{example_id}/head/{name}", api.example_head, methods=["GET"])
    app.add_api_route("/api/jobs", api.submit, methods=["POST"])
    app.add_api_route("/api/jobs/{job_id}/files/{name}", api.download, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/report", api.report, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/{name}", api.job_file, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}", api.remove, methods=["DELETE"])

    def page() -> FileResponse:
        # Revalidated on every load: a rebuild replaces the hashed scripts it names.
        return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})

    app.add_api_route("/", page, methods=["GET"])
    app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")
    return app
