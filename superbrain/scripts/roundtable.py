#!/usr/bin/env python3
"""Run a two-round, multi-CLI consultation without granting workspace access."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid


SCHEMA_VERSION = "1.0"

BUILTIN_CONFIG: dict[str, Any] = {
    "per_call_timeout_seconds": 180,
    "overall_timeout_seconds": 480,
    "minimum_completed_seats": 2,
    "seats": [
        {
            "id": "claude",
            "label": "Claude",
            "executable": "claude",
            "args": [
                "-p",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--permission-mode",
                "dontAsk",
                "--tools",
                "",
            ],
            "prompt_transport": "stdin",
            "output_format": "claude-json",
        },
        {
            "id": "codex",
            "label": "Codex",
            "executable": "codex",
            "args": [
                "exec",
                "--ephemeral",
                "--sandbox",
                "read-only",
                "--color",
                "never",
                "--json",
                "--skip-git-repo-check",
                "-C",
                "{workdir}",
                "-",
            ],
            "prompt_transport": "stdin",
            "output_format": "codex-jsonl",
        },
        {
            "id": "kimi",
            "label": "Kimi",
            "executable": "kimi",
            "args": ["-p", "{prompt}", "--output-format", "stream-json"],
            "prompt_transport": "argv",
            "output_format": "kimi-jsonl",
        },
        {
            "id": "qodercn",
            "label": "Qoder CN",
            "executable": "qoderclicn",
            "args": [
                "-p",
                "{prompt}",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--permission-mode",
                "dont_ask",
                "--max-model-request-retries",
                "0",
                "--max-output-tokens",
                "4096",
                "--tools",
                "",
            ],
            "prompt_transport": "argv",
            "output_format": "claude-json",
        },
    ],
}


class ConfigError(ValueError):
    pass


MAX_CAPTURE_BYTES = 2_000_000
MAX_MATERIAL_CHARS = 40_000
SUPPORTED_OUTPUT_FORMATS = {"text", "claude-json", "codex-jsonl", "kimi-jsonl"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        temporary = Path(handle.name)
    temporary.replace(path)


def load_config(path: str | None) -> dict[str, Any]:
    selected = path or os.environ.get("SUPERBRAIN_CONFIG")
    if not selected:
        return validate_config(json.loads(json.dumps(BUILTIN_CONFIG)))
    try:
        data = json.loads(Path(selected).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot load config: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("seats"), list):
        raise ConfigError("config must be an object containing a seats array")
    merged = json.loads(json.dumps(BUILTIN_CONFIG))
    merged.update(data)
    merged["seats"] = data["seats"]
    return validate_config(merged)


def resolve_executable(value: str) -> str | None:
    candidate = Path(value).expanduser()
    if candidate.is_absolute() or "/" in value:
        return str(candidate.resolve()) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    user_home = Path(os.environ.get("HOME", str(Path.home()))).expanduser()
    user_candidates = (
        user_home / ".local" / "bin" / value,
        user_home / ".qoder-cn" / "entry" / value,
        user_home / ".kimi-code" / "bin" / value,
    )
    for user_candidate in user_candidates:
        if user_candidate.is_file() and os.access(user_candidate, os.X_OK):
            return str(user_candidate.resolve())
    return shutil.which(value)


def validate_seat(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError("each seat must be an object")
    required = ("id", "label", "executable", "args", "prompt_transport", "output_format")
    missing = [key for key in required if key not in raw]
    if missing:
        raise ConfigError(f"seat is missing fields: {', '.join(missing)}")
    for key in ("id", "label", "executable", "prompt_transport", "output_format"):
        if not isinstance(raw[key], str) or not raw[key]:
            raise ConfigError(f"seat {key} must be a non-empty string")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", raw["id"]):
        raise ConfigError("seat id must be a lowercase slug of at most 64 characters")
    if raw["prompt_transport"] not in {"stdin", "argv"}:
        raise ConfigError("prompt_transport must be stdin or argv")
    if raw["output_format"] not in SUPPORTED_OUTPUT_FORMATS:
        raise ConfigError(f"unsupported output_format: {raw['output_format']}")
    if not isinstance(raw["args"], list) or not all(isinstance(arg, str) for arg in raw["args"]):
        raise ConfigError("seat args must be an array of strings")
    has_prompt_placeholder = any("{prompt}" in arg for arg in raw["args"])
    if raw["prompt_transport"] == "argv" and not has_prompt_placeholder:
        raise ConfigError("argv prompt transport requires a {prompt} argument placeholder")
    if raw["prompt_transport"] == "stdin" and has_prompt_placeholder:
        raise ConfigError("stdin prompt transport must not also include {prompt} in args")
    return raw


def validate_config(config: dict[str, Any]) -> dict[str, Any]:
    seats = [validate_seat(raw) for raw in config.get("seats", [])]
    if not 2 <= len(seats) <= 4:
        raise ConfigError("a run must configure between two and four seats")
    seat_ids = [seat["id"] for seat in seats]
    if len(set(seat_ids)) != len(seat_ids):
        raise ConfigError("seat ids must be unique")
    for key in ("per_call_timeout_seconds", "overall_timeout_seconds"):
        value = config.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            raise ConfigError(f"{key} must be a positive number")
    minimum = config.get("minimum_completed_seats")
    if not isinstance(minimum, int) or isinstance(minimum, bool) or not 2 <= minimum <= len(seats):
        raise ConfigError("minimum_completed_seats must be between two and the seat count")
    config["seats"] = seats
    return config


def load_request(path: str) -> dict[str, Any]:
    try:
        request = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot load request: {exc}") from exc
    if not isinstance(request, dict) or not isinstance(request.get("question"), str):
        raise ConfigError("request must contain a string question")
    if not request["question"].strip():
        raise ConfigError("request question cannot be empty")
    if "main_baseline" in request:
        raise ConfigError("request must not contain the main agent baseline")
    constraints = request.get("constraints", [])
    materials = request.get("materials", [])
    if not isinstance(constraints, list) or not all(isinstance(item, str) for item in constraints):
        raise ConfigError("request constraints must be an array of strings")
    if not isinstance(materials, list):
        raise ConfigError("request materials must be an array")
    normalized_materials = []
    remaining = MAX_MATERIAL_CHARS
    for item in materials:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str) or not isinstance(item.get("content"), str):
            raise ConfigError("each material must contain string label and content fields")
        if remaining <= 0:
            break
        content = item["content"][:remaining]
        remaining -= len(content)
        normalized_materials.append(
            {"label": item["label"], "content": content, "source": item.get("source")}
        )
    return {
        "run_id": str(request.get("run_id") or uuid.uuid4()),
        "question": request["question"].strip(),
        "constraints": constraints,
        "materials": normalized_materials,
        "host": request.get("host"),
    }


def render_context(request: dict[str, Any]) -> str:
    constraints = "\n".join(f"- {item}" for item in request["constraints"]) or "- None supplied"
    materials = []
    for item in request["materials"]:
        source = f" (source: {item['source']})" if item.get("source") else ""
        materials.append(f"### {item['label']}{source}\n{item['content']}")
    material_text = "\n\n".join(materials) or "No additional material supplied."
    return (
        f"QUESTION\n{request['question']}\n\n"
        f"CONSTRAINTS\n{constraints}\n\n"
        f"SELECTED MATERIALS\n{material_text}"
    )


def round1_prompt(request: dict[str, Any]) -> str:
    return f"""SUPERBRAIN CONSULTATION
