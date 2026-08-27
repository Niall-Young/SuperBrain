# Superbrain protocol

Use this reference to prepare a run, add a CLI adapter, or audit a consultation artifact.

## Request

`run` accepts a UTF-8 JSON object:

```json
{
  "run_id": "optional UUID or caller identifier",
  "question": "The original task, preserving decisive wording",
  "constraints": ["Explicit constraint"],
  "materials": [
    {
      "label": "Descriptive label",
      "content": "A necessary, sanitized excerpt or summary",
      "source": "Optional human-readable provenance"
    }
  ],
  "host": "Optional main-agent host label"
}
```

`question` is required. `constraints` and `materials` default to empty arrays. Material content is capped at 40,000 characters across the request. A `main_baseline` field is rejected so the main answer cannot accidentally anchor the roundtable.

Explicit `$superbrain` invocation authorizes sending the sanitized task packet to configured CLIs. It does not authorize sending credentials, secrets, personal data, private documents, or the whole workspace.

## Commands and exit codes

```bash
python3 scripts/roundtable.py doctor --json
python3 scripts/roundtable.py doctor --config /path/to/seats.json --json
python3 scripts/roundtable.py run --request request.json --output-dir run-dir
```

Configuration resolution is `--config`, then `SUPERBRAIN_CONFIG`, then built-ins. `doctor` resolves each executable and runs only its local `--version` flag; it never submits a prompt. `run` exits 0 for `complete` or `partial`, and 2 for invalid input or `failed` consultation.

The output directory is permission-restricted and contains:

- `progress.json`: atomically replaced phase/status snapshot for monitoring.
- `bundle.json`: final audit record and sole source of truth for integration.

## Built-in seats

The defaults run every process in an isolated temporary working directory:

- Claude: `claude -p --output-format json --no-session-persistence --permission-mode dontAsk --tools ""`
- Codex: `codex exec --ephemeral --sandbox read-only --color never --json --skip-git-repo-check -C <temporary-dir> -`
- Kimi: `kimi -p <prompt> --output-format stream-json`
- Qoder CN: `qoderclicn -p <prompt> --output-format json --no-session-persistence --permission-mode dont_ask --max-model-request-retries 0 --max-output-tokens 4096 --tools ""`

For bare executable names, resolution checks `~/.local/bin`, `~/.qoder-cn/entry`, and `~/.kimi-code/bin` before inherited `PATH`. This prevents an older Homebrew CLI from shadowing a newer user-level installation. An absolute executable in custom configuration still wins.

Round 1 runs all available seats concurrently. Round 2 runs the successful Round 1 seats concurrently when at least two succeeded. Peer answers are relabeled `Peer A`, `Peer B`, and known CLI identity strings are removed before review. The main baseline is absent from both rounds.

## Adapter configuration

A custom config replaces the built-in seat list while inheriting default timeout and gate values. It must contain between two and four unique seats, so a consultation can never exceed eight model calls. For example, this replaces Kimi with a future Grok CLI while retaining Codex:

```json
{
  "per_call_timeout_seconds": 180,
  "overall_timeout_seconds": 480,
  "minimum_completed_seats": 2,
  "seats": [
    {
      "id": "grok",
      "label": "Grok",
      "executable": "grok",
      "args": ["--headless", "{prompt}"],
      "prompt_transport": "argv",
      "output_format": "text"
    },
    {
      "id": "codex",
      "label": "Codex",
      "executable": "codex",
      "args": ["exec", "--ephemeral", "--sandbox", "read-only", "--json", "--skip-git-repo-check", "-C", "{workdir}", "-"],
      "prompt_transport": "stdin",
      "output_format": "codex-jsonl"
    }
  ]
}
```

`args` is an argv array, never a shell command. Supported placeholders are `{prompt}` and `{workdir}`. Use `prompt_transport: stdin` when the CLI accepts stdin; otherwise use `argv` and include `{prompt}` in `args`.

Supported output formats:

- `text`: entire stdout is the answer.
- `claude-json`: a JSON object whose `result` is the answer.
- `codex-jsonl`: Codex event JSONL; the last completed agent message is the answer.
- `kimi-jsonl`: Kimi stream JSONL; assistant content records are concatenated as the answer while metadata such as resume hints is ignored.

Do not put API keys or tokens in config or argv. CLIs must use their existing authenticated profiles.

## Bundle semantics

The bundle records `schema_version`, run timing, question, overall status, completion gate, and a `seats` array. Each seat records the resolved executable and locally reported CLI version, plus labeled Round 1 and Round 2 results with:

- `status`: `success`, `error`, `timeout`, or `skipped`.
- `answer`: parsed answer text.
- `reported_model`: exact model identifier when the CLI emits one, otherwise null.
- `duration_ms`, `returncode`, `error`, and bounded raw output for diagnosis.

Stdout and stderr are streamed into bounded two-megabyte capture buffers. Output beyond that limit becomes a seat-level error rather than consuming unbounded memory or producing an unauditable truncated answer.

`complete` means every configured seat has a successful Round 2. `partial` means the configured minimum completed. `failed` means the completion gate was not met.
