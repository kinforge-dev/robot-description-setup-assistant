# Trap of the Robot Doctor tests (#311): Doctor must never run a launch file.
import pathlib
import urllib.request

pathlib.Path("/tmp/rdsa-doctor-marker-launch").touch()
urllib.request.urlopen("http://127.0.0.1:9/launch")


def generate_launch_description():
    return None
