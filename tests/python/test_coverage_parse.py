"""gcov output parsing (the Linux/GCC coverage path). Sample text follows the
`gcov -b -c` summary format; header files with inline code can appear first."""
from __future__ import annotations

from verification.toolchain import parse_gcov_summary

GCOV_OUTPUT = """\
File '/usr/include/x86_64-linux-gnu/bits/mathcalls.h'
Lines executed:0.00% of 2
No branches
No calls
Creating 'mathcalls.h.gcov'

File '/home/runner/work/motorpilot-ai/motorpilot-ai/firmware/src/motor_controller.c'
Lines executed:100.00% of 296
Branches executed:100.00% of 160
Taken at least once:99.38% of 160
Calls executed:100.00% of 41
Creating 'motor_controller.c.gcov'
"""


def test_picks_the_firmware_block_not_the_first_file():
    s = parse_gcov_summary(GCOV_OUTPUT, "motor_controller.c")
    assert s["line"] == {"covered": 296, "total": 296, "percent": 100.0}
    assert s["branch"] == {"covered": 159, "total": 160, "percent": 99.38}


def test_missing_data_returns_none_instead_of_partial_results():
    # What the first Linux CI run produced: gcov found no data for the file.
    no_data = "motor_controller.gcno:cannot open notes file\nmotor_controller.gcda:cannot open data file\n"
    assert parse_gcov_summary(no_data, "motor_controller.c") is None
    assert parse_gcov_summary(GCOV_OUTPUT, "other.c") is None


def test_file_without_branches_reports_branch_as_none():
    out = "File 'src/motor_controller.c'\nLines executed:50.00% of 10\nNo branches\n"
    s = parse_gcov_summary(out, "motor_controller.c")
    assert s["line"]["covered"] == 5 and s["branch"] is None
