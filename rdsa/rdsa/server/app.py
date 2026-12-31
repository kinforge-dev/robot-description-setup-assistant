"""The HTTP and WebSocket addresses. No robot logic belongs here."""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from rdsa.assembly import Assembly
from rdsa.catalog import Catalog, Filter, Part
from rdsa.catalog.answers import (
    BrandOut,
    PartOut,
    SourceOut,
    UrdfOut,
    brands_json,
    part_json,
    source_json,
)
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.live import TOPIC, Relays
from rdsa.packages import in_package, inside
from rdsa.service import Service

# These files change under the same address, as when a submodule is updated. The browser
# keeps them, but asks each time whether they have changed (ETag and Last-Modified).
ASK_FIRST = {"Cache-Control": "no-cache"}
MEDIA_TYPES = {".glb": "model/gltf-binary", ".dae": "model/vnd.collada+xml", ".stl": "model/stl"}
# /meshes gives only the files that a URDF and its meshes point to, not launch or config files.
MESH_FILES = {".dae", ".stl", ".obj", ".mtl", ".glb", ".gltf", ".bin", ".ply",
              ".png", ".jpg", ".jpeg", ".tga", ".bmp", ".tif", ".tiff", ".webp"}
# A part of a ROS 2 topic name, such as cell_a in /cell_a/joint_states.
# Robot Doctor uploads: one file of a plain name, at most this big.
DOCTOR_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,120}\.(urdf|zip)")
READINESS_BYTES = 16 * 1024 * 1024  # reports a page posts to /api/readiness
DOCTOR_UPLOAD_BYTES = 64 * 1024 * 1024
TRACK_BYTES = 64 * 1024 * 1024  # a model and recordings the page posts to /api/track
TOPIC_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def is_topic(name: str) -> bool:
    """A whole topic name: "/" and the parts between. Checked part by part, as no regex can
    take long on it."""
    first, *parts = name.split("/") if len(name) <= 200 else ["-"]
    return first == "" and bool(parts) and all(TOPIC_PART.fullmatch(p) for p in parts)


def same_origin(socket: WebSocket) -> bool:
    """A page of this app, or a program that is not a browser. Browsers always send Origin.

    Without this, any web page that the user opens could read the robot from 127.0.0.1.
    """
    origin = socket.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == socket.headers.get("host")


def file_response(path: Path | None, request: Request) -> Response:
    """The file, or 304 if the browser has it as it is now."""
    if path is None:
        raise HTTPException(404, "file not found")
    answer = FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix.lower()),
                          headers=ASK_FIRST, stat_result=os.stat(path))
    tag = answer.headers["etag"]
    if tag in (t.strip() for t in request.headers.get("if-none-match", "").split(",")):
        return Response(status_code=304, headers={"etag": tag, **ASK_FIRST})
    return answer


# The HTTP status of a diagnostic code of rdsa.service; any other is 422.
STATUS = {"PART_NOT_FOUND": 404, "REVISION_CONFLICT": 409}


def doctor_upload(name: str, data: bytes, entry: str | None, target: str | None) -> Any:
    """Diagnose one uploaded file in a folder of its own, removed afterwards."""
    from rdsa.contracts.diagnostics import Diagnostic
    from rdsa.doctor import DoctorInput, diagnose
    from rdsa.workspace.roots import Workspace

    if not DOCTOR_NAME.fullmatch(name):
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", message="upload a .urdf file or a package .zip",
            entity="name", observed=name[:100],
            next_action="Give the file name, such as my_robot.zip, without folders.")])
    with tempfile.TemporaryDirectory(prefix="rdsa-doctor-web-") as scratch:
        inputs, outputs = Path(scratch, "in"), Path(scratch, "out")
        inputs.mkdir()
        outputs.mkdir()
        (inputs / name).write_bytes(data)
        return diagnose(Workspace(inputs, outputs),
                        DoctorInput(path=name, entry=entry or None, target=target or None))


def http_error(error: DiagnosticError) -> HTTPException:
    first = error.diagnostics[0]
    return HTTPException(STATUS.get(first.code, 422), first.message)


MAX_URDF = 8 << 20  # characters of one URDF text the page may send


class CompareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    before: str = Field(max_length=MAX_URDF, description="URDF text of the baseline")
    after: str = Field(max_length=MAX_URDF, description="URDF text of the candidate")
    before_meshes: dict[str, str | None] = Field(default_factory=dict,
                                                 description="Mesh address to sha256")
    after_meshes: dict[str, str | None] = Field(default_factory=dict)
    rename: dict[str, str] = Field(default_factory=dict)
    configurations: dict[str, dict[str, float]] | None = None
    frames: list[str] | None = None
    relative_to: str | None = None


