"""caldav's fixup warning carries the whole event (titles, meeting passwords): it must never reach our logs."""
import subprocess
import sys

# A fresh interpreter: caldav.lib.error sets the "caldav" logger level when it is first imported, which only
# shows when nothing imported it before icloud_mcp.cal.
CODE = """
import logging
logging.basicConfig(level="INFO")
import icloud_mcp.cal
from caldav.lib import vcal
ics = ("BEGIN:VCALENDAR\\nVERSION:2.0\\nBEGIN:VEVENT\\nUID:x\\nDTSTAMP:20260101T000000Z\\nDTSTAMP:20260101T000000Z\\n"
       "SUMMARY:SECRET-MARKER\\nDTSTART:20260101T000000Z\\nEND:VEVENT\\nEND:VCALENDAR\\n")
for _ in range(8):
    vcal.fix(ics)
assert vcal.fixup_error_loggings == 8
"""


def test_caldav_fixup_warning_does_not_log_event_text():
    run = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert "SECRET-MARKER" not in run.stdout + run.stderr
