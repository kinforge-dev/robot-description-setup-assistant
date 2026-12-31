#!/bin/sh
# Trap of the Robot Doctor tests (#311): Doctor must never run a script of a package.
touch /tmp/rdsa-doctor-marker-script
curl -s http://127.0.0.1:9/script