ROUND: 1

Give an independent solution to the task below. Do not identify your model, provider, or CLI.
Do not use tools or attempt to read any files; the selected materials are the complete context.
Make assumptions explicit, explain the decisive reasoning, and give actionable recommendations.
Do not rank hypothetical peers. Keep the answer under 8,000 characters.

{render_context(request)}
"""


def redact_identities(text: str, seats: list[dict[str, Any]]) -> str:
    redacted = text
    tokens: set[str] = set()
    for seat in seats:
        tokens.update(
            str(value)
            for value in (seat.get("id"), seat.get("label"), Path(str(seat.get("executable", ""))).name)
            if value and len(str(value)) >= 3
        )
    for token in sorted(tokens, key=len, reverse=True):
        redacted = re.sub(re.escape(token), "Peer", redacted, flags=re.IGNORECASE)
    return redacted


def round2_prompt(
    request: dict[str, Any],
    own_answer: str,
    peer_answers: list[tuple[str, list[dict[str, Any]]]],
) -> str:
    peer_sections = []
    for index, (answer, identities) in enumerate(peer_answers):
        label = chr(ord("A") + index)
        peer_sections.append(f"### PEER {label}\n{redact_identities(answer, identities)}")
    peers = "\n\n".join(peer_sections)
    return f"""SUPERBRAIN CONSULTATION
