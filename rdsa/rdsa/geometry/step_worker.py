"""The CAD reader's own process (#308, #310). Imports only the standard library and OCP.

Run by rdsa.geometry.step as ``python -I step_worker.py <request.json>``: -I keeps this folder,
the user's site and PYTHON* variables off the path. It reads one STEP or IGES file, writes one JSON
result next to the request, and nothing else. The parent bounds its time and memory and kills it
on cancellation; nothing here opens a network connection or another file than the one named.

Output, all lengths in metres (OpenCascade converts from the file's unit once, on reading):
- definitions: one per reusable shape (a part or a subassembly), keyed by its XCAF label entry,
  with name, colour, box and, for a part, its display triangles in its own frame;
- occurrences: the tree of placements, each with the definition it places and its 4x4 transform
  in its parent, so that one finger placed twice is two occurrences of one definition;
- for each part, its topology: solids, shells, open shells and faces, so that an open IGES
  surface is never taken for a solid;
- for each part, its analytic cylinders (axis, radius, extent, whether the face looks at its
  axis) and planes (outward normal, centre, area), in its own frame, for #309's axis evidence.
"""
from __future__ import annotations

import json
import sys
from typing import Any


def _matrix(location) -> list[list[float]]:  # type: ignore[no-untyped-def]
    t = location.Transformation()
    return [[t.Value(r, c) for c in range(1, 5)] for r in range(1, 4)] + [[0.0, 0.0, 0.0, 1.0]]


