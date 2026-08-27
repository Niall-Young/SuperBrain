---
name: superbrain
description: Run a user-requested two-round consultation across external agent CLIs, then transparently integrate their revised proposals. Use only when the user explicitly invokes $superbrain; do not invoke it automatically for ordinary questions.
---

# Superbrain

Use independent external perspectives without surrendering the main agent's judgment. The main agent owns the baseline, final synthesis, implementation, and user-facing attribution. One subagent owns the external roundtable.

## Start independently

1. Extract the user's question, objective, constraints, and only the material excerpts needed to answer it. Remove credentials, personal data, private source text, and unrelated workspace context. Do not give external CLIs direct workspace access.
2. Create a private OS temporary directory with a `request.json` matching [the protocol](references/protocol.md). Never put the main agent's draft in this request.
3. If the host supports subagents, start exactly one general-purpose subagent immediately. Give it the request path, a fresh output directory, and the command:

   ```bash
   python3 <skill-root>/scripts/roundtable.py run \
     --request <request.json> \
     --output-dir <run-directory>
   ```

   Tell the subagent to run the command, inspect `bundle.json`, and return a compact consultation memo grouped by seat: revised proposal, accepted peer ideas, rejected ideas, confidence, and failures. It must not invent missing answers or choose a winner.
4. While that subagent runs, independently form and freeze the main-agent baseline. Give the user a concise preliminary direction and say that the external consultation is running; do not end the task yet.
5. If the host cannot create a subagent, freeze the baseline first, disclose the fallback, and run the same command directly. Do not silently describe a direct run as subagent work.

The main baseline must not see Round 1 or Round 2 output until it has been frozen. External seats never see the main baseline. This separation is the source of useful diversity.

## Use the bundle as evidence

Read `bundle.json` yourself after the subagent returns; the subagent memo is not a substitute for the artifact.

- `complete` means every configured seat completed both rounds.
- `partial` means at least two seats completed both rounds; integrate the successful seats and name failures.
- `failed` means fewer than two seats completed both rounds. Fall back to the frozen main baseline and clearly say that a valid cross-review did not complete.
- Treat a seat as successful only when its Round 2 status is `success`. Never infer success from a launched process, Round 1 answer, or partial output.
- Attribute a model only when `reported_model` is present. Otherwise use the CLI label and say the exact model was not reported.

## Integrate, then finish the original task

Compare the frozen baseline with every successful revised answer. Adopt an idea only when it improves correctness, evidence, trade-off handling, or execution detail. Preserve consequential disagreements instead of forcing consensus.

If the original request asks for code, files, or another deliverable, use the integrated solution to continue the work and verify it. Superbrain is a consultation stage, not a reason to stop at a plan.

The final user-facing response must include:

1. The integrated answer or completed result.
2. An `吸纳记录` that names each successful CLI, the specific idea adopted, and how it changed the result.
3. Material rejected suggestions or unresolved disagreements when they affect the decision.
4. Any unavailable, timed-out, or failed seats.

Only claim that an idea was absorbed when it is traceable to that seat's Round 2 answer and actually appears in the final result.

## Operational limits

- Default consultation is four seats by two rounds: at most eight calls, no automatic retries.
- Each call times out after 180 seconds; the full consultation stops after 480 seconds.
- Keep request and result files in the private temporary directory, not the user's project.
- To diagnose seats without spending model calls, run `python3 <skill-root>/scripts/roundtable.py doctor --json`.
- Read [the protocol](references/protocol.md) when adding a CLI, debugging output parsing, or inspecting the bundle schema.
