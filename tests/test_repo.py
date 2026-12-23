"""
Guards for the rules that have each broken the live bot at least once.
These read the repo's own files; they do not run anything.
"""

import os
import re
import subprocess
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import monitor
import outcomes

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
STATE_WRITERS = ["monitor.yml", "congress.yml", "trump.yml",
                 "earnings.yml", "events.yml", "outcomes.yml"]


def wf(name):
    return (ROOT / ".github" / "workflows" / name).read_text()


def test_the_workflow_files_kick_gs_starts_still_exist():
    """Kick.gs dispatches these by file name. A rename makes every kick 404."""
    for name in ("monitor.yml", "outcomes.yml", "congress.yml", "earnings.yml",
                 "events.yml", "trump.yml", "heartbeat.yml"):
        assert (ROOT / ".github" / "workflows" / name).exists(), name
        assert "workflow_dispatch:" in wf(name), name


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_keeps_its_pins_and_a_timeout(path):
    text = path.read_text()
    assert "runs-on: ubuntu-24.04" in text and "ubuntu-latest" not in text
    assert 'python-version: "3.11"' in text
    assert "timeout-minutes:" in text
    assert "pip install -r requirements.txt" in text


@pytest.mark.parametrize("name", STATE_WRITERS)
def test_a_state_commit_can_never_fail_a_job(name):
    text = wf(name)
    step = text[text.index("- name: Commit state"):]
    assert "continue-on-error: true" in step
    assert step.rstrip().endswith("exit 0")
    assert "git pull --rebase --autostash" in step
    assert "for i in 1 2 3 4 5" in step
    assert "cancel-in-progress: false" in text
    assert re.search(r"concurrency:\s*\n\s*group: \S+", text)


def test_each_workflow_has_its_own_concurrency_group():
    groups = [re.search(r"group: (\S+)", wf(n)).group(1) for n in STATE_WRITERS]
    assert len(set(groups)) == len(groups)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit(path):
    """23 Dec 2026: a tag can be moved to other code, a commit cannot."""
    uses = re.findall(r"uses: (.+)", path.read_text())
    assert uses
    for line in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line), line


def _stand_down(tmp_path, reply, code=0):
    """Run the heartbeat's first step with a fake gh. Returns its output and
    the arguments gh was given."""
    text = wf("heartbeat.yml")
    step = text[text.index("- name: Stand down"):text.index("- name: Checkout")]
    script = textwrap.dedent(step[step.index("run: |\n") + len("run: |\n"):])
    fake = tmp_path / "gh"
    fake.write_text(f'#!/bin/bash\necho "$@" > {tmp_path}/args\n'
                    f"echo '{reply}'\nexit {code}\n")
    fake.chmod(0o755)
    out = tmp_path / "out"
    out.write_text("")
    subprocess.run(["bash", "-e", "-c", script], check=True, env={
        "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out),
        "GITHUB_REPOSITORY": "o/r"})
    return out.read_text(), (tmp_path / "args").read_text()