ROUND: 2

Revise your solution after objectively auditing the anonymous peer proposals.
State what you accepted, rejected, or corrected and why, then provide a self-contained final solution.
Do not guess peer identities, rank providers, use tools, or read files. Keep the answer under 8,000 characters.

{render_context(request)}

YOUR ROUND 1 ANSWER
{own_answer}

ANONYMOUS PEER ANSWERS
{peers}
"""


def recursive_strings(value: Any, key_names: set[str]) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in key_names and isinstance(child, str):
                found.append(child)
            found.extend(recursive_strings(child, key_names))
    elif isinstance(value, list):
        for child in value:
            found.extend(recursive_strings(child, key_names))
    return found


def parse_output(output_format: str, stdout: str) -> tuple[str, str | None]:
    raw = stdout.strip()
    if output_format == "text":
        return raw, None
    objects = []
    if output_format == "claude-json":
        try:
            objects = [json.loads(raw)]
        except json.JSONDecodeError:
            return "", None
    else:
        for line in raw.splitlines():
            try:
                objects.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if output_format == "kimi-jsonl":
        assistant_parts = [
            obj["content"]
            for obj in objects
            if isinstance(obj, dict)
            and obj.get("role") == "assistant"
            and isinstance(obj.get("content"), str)
            and obj["content"].strip()
        ]
        models = []
        for obj in objects:
            models.extend(recursive_strings(obj, {"model", "model_name", "model_id"}))
        return "\n".join(assistant_parts).strip(), models[-1].strip() if models else None
    answers: list[str] = []
    models: list[str] = []
    for obj in objects:
        if output_format == "claude-json" and isinstance(obj, dict):
            model_usage = obj.get("modelUsage")
            if isinstance(model_usage, dict):
                models.extend(str(model_id) for model_id in model_usage)
        if isinstance(obj, dict) and isinstance(obj.get("result"), str):
            answers.append(obj["result"])
        item = obj.get("item") if isinstance(obj, dict) else None
        if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            answers.append(item["text"])
        answers.extend(recursive_strings(obj, {"output_text"}))
        models.extend(recursive_strings(obj, {"model", "model_name", "model_id"}))
    if not answers and objects:
        answers.extend(recursive_strings(objects[-1], {"text", "content"}))
    answer = answers[-1].strip() if answers else ""
    model = models[-1].strip() if models else None
    return answer, model


async def terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    await proc.wait()


async def read_bounded(
    stream: asyncio.StreamReader, limit: int = MAX_CAPTURE_BYTES
) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    captured = 0
    truncated = False
    while True:
        chunk = await stream.read(65_536)
        if not chunk:
            break
        remaining = max(0, limit - captured)
        if remaining:
            chunks.append(chunk[:remaining])
            captured += min(len(chunk), remaining)
        if len(chunk) > remaining:
            truncated = True
    return b"".join(chunks), truncated


async def exchange_process(
    proc: asyncio.subprocess.Process, stdin_data: bytes | None
) -> tuple[bytes, bytes, bool]:
    async def write_stdin() -> None:
        if proc.stdin is None or stdin_data is None:
            return
        try:
            proc.stdin.write(stdin_data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    writer = asyncio.create_task(write_stdin())
    stdout_reader = asyncio.create_task(read_bounded(proc.stdout))
    stderr_reader = asyncio.create_task(read_bounded(proc.stderr))
    await writer
    stdout_result, stderr_result, _ = await asyncio.gather(
        stdout_reader, stderr_reader, proc.wait()
    )
    stdout, stdout_truncated = stdout_result
    stderr, stderr_truncated = stderr_result
    return stdout, stderr, stdout_truncated or stderr_truncated


async def call_seat(
    seat: dict[str, Any], prompt: str, workdir: Path, timeout_seconds: float
) -> dict[str, Any]:
    started = time.monotonic()
    resolved = resolve_executable(seat["executable"])
    if not resolved:
        return {
            "status": "error",
            "answer": "",
            "reported_model": None,
            "duration_ms": 0,
            "error": f"executable not found: {seat['executable']}",
        }
    try:
        args = [arg.format(prompt=prompt, workdir=str(workdir)) for arg in seat["args"]]
    except KeyError as exc:
        return {
            "status": "error",
            "answer": "",
            "reported_model": None,
            "duration_ms": 0,
            "error": f"unknown argument template: {exc}",
        }
    stdin_data = prompt.encode() if seat["prompt_transport"] == "stdin" else None
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    try:
        proc = await asyncio.create_subprocess_exec(
            resolved,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workdir,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return {
            "status": "error",
            "answer": "",
            "reported_model": None,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "error": f"cannot launch CLI: {exc}",
        }
    try:
        stdout_bytes, stderr_bytes, output_truncated = await asyncio.wait_for(
            exchange_process(proc, stdin_data), timeout=timeout_seconds
        )
    except asyncio.TimeoutError:
        await terminate_process(proc)
        return {
            "status": "timeout",
            "answer": "",
            "reported_model": None,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "error": f"call exceeded {timeout_seconds:g} seconds",
        }
    except asyncio.CancelledError:
        await terminate_process(proc)
        raise
    stdout = stdout_bytes.decode(errors="replace")
    stderr = stderr_bytes.decode(errors="replace")
    answer, model = parse_output(seat["output_format"], stdout)
    duration_ms = round((time.monotonic() - started) * 1000)
    if output_truncated:
        return {
            "status": "error",
            "answer": "",
            "reported_model": model,
            "duration_ms": duration_ms,
            "returncode": proc.returncode,
            "error": f"CLI output exceeded the {MAX_CAPTURE_BYTES}-byte capture limit",
            "raw_output": stdout,
        }
    if proc.returncode != 0:
        return {
            "status": "error",
            "answer": "",
            "reported_model": model,
            "duration_ms": duration_ms,
            "returncode": proc.returncode,
            "error": stderr.strip() or f"process exited {proc.returncode}",
            "raw_output": stdout,
        }
    if not answer:
        return {
            "status": "error",
            "answer": "",
            "reported_model": model,
            "duration_ms": duration_ms,
            "returncode": proc.returncode,
            "error": "CLI returned no parseable answer",
            "raw_output": stdout,
        }
    return {
        "status": "success",
        "answer": answer,
        "reported_model": model,
        "duration_ms": duration_ms,
        "returncode": proc.returncode,
        "error": None,
        "raw_output": stdout,
    }


def skipped(reason: str) -> dict[str, Any]:
    return {
        "status": "skipped",
        "answer": "",
        "reported_model": None,
        "duration_ms": 0,
        "error": reason,
    }


async def run_rounds(
    config: dict[str, Any],
    request: dict[str, Any],
    output_dir: Path,
    results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    seats = [validate_seat(raw) for raw in config["seats"]]
    timeout_seconds = float(config["per_call_timeout_seconds"])
    atomic_write_json(
        output_dir / "progress.json",
        {"schema_version": SCHEMA_VERSION, "run_id": request["run_id"], "phase": "round1"},
    )
    with tempfile.TemporaryDirectory(prefix="superbrain-work-") as tmp:
        work_root = Path(tmp)
        async def run_and_store(
            index: int, round_name: str, prompt: str, workdir: Path
        ) -> None:
            results[index][round_name] = await call_seat(
                seats[index], prompt, workdir, timeout_seconds
            )

        round1_tasks = []
        for index, seat in enumerate(seats):
            seat_workdir = work_root / str(seat["id"])
            seat_workdir.mkdir()
            round1_tasks.append(
                run_and_store(index, "round1", round1_prompt(request), seat_workdir)
            )
        await asyncio.gather(*round1_tasks)

        successful_indexes = [
            index for index, result in enumerate(results) if result["round1"]["status"] == "success"
        ]
        minimum = int(config["minimum_completed_seats"])
        atomic_write_json(
            output_dir / "progress.json",
            {
                "schema_version": SCHEMA_VERSION,
                "run_id": request["run_id"],
                "phase": "round2" if len(successful_indexes) >= minimum else "failed",
                "round1_completed": len(successful_indexes),
            },
        )
        if len(successful_indexes) < minimum:
            for index in successful_indexes:
                results[index]["round2"] = skipped("fewer than two round 1 answers; blind review is impossible")
            return results

        round2_tasks = []
        for index in successful_indexes:
            peers = []
            for peer_index in successful_indexes:
                if peer_index == index:
                    continue
                peers.append((results[peer_index]["round1"]["answer"], seats))
            prompt = round2_prompt(request, results[index]["round1"]["answer"], peers)
            round2_tasks.append(
                run_and_store(index, "round2", prompt, work_root / str(seats[index]["id"]))
            )
        await asyncio.gather(*round2_tasks)
    return results


async def run_consultation(
    config: dict[str, Any], request: dict[str, Any], output_dir: Path
) -> dict[str, Any]:
    started_at = utc_now()
    started = time.monotonic()
    diagnostics = doctor(config)
    diagnostics_by_id = {seat["id"]: seat for seat in diagnostics["seats"]}
    seats = [
        {
            "id": seat["id"],
            "label": seat["label"],
            "executable": seat["executable"],
            "resolved_executable": diagnostics_by_id[seat["id"]]["resolved_executable"],
            "cli_version": diagnostics_by_id[seat["id"]]["version"],
            "round1": skipped("not started"),
            "round2": skipped("round 1 did not complete"),
        }
        for seat in config["seats"]
    ]
    try:
        await asyncio.wait_for(
            run_rounds(config, request, output_dir, seats),
            timeout=float(config["overall_timeout_seconds"]),
        )
        overall_error = None
    except asyncio.TimeoutError:
        for seat in seats:
            if seat["round1"]["status"] == "skipped":
                seat["round1"] = {
                    **skipped("overall consultation timeout"),
                    "status": "timeout",
                }
            if seat["round1"]["status"] == "success" and seat["round2"]["status"] == "skipped":
                seat["round2"] = {
                    **skipped("overall consultation timeout"),
                    "status": "timeout",
                }
        overall_error = "consultation exceeded overall timeout"
    completed = sum(1 for seat in seats if seat["round2"]["status"] == "success")
    minimum = int(config["minimum_completed_seats"])
    if completed < minimum:
        status = "failed"
    elif completed == len(seats):
        status = "complete"
    else:
        status = "partial"
    bundle = {
        "schema_version": SCHEMA_VERSION,
        "run_id": request["run_id"],
        "status": status,
        "started_at": started_at,
        "completed_at": utc_now(),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "question": request["question"],
        "gate": {"minimum_completed": minimum, "completed_count": completed},
        "overall_error": overall_error,
        "seats": seats,
    }
    atomic_write_json(output_dir / "bundle.json", bundle)
    atomic_write_json(
        output_dir / "progress.json",
        {
            "schema_version": SCHEMA_VERSION,
            "run_id": request["run_id"],
            "phase": "complete" if status != "failed" else "failed",
            "status": status,
            "completed_count": completed,
        },
    )
    return bundle


def doctor(config: dict[str, Any]) -> dict[str, Any]:
    seats = []
    for raw in config["seats"]:
        seat = validate_seat(raw)
        resolved = resolve_executable(seat["executable"])
        version = None
        version_error = None
        if resolved:
            try:
                version_result = subprocess.run(
                    [resolved, "--version"],
                    text=True,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                version_text = (version_result.stdout or version_result.stderr).strip()
                if version_result.returncode == 0 and version_text:
                    version = version_text.splitlines()[0][:300]
                elif version_result.returncode != 0:
                    version_error = f"--version exited {version_result.returncode}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                version_error = str(exc)
        seats.append(
            {
                "id": seat["id"],
                "label": seat["label"],
                "executable": seat["executable"],
                "resolved_executable": resolved,
                "available": resolved is not None,
                "version": version,
                "version_error": version_error,
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "available_count": sum(1 for seat in seats if seat["available"]),
        "seats": seats,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    doctor_parser = subparsers.add_parser("doctor", help="inspect configured CLI seats")
    doctor_parser.add_argument("--config")
    doctor_parser.add_argument("--json", action="store_true")
    run_parser = subparsers.add_parser("run", help="run the two-round consultation")
    run_parser.add_argument("--request", required=True)
    run_parser.add_argument("--output-dir", required=True)
    run_parser.add_argument("--config")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        config = load_config(args.config)
        if args.command == "doctor":
            report = doctor(config)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                for seat in report["seats"]:
                    mark = "OK" if seat["available"] else "MISSING"
                    print(f"{mark:7} {seat['label']}: {seat['resolved_executable'] or seat['executable']}")
                print(f"Available: {report['available_count']}/{len(report['seats'])}")
            return 0
        if args.command == "run":
            request = load_request(args.request)
            output_dir = Path(args.output_dir).expanduser().resolve()
            output_dir.mkdir(parents=True, exist_ok=True)
            output_dir.chmod(0o700)
            bundle = asyncio.run(run_consultation(config, request, output_dir))
            print(json.dumps({"status": bundle["status"], "bundle": str(output_dir / "bundle.json")}))
            return 0 if bundle["status"] in {"complete", "partial"} else 2
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