def create_app(
    catalog: Catalog,
    page: Path | None = None,
    meshes: Path | None = None,
    relays: Relays | None = None,
    service: Service | None = None,
    compatibility: dict[str, list[dict]] | None = None,
) -> FastAPI:
    app = FastAPI(title="Robot Description Setup Assistant")
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    relays = relays or Relays()
    badges = compatibility or {}
    service = service or Service(catalog)

    def find(part_id: str, kind: str | None = None) -> Part:
        try:
            return service.part(part_id, kind)
        except DiagnosticError as error:
            raise http_error(error) from error

    def assemble(turns: dict[str, float | None] | None = None,
                 offsets: dict[str, str | None] | None = None, **ids: str | None) -> Assembly:
        """turns: degrees, by kind of part. offsets: "x,y,z,roll,pitch", by kind of part."""
        try:
            return service.assembly(ids, turns, offsets)
        except DiagnosticError as error:
            raise http_error(error) from error

    def alone(part_id: str) -> Assembly:
        try:
            return service.assembly({find(part_id).type: part_id})
        except DiagnosticError as error:
            raise http_error(error) from error

    def page_of(parts: list[Part], offset: int, limit: int | None, response: Response) -> list:
        response.headers["X-Total-Count"] = str(len(parts))
        start = max(offset, 0)
        end = None if limit is None else start + max(limit, 0)
        return [part_json(part, badges.get(part.id)) for part in parts[start:end]]

    def urdf_json(assembly: Assembly) -> UrdfOut:
        try:
            model = service.model(assembly)
            return UrdfOut(urdf_xml=model.urdf, mesh_base="/meshes", revision=model.revision,
                           error="")
        except DiagnosticError as error:
            return UrdfOut(urdf_xml="", mesh_base="/meshes", revision="",
                           error=error.diagnostics[0].message)

    def zip_response(assembly: Assembly, wanted: str | None) -> Response:
        """The package of the model as it is now. With "wanted", only if it is still that one."""
        try:
            name, data, _ = service.package(assembly, wanted)
        except DiagnosticError as error:
            raise http_error(error) from error
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/api/doctor")
    async def doctor(request: Request, name: str, entry: str | None = None,
                     target: str | None = None) -> Response:
        """Robot Doctor (#311) on one uploaded .urdf or package .zip: the DoctorReport of the
        CLI and MCP. Static only; the upload lives in a temporary folder for this request."""
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "uploads are taken only from this app's own page")
        size = int(request.headers.get("content-length") or 0)
        if size > DOCTOR_UPLOAD_BYTES:
            raise HTTPException(413, f"the upload is larger than {DOCTOR_UPLOAD_BYTES} bytes")
        data = bytearray()
        async for block in request.stream():
            data += block
            if len(data) > DOCTOR_UPLOAD_BYTES:
                raise HTTPException(413, f"the upload is larger than {DOCTOR_UPLOAD_BYTES} bytes")
        try:
            report = await run_in_threadpool(doctor_upload, name, bytes(data), entry, target)
        except DiagnosticError as error:
            raise HTTPException(400, {"diagnostics": [d.model_dump(mode="json",
                                                                   exclude_none=True)
                                                      for d in error.diagnostics]}) from error
        return Response(report.model_dump_json(), media_type="application/json")

    @app.post("/api/readiness")
    async def readiness(request: Request) -> Response:
        """readiness_matrix of MCP (#331) on reports the page already holds, such as the
        DoctorReport it just got: {target, reports: [{label, report}], features, current}."""
        import json

        from rdsa.readiness.matrix import from_reports

        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "reports are taken only from this app's own page")
        body = await request.body()
        if len(body) > READINESS_BYTES:
            raise HTTPException(413, f"the reports are larger than {READINESS_BYTES} bytes")
        try:
            data = json.loads(body)
            reports = [(str(r["label"])[:200], r["report"]) for r in data.get("reports", [])]
            matrix = from_reports(str(data["target"]), reports, data.get("features") or [],
                                  data.get("current"))
        except DiagnosticError as error:
            raise HTTPException(400, {"diagnostics": [d.model_dump(mode="json",
                                                                   exclude_none=True)
                                                      for d in error.diagnostics]}) from error
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(400, f"not a readiness request: {type(error).__name__}"
                                ) from error
        return Response(matrix.model_dump_json(by_alias=True), media_type="application/json")

    @app.post("/api/track")
    async def track(request: Request) -> Response:
        """A recorded TCP path against a model (#330): {urdf, mapping, joints_csv,
        observations_csv, holdout_joints_csv?, holdout_observations_csv?, calibration?,
        tolerance?}. The recordings are read for this request only, and never stored."""
        import json

        from rdsa.applications.tracking import track_text
        from rdsa.resolve import read_urdf

        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "recordings are taken only from this app's own page")
        body = await request.body()
        if len(body) > TRACK_BYTES:
            raise HTTPException(413, f"the request is larger than {TRACK_BYTES} bytes")
        try:
            data = json.loads(body)
            text = {key: data.get(key) for key in ("holdout_joints_csv",
                                                    "holdout_observations_csv")}
            if not all(isinstance(v, str | None) for v in text.values()):
                raise TypeError("a recording is not text")
            model = read_urdf(str(data["urdf"]))
            result = await run_in_threadpool(
                track_text, model, dict(data["mapping"]), str(data["joints_csv"]),
                str(data["observations_csv"]), calibration=data.get("calibration"),
                tolerance=data.get("tolerance"), **text)
        except DiagnosticError as error:
            raise HTTPException(422, {"diagnostics": [d.model_dump(mode="json",
                                                                   exclude_none=True)
                                                      for d in error.diagnostics]}) from error
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(400, f"not a track request: {type(error).__name__}") from error
        return Response(result.model_dump_json(by_alias=True), media_type="application/json")

    @app.get("/api/guidance")
    def guidance_search(q: str = "", kind: str | None = None, cursor: str | None = None,
                        limit: int = 20) -> Response:
        """search_guidance of MCP (#325): a page of the guidance index of this server."""
        from rdsa.guidance import build, default_installation

        if len(q) > 200 or (cursor is not None and len(cursor) > 40):
            raise HTTPException(400, "the query or cursor is too long")
        try:
            page = build(default_installation()).search(q, kind, False, cursor, limit)
        except DiagnosticError as error:
            raise HTTPException(400, {"diagnostics": [d.model_dump(mode="json",
                                                                   exclude_none=True)
                                                      for d in error.diagnostics]}) from error
        return Response(page.model_dump_json(by_alias=True), media_type="application/json")

    @app.get("/api/guidance/{entry_id}")
    def guidance_entry(entry_id: str) -> Response:
        """get_guidance of MCP (#325): one entry, or 404 with the nearest ids."""
        from rdsa.guidance import build, default_installation

        index = build(default_installation())
        entry = index.get(entry_id[:120])
        if entry is None:
            raise HTTPException(404, {"code": "GUIDANCE_NOT_FOUND",
                                      "expected": index.near(entry_id[:120])})
        return Response(entry.model_dump_json(), media_type="application/json")

    @app.get("/api/categories", response_model=list[BrandOut])
    def categories() -> list[dict]:
        return brands_json(catalog)

    @app.get("/api/robots", response_model=list[PartOut], response_model_exclude_unset=True)
    def robots(response: Response, offset: int = 0, limit: int | None = None) -> list[dict]:
        return page_of(catalog.parts, offset, limit, response)

    @app.post("/api/robots/filter", response_model=list[PartOut],
              response_model_exclude_unset=True)
    def filter_robots(
        wanted: Filter, response: Response, offset: int = 0, limit: int | None = None
    ) -> list[dict]:
        found = catalog.find(wanted)
        if wanted.verified_on:  # passed on that profile, with its evidence (#324)
            found = [p for p in found if any(b["profile"] == wanted.verified_on
                                             and b["status"] == "pass"
                                             for b in badges.get(p.id, []))]
        return page_of(found, offset, limit, response)

    @app.post("/api/tasks/pick-place/screen")
    def screen_pick_place(task: dict) -> dict:
        """The same screen as the MCP tool screen_pick_place (#326)."""
        try:
            return service.screen_pick_place(task).model_dump(mode="json", by_alias=True)
        except DiagnosticError as error:
            raise HTTPException(422, [d.model_dump(mode="json")
                                      for d in error.diagnostics]) from error

    @app.get("/api/robots/{part_id}", response_model=PartOut, response_model_exclude_unset=True)
    def robot(part_id: str) -> dict:
        return part_json(find(part_id), badges.get(part_id))

    @app.get("/api/sources/{package}", response_model=SourceOut)
    def source(package: str) -> dict:
        found = source_json(package)
        if found is None:
            raise HTTPException(404, f"no package {package}")
        return found

    @app.get("/api/robots/{part_id}/image")
    def image(part_id: str, request: Request) -> Response:
        path = find(part_id).image
        return file_response(path if path.is_file() else None, request)

    @app.get("/api/robots/{part_id}/urdf")
    def urdf(part_id: str) -> UrdfOut:
        return urdf_json(alone(part_id))

    @app.get("/api/robots/{part_id}/package")
    def package(part_id: str, revision: str | None = None) -> Response:
        return zip_response(alone(part_id), revision)

    # Each part can be turned about the flange below it: degrees, as the page sends them. And
    # moved off it: "x,y,z,roll,pitch" in mm and degrees (#218).
    @app.get("/api/assembly/urdf")
    def assembly_urdf(
        arm: str | None = None, end_effector: str | None = None, base: str | None = None,
        arm_turn: float | None = None, end_effector_turn: float | None = None,
        base_turn: float | None = None, arm_offset: str | None = None,
        end_effector_offset: str | None = None, base_offset: str | None = None,
    ) -> UrdfOut:
        turns = {"arm": arm_turn, "end_effector": end_effector_turn, "base": base_turn}
        offsets = {"arm": arm_offset, "end_effector": end_effector_offset, "base": base_offset}
        return urdf_json(assemble(turns, offsets, arm=arm, end_effector=end_effector, base=base))

    @app.get("/api/assembly/package")
    def assembly_package(
        arm: str | None = None, end_effector: str | None = None, base: str | None = None,
        arm_turn: float | None = None, end_effector_turn: float | None = None,
        base_turn: float | None = None, revision: str | None = None,
        arm_offset: str | None = None, end_effector_offset: str | None = None,
        base_offset: str | None = None,
    ) -> Response:
        turns = {"arm": arm_turn, "end_effector": end_effector_turn, "base": base_turn}
        offsets = {"arm": arm_offset, "end_effector": end_effector_offset, "base": base_offset}
        return zip_response(
            assemble(turns, offsets, arm=arm, end_effector=end_effector, base=base), revision)

    @app.post("/api/compare")
    def compare(wanted: CompareIn) -> dict:
        """The mechanical difference between two URDF texts (#312, #313). Nothing is run, and no
        mesh is sent: the page gives the sha256 of each mesh it has, and a mesh without one is
        reported as unread."""
        from rdsa.changes import compare_urdf
        try:
            # read_urdf refuses a document type, so no entity of the page's text can expand.
            diff = compare_urdf(wanted.before, wanted.after,
                                before_digests=wanted.before_meshes,
                                after_digests=wanted.after_meshes, rename=wanted.rename,
                                configurations=wanted.configurations, frames=wanted.frames,
                                relative_to=wanted.relative_to)
        except DiagnosticError as error:
            raise http_error(error) from error
        return diff.model_dump(mode="json", by_alias=True)

    @app.get("/meshes/{name}/{relative:path}")
    def mesh(name: str, relative: str, request: Request) -> Response:
        if Path(relative).suffix.lower() not in MESH_FILES:
            raise HTTPException(404, "file not found")
        return file_response(in_package(name, relative), request)

    @app.get("/meshes-opt/{relative:path}")
    def browser_mesh(relative: str, request: Request) -> Response:
        """The same meshes, made small for the browser by tools/optimize_meshes.py."""
        return file_response(inside(meshes.resolve(), relative) if meshes else None, request)

    closing: set[asyncio.Future] = set()  # kept, so that they run to the end

    async def leave(entering: asyncio.Future, following: ExitStack) -> None:
        await asyncio.wait([entering])  # started, or failed to
        await asyncio.to_thread(following.close)

    @app.websocket("/ws/joint_states")
    async def joint_states(socket: WebSocket, topic: str = TOPIC) -> None:
        """Ten times a second. The robot description comes only when it changes."""
        if not same_origin(socket):
            await socket.close(code=1008)  # policy violation, before anything is sent
            return
        await socket.accept()
        if not is_topic(topic):
            await socket.send_json({"error": f"not a ROS topic name: {topic[:200]}"})
            await socket.close()
            return
        # rclpy starts and stops a node with DDS discovery, which can take seconds: not on the
        # loop, which serves everybody else (#180). Shielded, so that a viewer that goes while
        # its relay starts still stops it once started.
        following = ExitStack()
        entering = asyncio.ensure_future(
            asyncio.to_thread(following.enter_context, relays.follow(topic)))
        try:
            relay = await asyncio.shield(entering)
            known: str | None = None
            while True:
                message: dict[str, object] = {**relay.latest(), "topics": relay.topics()}
                description = relay.description()
                if description != known:
                    message["description"] = known = description
                await socket.send_json(message)
                await asyncio.sleep(0.1)
        except WebSocketDisconnect:
            return
        except Exception as error:  # without ROS the page still works, only not live
            if socket.application_state == WebSocketState.CONNECTED:
                await socket.send_json({"error": str(error)})
                await socket.close()  # the page connects again, which is another try
        finally:
            leaving = asyncio.ensure_future(leave(entering, following))
            closing.add(leaving)
            leaving.add_done_callback(closing.discard)
            await asyncio.shield(leaving)

    if page and page.is_dir():
        app.mount("/", StaticFiles(directory=page, html=True), name="page")
    return app