def main(request_path: str) -> int:
    """Read the request's file; with ``--probe``, only make the imports a read makes and exit 0,
    so rdsa.geometry.formats.reader_state can tell a reader that runs from one that is
    installed but cannot (#459)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESCAFControl import IGESCAFControl_Reader
    from OCP.OCP.collections import Sequence_TCollection_AsciiString, Sequence_TDF_Label
    from OCP.Quantity import Quantity_Color
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_Tool
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.XCAFDoc import XCAFDoc_ColorSurf, XCAFDoc_ColorTool, XCAFDoc_DocumentTool

    if request_path == "--probe":
        return 0
    request = json.loads(open(request_path, encoding="utf-8").read())

    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 1.0)  # metres: the reader scales the file once
    iges = request.get("format") == "iges"
    reader = IGESCAFControl_Reader() if iges else STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    status = reader.ReadFile(request["path"])
    result: dict = {"status": "read", "definitions": {}, "occurrences": []}
    if status != IFSelect_RetDone:
        result["status"] = "unreadable"
        open(request["out"], "w", encoding="utf-8").write(json.dumps(result))
        return 0
    if not iges:  # IGES states its unit in the global section, which the parent reads
        lengths, angles, solids = (Sequence_TCollection_AsciiString() for _ in range(3))
        reader.Reader().FileUnits(lengths, angles, solids)
        result["file_units"] = sorted({u.ToCString() for u in lengths})
    if not reader.Transfer(doc):
        result["status"] = "unreadable"
        open(request["out"], "w", encoding="utf-8").write(json.dumps(result))
        return 0
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    linear, angular = request["linear_m"], request["angular_rad"]

    def entry(label) -> str:  # type: ignore[no-untyped-def]
        text = TCollection_AsciiString()
        TDF_Tool.Entry_s(label, text)
        return text.ToCString()

    def name(label) -> str:  # type: ignore[no-untyped-def]
        attribute = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attribute):
            return attribute.Get().ToExtString()
        return ""

    def colour(label) -> list[float] | None:  # type: ignore[no-untyped-def]
        found = Quantity_Color()
        if XCAFDoc_ColorTool.GetColor_s(label, XCAFDoc_ColorSurf, found):
            return [round(found.Red(), 6), round(found.Green(), 6), round(found.Blue(), 6)]
        return None

    def tessellate(shape) -> dict:  # type: ignore[no-untyped-def]
        BRepMesh_IncrementalMesh(shape, linear, False, angular, False)
        points: list[list[float]] = []
        triangles: list[list[int]] = []
        explorer = TopExp_Explorer(shape, TopAbs_FACE)
        while explorer.More():
            face = TopoDS.Face(explorer.Current())
            where = TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face, where)
            if mesh is not None:
                t = where.Transformation()
                base = len(points)
                for i in range(1, mesh.NbNodes() + 1):
                    p = mesh.Node(i).Transformed(t)
                    points.append([p.X(), p.Y(), p.Z()])
                flip = face.Orientation() == TopAbs_REVERSED
                for i in range(1, mesh.NbTriangles() + 1):
                    a, b, c = mesh.Triangle(i).Get()
                    tri = [base + a - 1, base + c - 1, base + b - 1] if flip else \
                        [base + a - 1, base + b - 1, base + c - 1]
                    triangles.append(tri)
            explorer.Next()
        return {"points": points, "triangles": triangles}

    def topology(shape) -> dict[str, int]:  # type: ignore[no-untyped-def]
        def count(kind) -> list:  # type: ignore[no-untyped-def]
            found, explorer = [], TopExp_Explorer(shape, kind)
            while explorer.More():
                found.append(explorer.Current())
                explorer.Next()
            return found
        shells = count(TopAbs_SHELL)
        return {"solids": len(count(TopAbs_SOLID)), "shells": len(shells),
                "open_shells": sum(1 for s in shells if not BRep_Tool.IsClosed_s(s)),
                "faces": len(count(TopAbs_FACE))}

    def features(shape) -> list[dict[str, Any]]:  # type: ignore[no-untyped-def]
        found = []
        explorer = TopExp_Explorer(shape, TopAbs_FACE)
        n = 0
        while explorer.More():
            face = TopoDS.Face(explorer.Current())
            surface = BRepAdaptor_Surface(face, True)
            kind = surface.GetType()
            reversed_ = face.Orientation() == TopAbs_REVERSED
            props = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, props)
            if kind == GeomAbs_Cylinder:
                cylinder = surface.Cylinder()
                axis = cylinder.Axis()
                at, d = axis.Location(), axis.Direction()
                found.append({"face": n, "kind": "cylinder", "origin": [at.X(), at.Y(), at.Z()],
                              "direction": [d.X(), d.Y(), d.Z()], "radius": cylinder.Radius(),
                              "bore": reversed_ == cylinder.Direct(),
                              "extent": [surface.FirstVParameter(), surface.LastVParameter()],
                              "arc": surface.LastUParameter() - surface.FirstUParameter(),
                              "area": props.Mass()})
            elif kind == GeomAbs_Plane:
                d = surface.Plane().Axis().Direction()
                sign = -1.0 if reversed_ else 1.0
                c = props.CentreOfMass()
                found.append({"face": n, "kind": "plane", "origin": [c.X(), c.Y(), c.Z()],
                              "direction": [sign * d.X(), sign * d.Y(), sign * d.Z()],
                              "area": props.Mass()})
            n += 1
            explorer.Next()
        return found

    def box(shape) -> list[list[float]] | None:  # type: ignore[no-untyped-def]
        found = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape, found, False, False)
        if found.IsVoid():
            return None
        low, high = found.CornerMin(), found.CornerMax()
        return [[low.X(), low.Y(), low.Z()], [high.X(), high.Y(), high.Z()]]

    def define(label) -> str:  # type: ignore[no-untyped-def]
        key = entry(label)
        if key in result["definitions"]:
            return key
        shape = shapes.GetShape_s(label)
        assembly = shapes.IsAssembly_s(label)
        item: dict[str, Any] = {"name": name(label), "kind": "assembly" if assembly else "part",
                "colour": colour(label), "box_m": box(shape)}
        result["definitions"][key] = item
        if assembly:
            item["children"] = []
            children = Sequence_TDF_Label()
            shapes.GetComponents_s(label, children, False)
            for child in children:
                target = TDF_Label()
                shapes.GetReferredShape_s(child, target)
                item["children"].append({
                    "name": name(child), "entry": entry(child), "definition": define(target),
                    "matrix": _matrix(shapes.GetLocation_s(child))})
        else:
            item["mesh"] = tessellate(shape)
            item["topology"] = topology(shape)
            item["features"] = features(shape)
        return key

    roots = Sequence_TDF_Label()
    shapes.GetFreeShapes(roots)
    for label in roots:
        result["occurrences"].append({"name": name(label), "entry": entry(label),
                                      "definition": define(label),
                                      "matrix": _matrix(shapes.GetLocation_s(label))})
    import OCP
    result["kernel"] = f"OCP {getattr(OCP, '__version__', 'unknown')} (OpenCASCADE)"
    open(request["out"], "w", encoding="utf-8").write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
