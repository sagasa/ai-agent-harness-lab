## Blockers
None.

## Majors
None.

## Minors
None.

## Required-Unverified
None. All clauses in [EXP3_SPEC.md](file:///tmp/repo/EXP3_SPEC.md) were audited against [state_machine.py](file:///tmp/repo/state_machine.py) and verified with `python3 -m unittest test_state_machine.py -v` (6/6 tests passing).

## Notes
- **Core Model & Persistence**: [ReviewStateMachine](file:///tmp/repo/state_machine.py#L39-L54) uses `tempfile.NamedTemporaryFile` in `self.path.parent` followed by `os.replace` for atomic single-host JSON persistence, and reloads existing state on initialization. `StateError(ValueError)` is raised consistently across all invariant checks.
- **Provider Normalization, Tiers & Request Lifecycle**: [create_request](file:///tmp/repo/state_machine.py#L70-L82) and [_record](file:///tmp/repo/state_machine.py#L89-L116) enforce `.strip().lower()` provider normalization, strict `int` (non-`bool`) tier checks in `{0, 1, 2}`, strict `independent_session is True` for same-provider `tier=1`, non-empty `list`/`tuple` validation for `required_unverified`, and superseding of prior active requests.
- **Escalation & Single Reopen**: [_record](file:///tmp/repo/state_machine.py#L108-L116), [escalate](file:///tmp/repo/state_machine.py#L131-L134), and [resolve_escalation](file:///tmp/repo/state_machine.py#L137-L153) persist `reopened`, `revision_rounds`, and `escalated` per commit, ensuring `NeedsRevision` during a reopened cycle immediately re-escalates (including after disk reload) and only a clean `Approved` clears `reopened`.
- **Amend Rules, Atomic Batch & Symmetric Gates**: [amend](file:///tmp/repo/state_machine.py#L182-L196) enforces all 5 preconditions including strict `verified_cmd_ok is True` and persisted `amend_depth`; [record_batch](file:///tmp/repo/state_machine.py#L121-L128) is wrapped in [@transaction](file:///tmp/repo/state_machine.py#L24-L36) for full in-memory and on-disk rollback on any failure; [check_merge](file:///tmp/repo/state_machine.py#L172-L174) and [check_push](file:///tmp/repo/state_machine.py#L176-L179) evaluate only the active review and enforce strict `allow_tier0 is True`.
- **Test Coverage**: [test_state_machine.py](file:///tmp/repo/test_state_machine.py#L8-L127) exercises validation, `tier=0` gates, escalation overrides, single-reopen persistence across reloads, atomic batch rollback, and amend chaining limits.

Verdict: APPROVED

