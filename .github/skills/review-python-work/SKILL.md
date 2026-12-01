---
name: review-python-work
description: Validate and prepare completed Python feature work for handoff. Use after implementing a feature and before considering it complete.
---

# Review Python Work

Run this skill after implementing a feature. Make the smallest changes needed
to address any issue found; do not broaden scope or alter unrelated work.

## Confirm the outcome

- Restate the feature's observable acceptance criteria from the request.
- Inspect the changed code and affected call paths.
- Verify normal, boundary, and failure behavior.
- Verify every accepted configuration flag is honored by all affected call paths,
  or rejected explicitly when unsupported; do not allow silently ignored settings.
- Ensure errors are explicit, actionable, and consistent with existing project
  patterns.

## Preserve design quality

- Prefer existing project patterns, abstractions, and helpers over new ones.
- Remove duplication only when the shared abstraction is clearer than the
  repeated code.
- Apply SOLID pragmatically: maintain single-purpose units, dependency
  boundaries, and testable interfaces; do not introduce abstractions solely to
  satisfy a principle.
- Keep public APIs, configuration, and data formats backward compatible unless
  the feature explicitly changes them.

## Python-specific checks

- Add or update focused tests for new behavior and important edge cases.
- Run the narrowest relevant test suite, then project-standard linting,
  formatting, and type checking where configured.
- Check type hints on new or changed public functions and models.
- Avoid mutable default arguments, broad exception handling, hidden global
  state, and resource leaks.
- Use context managers for files, connections, and other managed resources.

## Persistent state and incremental workflows

When a feature persists state, checkpoints, cursors, or watermarks:

- Scope persisted values by every input that changes the result set.
- Write replacements to a temporary file in the same directory, then atomically
  replace the prior file only after the new file closes successfully.
- Verify read and write I/O failures are explicit and preserve a safe fallback
  without stopping unrelated downstream work.
- Test malformed, incomplete, and failed-replacement state files.

When a feature processes an incremental time window:

- Confirm the checkpoint is captured at the correct operation boundary.
- Match cutoff precision to source data; use an inclusive overlap when source
  timestamps are less precise than the checkpoint.
- Base calendar-oriented limits on calendar boundaries, not rounded elapsed
  durations.
- Add boundary tests for scheduling drift and time-zone transitions.

When a feature writes or updates shared artifacts:

- Resolve relative paths once at the application boundary and pass consistent
  absolute paths to all readers and writers.
- Use owner-only permissions for locally stored personal or secret data where
  supported by the platform.
- Serialize writes to shared documents or records when concurrent requests can
  otherwise lose updates.
- Test simultaneous updates, interrupted writes, stale readers, and permission
  preservation when replacing existing files.

## Security and operational checks

- Validate untrusted input at system boundaries.
- Do not expose secrets, tokens, personal data, or sensitive implementation
  details in logs or errors.
- Verify authorization is enforced wherever the feature reads or changes
  protected data.
- Treat localhost web applications as browser-accessible services, not as an
  automatic security boundary: check cross-origin mutation requests, CSRF
  protection, request origins, and browser-driven access to sensitive endpoints.
- Escape untrusted values in rendered HTML and restrict generated link or redirect
  schemes to safe protocols; include scraped text and model output in the
  untrusted-input review.
- For optional external providers, verify that sensitive-data transmission is
  explicit, correctly gated by enablement settings, clearly warned at runtime,
  and covered by tests for both enabled and disabled configurations.
- Consider performance for expected data volume and failure recovery for
  external I/O.
- Map typed provider, parsing, and storage failures to the API or CLI's expected
  error format; test that failures do not become misleading plain-text responses
  or abort unrelated work.
- Update migrations, configuration examples, documentation, and release notes
  only when the feature requires them.

## Review the change

- Inspect the diff for accidental edits, dead code, debugging output, and
  generated artifacts.
- Review adversarial cases separately from ordinary functional coverage,
  including malformed external data, hostile HTML/URLs, cross-origin requests,
  concurrent operations, partial writes, path mismatches, and duplicate inputs.
- Treat branch coverage as evidence of exercised control flow, not proof of
  security, concurrency, persistence, or integration correctness.
- Do not revert or modify unrelated existing work in a dirty worktree.
- Report changed files, behavior verified, commands run and results, and any
  remaining risk or follow-up.

## Completion standard

Mark the feature complete only when its acceptance criteria are demonstrated,
relevant checks pass, and the diff contains no unrelated changes.
