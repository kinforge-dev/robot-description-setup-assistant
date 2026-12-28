"""The HTTP and WebSocket addresses. No robot logic belongs here."""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from rdsa.assembly import Assembly, AssemblyError
from rdsa.catalog import Catalog, Filter, Part
from rdsa.export import package_name, package_zip
from rdsa.live import JointStateRelay

from .files import in_package, inside

ONE_DAY = {"Cache-Control": "public, max-age=86400"}
MEDIA_TYPES = {".glb": "model/gltf-binary", ".dae": "model/vnd.collada+xml", ".stl": "model/stl"}


def part_json(part: Part) -> dict:
    specs = part.specifications
    return {
        "id": part.id,
        "type": part.type,
        "display_name": part.name,
        "description": part.description,
        "category": part.brand,
        "specifications": {
            "degrees_of_freedom": specs.axes,
            "payload_kg": specs.payload_kg,
            "reach_mm": specs.reach_mm,
            "weight_kg": specs.weight_kg,
            "repeatability_mm": specs.repeatability_mm,
            "collaborative": specs.collaborative,
        },
    }


def file_response(path: Path | None) -> FileResponse:
    if path is None:
        raise HTTPException(404, "file not found")
    return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix.lower()), headers=ONE_DAY)


def create_app(
    catalog: Catalog,
    page: Path | None = None,
    meshes: Path | None = None,
    relay: JointStateRelay | None = None,
) -> FastAPI:
    app = FastAPI(title="Robot Description Setup Assistant")
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    relay = relay or JointStateRelay()

    def find(part_id: str, kind: str | None = None) -> Part:
        part = catalog.get(part_id)
        if part is None or kind not in (None, part.type):
            raise HTTPException(404, f"unknown {kind or 'robot'}: {part_id}")
        return part

    def assemble(**ids: str | None) -> Assembly:
        parts = [find(part_id, kind) for kind, part_id in ids.items() if part_id]
        try:
            return Assembly.of(*parts)
        except AssemblyError as error:
            raise HTTPException(422, str(error)) from error

    def page_of(parts: list[Part], offset: int, limit: int | None, response: Response) -> list:
        response.headers["X-Total-Count"] = str(len(parts))
        start = max(offset, 0)
        end = None if limit is None else start + max(limit, 0)
        return [part_json(part) for part in parts[start:end]]

    def urdf_json(assembly: Assembly) -> dict:
        try:
            return {"urdf_xml": assembly.urdf(), "mesh_base": "/meshes", "error": ""}
        except AssemblyError as error:
            return {"urdf_xml": "", "mesh_base": "/meshes", "error": str(error)}

    def zip_response(assembly: Assembly) -> Response:
        try:
            assembly.urdf()  # the files may have changed since the preview, if there was one
        except AssemblyError as error:
            raise HTTPException(422, f"no package of a broken model: {error}") from error
        name = f"{package_name(assembly)}.zip"
        return Response(package_zip(assembly), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/categories")
    def categories() -> list[dict]:
        types = {brand.id: set() for brand in catalog.brands}
        for part in catalog.parts:
            types[part.brand].add(part.type)
        return [{"id": brand.id, "display_name": brand.name, "website": brand.website,
                 "types": sorted(types[brand.id])} for brand in catalog.brands]

    @app.get("/api/robots")
    def robots(response: Response, offset: int = 0, limit: int | None = None) -> list[dict]:
        return page_of(catalog.parts, offset, limit, response)

    @app.post("/api/robots/filter")
    def filter_robots(
        wanted: Filter, response: Response, offset: int = 0, limit: int | None = None
    ) -> list[dict]:
        return page_of(catalog.find(wanted), offset, limit, response)

    @app.get("/api/robots/{part_id}")
    def robot(part_id: str) -> dict:
        return part_json(find(part_id))

    @app.get("/api/robots/{part_id}/image")
    def image(part_id: str) -> FileResponse:
        path = find(part_id).image
        return file_response(path if path.is_file() else None)

    @app.get("/api/robots/{part_id}/urdf")
    def urdf(part_id: str) -> dict:
        return urdf_json(Assembly.of(find(part_id)))

    @app.get("/api/robots/{part_id}/package")
    def package(part_id: str) -> Response:
        return zip_response(Assembly.of(find(part_id)))

    @app.get("/api/assembly/urdf")
    def assembly_urdf(
        arm: str | None = None, end_effector: str | None = None, base: str | None = None
    ) -> dict:
        return urdf_json(assemble(arm=arm, end_effector=end_effector, base=base))

    @app.get("/api/assembly/package")
    def assembly_package(
        arm: str | None = None, end_effector: str | None = None, base: str | None = None
    ) -> Response:
        return zip_response(assemble(arm=arm, end_effector=end_effector, base=base))

    @app.get("/meshes/{name}/{relative:path}")
    def mesh(name: str, relative: str) -> FileResponse:
        return file_response(in_package(name, relative))

    @app.get("/meshes-opt/{relative:path}")
    def browser_mesh(relative: str) -> FileResponse:
        """The same meshes, made small for the browser by tools/optimize_meshes.py."""
        return file_response(inside(meshes.resolve(), relative) if meshes else None)

    @app.websocket("/ws/joint_states")
    async def joint_states(socket: WebSocket) -> None:
        await socket.accept()
        try:
            try:
                relay.start()
            except Exception as error:  # without ROS the page still works, only not live
                await socket.send_json({"error": str(error)})
                await socket.close()  # the page connects again, which is another try
                return
            while True:
                await socket.send_json(relay.latest())
                await asyncio.sleep(0.1)
        except WebSocketDisconnect:
            return

    if page and page.is_dir():
        app.mount("/", StaticFiles(directory=page, html=True), name="page")
    return app
