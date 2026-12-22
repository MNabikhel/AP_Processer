#!/bin/bash
# AP Coder for a demo, on a Mac or Linux: the same as scripts\demo.bat on Windows. The same AP Coder as
# APProcessor.command, with a data folder of its own (APCoder-demo in your home folder) that opens ready to give and
# never mixes with your own invoices, approvals and settings. Close the usual AP Coder window first (one AP Coder runs
# at a time). "Start the demo again", at the foot of the menu, puts it back to its beginning. The run sheet:
# docs/DEMO_RUN_SHEET.md.
export AP_PRIVATE_DIR="$HOME/APCoder-demo"
# scripts/my_invoices.command: the same, in another folder, to try invoices of your own.
if [ "$AP_MY_INVOICES" = "1" ]; then export AP_PRIVATE_DIR="$HOME/APCoder-my-invoices"; fi
# A demo: it never cleans up your own AP Coder folder or moves its desktop shortcut (B-1510).
export AP_DEMO=1
# The per-user settings (your name, the installs) as a copy for the demo, kept beside the real file (B-1505).
notes="$HOME/.ap_coder"
if [ ! -e "$notes/demo_settings.json" ] && [ -e "$notes/settings.json" ]; then
  cp "$notes/settings.json" "$notes/demo_settings.json"
fi
export AP_USER_SETTINGS="$notes/demo_settings.json"
# Whose name the approvals carry, when none was ever saved in Settings on this computer.
export AP_REVIEWER="${AP_REVIEWER:-Demo reviewer}"
app="$(dirname "$0")/.."
if [ ! -e "$app/APProcessor.command" ]; then  # copied out of its folder: said, not bash's own error (B-4320)
  echo "The demo can't find AP Coder's files: demo.command was copied out of its folder."
  echo "What to do: unzip AP Coder, then open scripts/demo.command in the unzipped folder."
  [ -n "${AP_NO_PAUSE:-}" ] || read -r -p "Press Enter to close. " _
  exit 1
fi
if [ "$AP_MY_INVOICES" = "1" ]; then
  echo "AP Coder, on invoices of your own. One moment..."
else
  echo "AP Coder demo, on made-up invoices. One moment..."
fi
exec "$(dirname "$0")/../APProcessor.command" "$@"
