import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "roundtable.py"


class RoundtableCliTests(unittest.TestCase):
    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_doctor_reports_configured_seats_without_calling_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_cli = tmp_path / "fake-brain"
            fake_cli.write_text("#!/bin/sh\nexit 99\n")
            fake_cli.chmod(0o755)
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "seats": [
                            {
                                "id": "alpha",
                                "label": "Alpha",
                                "executable": str(fake_cli),
                                "args": [],
                                "prompt_transport": "stdin",
                                "output_format": "text",
                            },
                            {
                                "id": "missing",
                                "label": "Missing",
                                "executable": str(tmp_path / "does-not-exist"),
                                "args": [],
                                "prompt_transport": "stdin",
                                "output_format": "text",
                            },
                        ]
                    }
                )
            )

            result = self.run_cli("doctor", "--config", str(config), "--json")

            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["schema_version"], "1.0")
            self.assertEqual(report["available_count"], 1)
            self.assertEqual(
                [(seat["id"], seat["available"]) for seat in report["seats"]],
                [("alpha", True), ("missing", False)],
            )

    def test_doctor_prefers_user_local_cli_over_path_shadow(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            user_cli_dir = tmp_path / "home" / ".local" / "bin"
            path_cli_dir = tmp_path / "path-bin"
            user_cli_dir.mkdir(parents=True)
            path_cli_dir.mkdir()
            for directory, version in ((user_cli_dir, "new"), (path_cli_dir, "old")):
                executable = directory / "brain"
                executable.write_text(f"#!/bin/sh\necho {version}\n")
                executable.chmod(0o755)
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "seats": [
                            {
                                "id": seat_id,
                                "label": seat_id.title(),
                                "executable": "brain",
                                "args": [],
                                "prompt_transport": "stdin",
                                "output_format": "text",
                            }
                            for seat_id in ("alpha", "bravo")
                        ]
                    }
                )
            )
            env = os.environ.copy()
            env["HOME"] = str(tmp_path / "home")
            env["PATH"] = str(path_cli_dir)

            result = self.run_cli("doctor", "--config", str(config), "--json", env=env)

            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(
                report["seats"][0]["resolved_executable"], str((user_cli_dir / "brain").resolve())
            )
            self.assertEqual(report["seats"][0]["version"], "new")

    def test_run_completes_two_rounds_and_blinds_peer_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_cli = tmp_path / "fake_brain.py"
            fake_cli.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import argparse
                    import json
                    import sys
                    import time

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--seat", required=True)
                    args = parser.parse_args()
                    prompt = sys.stdin.read()
                    time.sleep(0.5)
                    if "ROUND: 2" in prompt:
                        answer = prompt
                    else:
                        answer = f"recommendation-from-{args.seat}"
                    if args.seat == "charlie":
                        print(json.dumps({"role": "meta", "type": "system.version", "version": "test"}))
                        print(json.dumps({"role": "assistant", "content": answer}))
                        print(json.dumps({"role": "meta", "type": "session.resume_hint", "content": "resume hint"}))
                    else:
                        payload = {"result": answer}
                        if args.seat == "alpha":
                            payload["modelUsage"] = {"fake-alpha": {"outputTokens": 10}}
                        else:
                            payload["model"] = f"fake-{args.seat}"
                        print(json.dumps(payload))
                    """
                )
            )
            fake_cli.chmod(0o755)
            seats = []
            for seat_id in ("alpha", "bravo", "charlie"):
                seats.append(
                    {
                        "id": seat_id,
                        "label": seat_id.title(),
                        "executable": str(fake_cli),
                        "args": ["--seat", seat_id],
                        "prompt_transport": "stdin",
                        "output_format": "kimi-jsonl" if seat_id == "charlie" else "claude-json",
                    }
                )
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "per_call_timeout_seconds": 3,
                        "overall_timeout_seconds": 5,
                        "minimum_completed_seats": 2,
                        "seats": seats,
                    }
                )
            )
            request = tmp_path / "request.json"
            request.write_text(
                json.dumps(
                    {
                        "question": "How should this service be designed?",
                        "constraints": ["Keep it simple"],
                        "materials": [
                            {"label": "Current state", "content": "There is no implementation yet."}
                        ],
                    }
                )
            )
            output_dir = tmp_path / "run"

            started = time.monotonic()
            result = self.run_cli(
                "run",
                "--request",
                str(request),
                "--output-dir",
                str(output_dir),
                "--config",
                str(config),
            )
            elapsed = time.monotonic() - started

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertLess(elapsed, 2.3, "seats should run concurrently within each round")
            bundle = json.loads((output_dir / "bundle.json").read_text())
            self.assertEqual(bundle["status"], "complete")
            self.assertEqual(bundle["gate"]["completed_count"], 3)
            self.assertEqual(len(bundle["seats"]), 3)
            self.assertEqual(bundle["seats"][0]["round1"]["reported_model"], "fake-alpha")
            self.assertEqual(bundle["seats"][2]["round1"]["answer"], "recommendation-from-charlie")
            for seat in bundle["seats"]:
                self.assertEqual(seat["round1"]["status"], "success")
                self.assertEqual(seat["round2"]["status"], "success")
                self.assertNotIn("MAIN AGENT BASELINE", seat["round1"]["answer"])

            alpha_review = bundle["seats"][0]["round2"]["answer"].lower()
            self.assertIn("recommendation-from-alpha", alpha_review)
            self.assertNotIn("recommendation-from-bravo", alpha_review)
            self.assertNotIn("recommendation-from-charlie", alpha_review)
            self.assertIn("recommendation-from-peer", alpha_review)

    def test_run_is_partial_when_two_seats_finish_and_one_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_cli = tmp_path / "fake_brain.py"
            fake_cli.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import argparse
                    import json
                    import sys
                    import time

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--seat", required=True)
                    args = parser.parse_args()
                    prompt = sys.stdin.read()
                    if args.seat == "slow":
                        time.sleep(1)
                    print(json.dumps({"result": f"{args.seat} reviewed round {2 if 'ROUND: 2' in prompt else 1}"}))
                    """
                )
            )
            fake_cli.chmod(0o755)
            seats = [
                {
                    "id": seat_id,
                    "label": seat_id.title(),
                    "executable": str(fake_cli),
                    "args": ["--seat", seat_id],
                    "prompt_transport": "stdin",
                    "output_format": "claude-json",
                }
                for seat_id in ("alpha", "bravo", "slow")
            ]
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "per_call_timeout_seconds": 0.6,
                        "overall_timeout_seconds": 3,
                        "minimum_completed_seats": 2,
                        "seats": seats,
                    }
                )
            )
            request = tmp_path / "request.json"
            request.write_text(json.dumps({"question": "Choose an approach."}))
            output_dir = tmp_path / "run"

            result = self.run_cli(
                "run",
                "--request",
                str(request),
                "--output-dir",
                str(output_dir),
                "--config",
                str(config),
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            bundle = json.loads((output_dir / "bundle.json").read_text())
            self.assertEqual(bundle["status"], "partial")
            self.assertEqual(bundle["gate"]["completed_count"], 2)
            slow = next(seat for seat in bundle["seats"] if seat["id"] == "slow")
            self.assertEqual(slow["round1"]["status"], "timeout")
            self.assertEqual(slow["round2"]["status"], "skipped")

    def test_request_rejects_a_main_agent_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            request = tmp_path / "request.json"
            request.write_text(json.dumps({"question": "Q", "main_baseline": "Anchoring answer"}))

            result = self.run_cli(
                "run", "--request", str(request), "--output-dir", str(tmp_path / "run")
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("must not contain the main agent baseline", result.stderr)

    def test_invalid_or_duplicate_seat_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "seats": [
                            {
                                "id": "../escape",
                                "label": "Unsafe",
                                "executable": "/bin/echo",
                                "args": [],
                                "prompt_transport": "stdin",
                                "output_format": "text",
                            },
                            {
                                "id": "safe",
                                "label": "Safe",
                                "executable": "/bin/echo",
                                "args": [],
                                "prompt_transport": "stdin",
                                "output_format": "text",
                            },
                        ]
                    }
                )
            )

            result = self.run_cli("doctor", "--config", str(config), "--json")

            self.assertEqual(result.returncode, 2)
            self.assertIn("lowercase slug", result.stderr)

    def test_overall_timeout_kills_active_cli_and_preserves_completed_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pid_file = tmp_path / "slow.pid"
            fake_cli = tmp_path / "fake_brain.py"
            fake_cli.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import argparse
                    import json
                    import os
                    from pathlib import Path
                    import sys
                    import time

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--seat", required=True)
                    args = parser.parse_args()
                    prompt = sys.stdin.read()
                    if args.seat == "slow" and "ROUND: 2" in prompt:
                        Path(os.environ["SUPERBRAIN_TEST_PID_FILE"]).write_text(str(os.getpid()))
                        time.sleep(5)
                    print(json.dumps({"result": f"{args.seat} answer"}))
                    """
                )
            )
            fake_cli.chmod(0o755)
            seats = [
                {
                    "id": seat_id,
                    "label": seat_id.title(),
                    "executable": str(fake_cli),
                    "args": ["--seat", seat_id],
                    "prompt_transport": "stdin",
                    "output_format": "claude-json",
                }
                for seat_id in ("alpha", "bravo", "slow")
            ]
            config = tmp_path / "seats.json"
            config.write_text(
                json.dumps(
                    {
                        "per_call_timeout_seconds": 10,
                        "overall_timeout_seconds": 0.8,
                        "minimum_completed_seats": 2,
                        "seats": seats,
                    }
                )
            )
            request = tmp_path / "request.json"
            request.write_text(json.dumps({"question": "Review this."}))
            output_dir = tmp_path / "run"
            env = os.environ.copy()
            env["SUPERBRAIN_TEST_PID_FILE"] = str(pid_file)

            result = self.run_cli(
                "run",
                "--request",
                str(request),
                "--output-dir",
                str(output_dir),
                "--config",
                str(config),
                env=env,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            bundle = json.loads((output_dir / "bundle.json").read_text())
            self.assertEqual(bundle["status"], "partial")
            self.assertEqual(bundle["gate"]["completed_count"], 2)
            self.assertEqual(bundle["overall_error"], "consultation exceeded overall timeout")
            slow = next(seat for seat in bundle["seats"] if seat["id"] == "slow")
            self.assertEqual(slow["round1"]["status"], "success")
            self.assertEqual(slow["round2"]["status"], "timeout")
            pid = int(pid_file.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_malformed_seats_fail_the_gate_without_retrying(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            call_log = tmp_path / "calls.log"
            fake_cli = tmp_path / "fake_brain.py"
            fake_cli.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import argparse
                    import json
                    import os
                    from pathlib import Path
                    import sys

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--seat", required=True)
                    args = parser.parse_args()
                    sys.stdin.read()
                    with Path(os.environ["SUPERBRAIN_TEST_CALL_LOG"]).open("a") as handle:
                        handle.write(args.seat + "\\n")
                    if args.seat == "alpha":
                        print(json.dumps({"result": "valid answer"}))
                    else:
                        print("not json")
                    """
                )
            )
            fake_cli.chmod(0o755)
            seats = [
                {
                    "id": seat_id,
                    "label": seat_id.title(),
                    "executable": str(fake_cli),
                    "args": ["--seat", seat_id],
                    "prompt_transport": "stdin",
                    "output_format": "claude-json",
                }
                for seat_id in ("alpha", "bravo", "charlie")
            ]
            config = tmp_path / "seats.json"
            config.write_text(json.dumps({"seats": seats}))
            request = tmp_path / "request.json"
            request.write_text(json.dumps({"question": "Answer independently."}))
            output_dir = tmp_path / "run"
            env = os.environ.copy()
            env["SUPERBRAIN_TEST_CALL_LOG"] = str(call_log)

            result = self.run_cli(
                "run",
                "--request",
                str(request),
                "--output-dir",
                str(output_dir),
                "--config",
                str(config),
                env=env,
            )

            self.assertEqual(result.returncode, 2)
            bundle = json.loads((output_dir / "bundle.json").read_text())
            self.assertEqual(bundle["status"], "failed")
            self.assertEqual(bundle["gate"]["completed_count"], 0)
            self.assertEqual(sorted(call_log.read_text().splitlines()), ["alpha", "bravo", "charlie"])

    def test_argv_prompt_is_passed_literally_without_shell_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sentinel = tmp_path / "must-not-exist"
            fake_cli = tmp_path / "fake_brain.py"
            fake_cli.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import argparse
                    import json

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--prompt", required=True)
                    args = parser.parse_args()
                    print(json.dumps({"result": args.prompt}))
                    """
                )
            )
            fake_cli.chmod(0o755)
            seats = [
                {
                    "id": seat_id,
                    "label": seat_id.title(),
                    "executable": str(fake_cli),
                    "args": ["--prompt", "{prompt}"],
                    "prompt_transport": "argv",
                    "output_format": "claude-json",
                }
                for seat_id in ("alpha", "bravo")
            ]
            config = tmp_path / "seats.json"
            config.write_text(json.dumps({"seats": seats}))
            request = tmp_path / "request.json"
            request.write_text(
                json.dumps({"question": f"Evaluate this literal: $(touch {sentinel}); echo unsafe"})
            )
            output_dir = tmp_path / "run"

            result = self.run_cli(
                "run",
                "--request",
                str(request),
                "--output-dir",
                str(output_dir),
                "--config",
                str(config),
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(sentinel.exists())
            bundle = json.loads((output_dir / "bundle.json").read_text())
            self.assertEqual(bundle["status"], "complete")


if __name__ == "__main__":
    unittest.main()
