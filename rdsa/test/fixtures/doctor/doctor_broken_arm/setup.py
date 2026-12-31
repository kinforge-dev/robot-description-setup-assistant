# Trap of the Robot Doctor tests (#311): Doctor must never run Python of a package.
import pathlib

pathlib.Path("/tmp/rdsa-doctor-marker-setup").touch()