def test_the_heartbeat_cron_stands_down_after_a_clock_run(tmp_path):
    """23 Dec 2026: Kick.gs starts the heartbeat too. Without this, a real
    problem is reported twice in every 6-hour slot."""
    out, args = _stand_down(tmp_path, "1")
    assert out == "ran=yes\n"
    assert "actions/workflows/heartbeat.yml/runs" in args
    assert "event=workflow_dispatch" in args and "status=success" in args
    since = datetime.strptime(re.search(r"created=%3E%3D(\S+?)&", args + "&").group(1),
                              "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - since
    assert timedelta(hours=6) < age < timedelta(hours=6, minutes=10)


@pytest.mark.parametrize("reply,code", [("0", 0), ("", 1), ("", 0), ("oops", 0), ("0", 1)])
def test_the_heartbeat_cron_runs_when_the_clock_did_not_or_nobody_can_say(tmp_path, reply, code):
    assert _stand_down(tmp_path, reply, code)[0] == ""


def test_only_a_cron_heartbeat_can_stand_down():
    text = wf("heartbeat.yml")
    assert "actions: read" in text
    assert "if: github.event_name == 'schedule'" in text
    steps = text[text.index("- name: Checkout"):]
    assert steps.count("- name: ") == 4
    assert steps.count("if: steps.clock.outputs.ran != 'yes'") == 4


def test_heartbeat_workflow_cannot_write_to_the_repo():
    text = wf("heartbeat.yml")
    assert "contents: read" in text and "contents: write" not in text
    assert "git push" not in text


def test_tests_workflow_reads_no_secrets_and_cannot_write():
    text = wf("tests.yml")
    assert "${{ secrets." not in text and "contents: read" in text
    assert "paths:" in text


def test_digest_workflows_pass_force_only_when_asked():
    for name, script in (("earnings.yml", "earnings.py"), ("events.yml", "events.py")):
        text = wf(name)
        assert f"run: python {script} ${{{{ inputs.force && '--force' || '' }}}}" in text
        assert "default: false" in text
        assert text.count("- cron:") == 3


def test_dependencies_are_pinned_exactly():
    lines = [ln for ln in (ROOT / "requirements.txt").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    assert len(lines) == 4
    assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][0-9A-Za-z.]*", ln) for ln in lines), lines


def test_no_credentials_in_the_repo():
    token = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")           # Telegram bot token
    gh = re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}")
    for path in list(ROOT.glob("*.py")) + list(ROOT.glob("*.md")) + WORKFLOWS + \
            [ROOT / ".env.example"]:
        if not path.exists():
            continue
        text = path.read_text()
        assert not token.search(text), f"something shaped like a bot token in {path.name}"
        assert not gh.search(text), f"something shaped like a GitHub token in {path.name}"


def test_secrets_come_only_from_the_environment():
    text = (ROOT / "monitor.py").read_text()
    for name in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "SEC_USER_AGENT", "FINNHUB_KEY"):
        assert f'{name} = os.environ.get("{name}", "")' in text


def test_status_contract_with_the_apps_script_card():
    """Status.gs reads these files from GitHub by name and by field. The
    OUTCOMES row (16 Dec 2026, replacing HALTS) reads last_ok."""
    assert monitor.HEALTH_FILE.name == "health.json"
    assert 'health[f] = stamp' in (ROOT / "monitor.py").read_text()
    assert outcomes.STATE_FILE.name == "outcomes_state.json"
    assert 'state["last_ok"] =' in (ROOT / "outcomes.py").read_text()


def test_message_format_rules():
    assert monitor.PREVIEW_HEAD == "CONGRESS" and monitor.PREVIEW_SPACER == 56
    assert monitor.SOURCE_TAG == "\U0001F3DB️"
    assert monitor.BOX_LANG == "plaintext"
    assert '"disable_notification": False' in (ROOT / "monitor.py").read_text()


def test_one_writer_per_state_file():
    """A state file written by two workflows collides on git push."""
    owners = {}
    for mod in ("monitor", "congress", "trump", "earnings", "events", "outcomes"):
        src = (ROOT / f"{mod}.py").read_text()
        for fname in set(re.findall(r'"([a-z_]+\.json)"', src)):
            if re.search(rf'(stamp\(\s*"{fname}"|STATE_DIR / "{fname}")', src):
                owners.setdefault(fname, set()).add(mod)
    shared = {f: m for f, m in owners.items() if len(m) > 1}
    # monitor.py only READS these two (heartbeat, and the read-only company list).
    assert set(shared) <= {"congress_health.json", "sec_companies.json"}, shared


def test_monitor_job_limit_leaves_room_after_the_run_budget():
    """monitor.py stops starting work at RUN_BUDGET_SECONDS; the job limit
    must leave room for a slow filing in progress, setup and the commit."""
    limit = int(re.search(r"timeout-minutes: (\d+)", wf("monitor.yml")).group(1))
    assert limit * 60 - monitor.RUN_BUDGET_SECONDS >= 8 * 60


