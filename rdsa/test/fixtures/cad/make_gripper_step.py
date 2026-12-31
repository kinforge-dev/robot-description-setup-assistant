"""Write gripper.step: an owned, synthetic STEP assembly for rdsa/test/test_step.py (#308).

Run with OpenCascade's Python bindings (pip install cadquery-ocp-novtk):

    python make_gripper_step.py gripper.step

Structure, in millimetres (the file's unit):

    tool (assembly)
      gripper (assembly), placed at (100, 20, 50), turned 90 deg about z
        palm   (part: box 60 x 40 x 20 from (0, 0, 0))   at (0, 0, 0)
        finger (part: box 10 x 8 x 30 from (2, 1, 0))    at (10, 5, 20)
        finger (the same part)                            at (50, 35, 20), turned 180 deg about z

The finger is defined once and placed twice. Its box does not start at its own origin, so a
placement applied twice, or a scale applied twice, moves its corners where a test sees it.
"""
from __future__ import annotations

import math
import sys

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_ColorSurf, XCAFDoc_DocumentTool


def placement(x: float, y: float, z: float, turn_z_deg: float = 0.0) -> TopLoc_Location:
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), math.radians(turn_z_deg))
    move = gp_Trsf()
    move.SetTranslation(gp_Vec(x, y, z))
    return TopLoc_Location(move.Multiplied(t))


def main(out: str) -> None:
    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def name(label, text: str) -> None:
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(text))

    palm = shapes.AddShape(BRepPrimAPI_MakeBox(60.0, 40.0, 20.0).Shape(), False)
    name(palm, "palm")
    colors.SetColor(palm, Quantity_Color(0.2, 0.2, 0.25, Quantity_TOC_RGB), XCAFDoc_ColorSurf)
    finger = shapes.AddShape(BRepPrimAPI_MakeBox(gp_Pnt(2, 1, 0), 10.0, 8.0, 30.0).Shape(), False)
    name(finger, "finger")
    colors.SetColor(finger, Quantity_Color(0.9, 0.5, 0.1, Quantity_TOC_RGB), XCAFDoc_ColorSurf)

    gripper = shapes.NewShape()
    name(gripper, "gripper")
    name(shapes.AddComponent(gripper, palm, placement(0, 0, 0)), "palm_1")
    name(shapes.AddComponent(gripper, finger, placement(10, 5, 20)), "finger_left")
    name(shapes.AddComponent(gripper, finger, placement(50, 35, 20, 180)), "finger_right")
    tool = shapes.NewShape()
    name(tool, "tool")
    name(shapes.AddComponent(tool, gripper, placement(100, 20, 50, 90)), "gripper_1")
    shapes.UpdateAssemblies()

    Interface_Static.SetCVal_s("write.step.unit", "MM")
    Interface_Static.SetCVal_s("write.step.schema", "AP214IS")
    # The header's time stamp is fixed below, so the file is the same each time it is written.
    writer = STEPCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    writer.Transfer(doc, STEPControl_AsIs)
    if writer.Write(out) != IFSelect_RetDone:
        raise SystemExit("writing failed")
    text = open(out, encoding="utf-8").read()
    import re
    text = re.sub(r"FILE_NAME\('[^']*','[^']*'", "FILE_NAME('gripper.step','2026-12-30T00:00:00'",
                  text, count=1)
    open(out, "w", encoding="utf-8").write(text)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "gripper.step")
