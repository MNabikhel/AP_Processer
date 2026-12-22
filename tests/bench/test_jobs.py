"""``python -m ap_coder.bench jobs`` (D-480): finding the job an invoice is for, measured on a made-up builder."""

from ap_coder.bench import jobs
from ap_coder.bench.__main__ import main


def test_the_job_a_page_names_is_offered_first_and_no_line_is_coded_by_it():
    rows = jobs.simulate(2)
    assert len(rows) == 2 * len(jobs.CASES)
    found = {name: jobs.count([r for r in rows if r["case"] == name]) for name in {r["case"] for r in rows}}
    for name in ("Job # and the number", "JOB NO. over its value", "Only a loaded PO", "Project name labelled"):
        assert found[name]["first"] == 2, name
    whole = jobs.count([r for r in rows if r["case"] != "The supplier's own number as Job #"])
    assert not whole["coded"] and not whole["closed"] and not whole["wrong said"]
    assert not jobs.count(rows)["certain"]  # (the supplier's own number that is by chance a job's says to check it)
    assert not any(r["remark_wrong"] for r in rows)


def test_its_command_prints_the_table(capsys, monkeypatch):
    monkeypatch.setattr(jobs, "CASES", jobs.CASES[:1])
    assert main(["jobs", "--per", "1"]) == 0
    assert "| Job # and the number | 1 | 1 | 1 | 0 | 0 | 0 | 0 |" in capsys.readouterr().out