def test_outcomes_workflow():
    """Kicked by Kick.gs every 5 minutes 06:00-20:00 New York on weekdays;
    the cron is the backup and covers the same hours in summer and winter
    time. Earnings results need the private MY_TICKERS secret; BLS_API_KEY
    is optional."""
    text = wf("outcomes.yml")
    assert "workflow_dispatch:" in text and "group: event-outcomes" in text
    crons = re.findall(r'- cron: "([^"]+)"', text)
    assert crons == ["*/15 10-23 * * 1-5", "*/15 0-1 * * 2-6"]
    assert "MY_TICKERS: ${{ secrets.MY_TICKERS }}" in text
    assert "BLS_API_KEY: ${{ secrets.BLS_API_KEY }}" in text
    assert "pip install -r requirements.txt -r requirements-outcomes.txt" in text
    assert "run: python outcomes.py" in text
    # Review 3: the job leaves room after the 8-minute run step for setup
    # and a contested commit (its retries sleep up to 75 seconds).
    assert int(re.search(r"timeout-minutes: (\d+)", text).group(1)) == 12
    # Review 2, 16 Dec 2026: the run step has its own, shorter limit, so a
    # slow run fails instead of cancelling the job, and the commit step
    # still runs: a message already sent is then recorded, not repeated.
    run = text[text.index("- name: Send event outcomes"):text.index("- name: Commit state")]
    assert "timeout-minutes: 8" in run
    commit = text[text.index("- name: Commit state"):]
    assert "if: ${{ !cancelled() }}" in commit


def test_outcome_dependencies_are_pinned_and_kept_out_of_the_other_jobs():
    """yfinance (and pandas with it) is installed only by the outcomes job and
    Diagnostics, never by the 5-minute filings monitor. Same version as the
    STOCKS SCOUT bot runs (1.8.0, read from its run log on 16 Dec 2026)."""
    lines = [ln for ln in (ROOT / "requirements-outcomes.txt").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    assert lines == ["yfinance==1.8.0"]
    assert "yfinance" not in (ROOT / "requirements.txt").read_text()
    for name in ("monitor.yml", "congress.yml", "trump.yml", "earnings.yml", "events.yml"):
        assert "requirements-outcomes" not in wf(name), name
    assert "requirements-outcomes.txt" in wf("diagnostics.yml")
    src = (ROOT / "outcomes.py").read_text()
    assert "\nimport yfinance" not in src and "\nfrom yfinance" not in src   # lazy only


def test_trading_halts_are_removed_but_their_history_is_kept():
    """Kiian, 16 Dec 2026: halts never helped him, so the module, its
    workflow and every use of it went. data/halts.csv stays as history
    (code commits never touch data/), and the idea is kept in the vault."""
    assert not (ROOT / "halts.py").exists()
    assert not (ROOT / ".github" / "workflows" / "halts.yml").exists()
    assert (ROOT / "data" / "halts.csv").exists()
    assert "halts" not in monitor.OUTBOX_MODULES
    assert "halts" not in [c[0] for c in monitor.MODULE_CHECKS]
    assert not hasattr(monitor, "halts_limit")
    for path in WORKFLOWS:
        assert "halts" not in path.read_text().lower(), path.name
    for path in ROOT.glob("*.py"):
        assert "import halts" not in path.read_text(), path.name
        assert "halts.py" not in path.read_text(), path.name


def test_commit_steps_take_the_branch_from_env():
    for name in STATE_WRITERS:
        text = wf(name)
        assert "BRANCH: ${{ github.ref_name }}" in text, name
        assert 'origin "$BRANCH"' in text and 'HEAD:"$BRANCH"' in text, name
        # once for the commit step, once for the checkout below
        assert text.count("${{ github.ref_name }}") == 2, name


@pytest.mark.parametrize("name", STATE_WRITERS)
def test_state_writers_check_out_the_branch_tip_and_never_leave_a_rebase(name):
    """A queued run must start from the newest state, not the state that was
    current when it was queued, or it repeats the previous run's alerts."""
    text = wf(name)
    co = text.index("actions/checkout@")
    assert "ref: ${{ github.ref_name }}" in text[co:co + 500], name
    assert "git rebase --abort 2>/dev/null || true" in text, name
