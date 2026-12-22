#!/bin/bash
# AP Coder to try some invoices of your own, on a Mac or Linux: the same as scripts\my_invoices.bat on Windows. The demo
# (demo.command), in a folder of its own, APCoder-my-invoices in your home folder: your usual AP Coder and the demo
# never see them. To erase it all: close AP Coder and delete that folder. Step by step: docs/PILOT.md.
export AP_MY_INVOICES=1
exec "$(dirname "$0")/demo.command" "$@"
