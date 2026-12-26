# Workflow builder and service manager

Modified 2026-10-15: document the initial versioned generation coordinator.
Modified 2026-10-15: schedule generation through JSON-built WorkflowEngine graphs.
Modified 2026-10-16: AgentBuilder publishes the child workflows; one engine reloads its pool.
Modified 2026-10-28: expand each business node into namespaced generation, audit-guard, repair-loop and finalizer steps in one engine.
Modified 2026-10-28: expose the expanded graph as `ExpandedWorkflowEngine` and diff it in place from a changed business DAG.
Modified 2026-10-30: the orchestrator is an `ExpandedWorkflowEngine`; a transit `nodes_stage_exit` step publishes the run.
Modified 2026-11-01: an initial generation audit failure enters the repair loop; only failing tests use the interactive gate.
Modified 2026-11-02: correct the audit guard behavior and default repair retry count.
Modified 2026-11-22: replace the orchestrator documentation. Utter no longer calls an LLM: a host coding agent writes
the artifacts, and the workflow builder is a deterministic pipeline of contracts, audits, tests and versions.
Modified 2026-12-16: rebrand to Utter for the Utter distribution.
Modified 2026-12-17: document run traces, evaluation suites, reverse diagnosis and gated candidate promotion.
Modified 2026-12-19: document backward attribution, target sets, execution instances and attribution sessions.

Utter manages two things.

- **`WorkflowBuilder`** (`utter_core.builder`) turns a request into published artifacts. It sends the host agent
  *contract tasks*, checks what comes back with the auditors and pytest, versions what passes, and renders the service
  entrypoint. It never writes code and never calls a model.
- **`ServiceManager`** (`utter_core.service`) runs, drives and inspects the services the builder produced.

`AgentBuilder` (`utter_core.agent_builder`) owns both for one workspace; `UtterClient`, the MCP server and the A2A
adapter are thin layers over the same two objects.

## The pipeline

A build is a native `ag_ui_workflow` run, so the pipeline keeps the engine's step structure: dependency edges, per-step
state, and waiting steps. Its steps are *agent gates*: a step whose wait function pauses the run until the agent submits
an artifact, then verifies it.

```text
planning run (only when requirement or graph is asked)
  requirement_gate -> graph_gate

nodes run (graph read from plan/workflow.json after planning)
  <Node>__author  (one gate per enabled business node, edges = the graph's depends)
      \-> nodes_exit -> compile_entrypoint
```

- `requirement_gate`: accepts `requirement` (Markdown), checked for the required sections and a node design table.
- `graph_gate`: accepts `graph` (workflow.json as an object or text), checked structurally (unique names, dependencies,
  cycles, enabled/disabled consistency) and by `GraphJsonAuditor`.
- `<Node>__author`: accepts `code` and `test` (and optionally `markdown`). The candidate is staged with the graph and the
  published upstream nodes, audited by `NodeAuditor`, and its pytest module runs offline (`UTTER_MEDIA_DRY_RUN=1`, time
  limited). Only a candidate that passes both is published as a new immutable node version, immediately.
- `nodes_exit`: if every node is published or reused, pins the latest node versions as a workflow snapshot.
- `compile_entrypoint`: copies the snapshot into `service/service_<id>/`, renders `main.py` from the template
  (`EntrypointWriter`), audits it with `MainEntryPointAuditor`, and optionally starts it once (`smoke_test`).

Independent nodes are open at the same time. A rejected submission re-issues the same task with `attempt + 1`, the
structured findings and the failing test log; after `max_attempts` the node is `failed` and its descendants `blocked`.
Nodes that already published stay published.

## Task packets

`get_tasks` and `submit_task` exchange `ContractPacket`s:

| Field | Meaning |
| --- | --- |
| `task_id` | `<stage>:<step>:r<revision>:a<attempt>`; a stale id is rejected. |
| `stage`, `step_id` | `requirement`, `graph` or `node` with the node name. |
| `reason` | `new`, `modify`, `targeted`, `spec_changed`, `upstream_changed`, or `repair`. |
| `contract` | `instructions`, `rules` (the same ids the auditors report), `schema`, `node_types`, and for nodes `test_instructions`. |
| `context` | The requirement, graph, node spec, upstream node sources with `derived_keys` and `session_state_keys`, the current artifacts, `last_findings`, `last_test_log`, and `runtime_evidence` for a targeted rewrite. |
| `meta` | For nodes, the base-class reference for the node's `meta_node_kind`. |
| `submit` | The artifact slots: name, path inside the version, required or not. |

Contract text lives next to the code that enforces it (`utter_core/builder/contract_text`, `findings.py`); there is no
copy in the skill. `CONTRACT_VERSION` is stored with every node version.

A finding is `{rule_id, message, file, line, severity, remediation}`. Auditor rule ids are namespaced (`node.`, `graph.`,
`main.`, `requirement.`); `node.test_failed` carries the log tail.

## State and events

`get_build_state` returns, per revision: `status` (`running`, `completed`, `failed`, `aborted`, or `idle` /
`interrupted` when no build is open), `phase`, `stages` (requirement, graph, nodes, entrypoint), `nodes` (`blocked`,
`ready`, `validating`, `repair_needed`, `published`, `reused`, `failed`), open task summaries, unresolved `errors`
(keys `graph`, `main`, `nodes/<step>`), and `next_action`:

| `next_action.kind` | Agent should |
| --- | --- |
| `submit_task` | answer the listed `task_ids` |
| `wait` | poll again; a verification is running |
| `run_service` | the build completed |
| `escalate_to_user` | the build failed; read `errors` and the findings |
| `begin_build` | no build is open |

Every change is an event appended to `<workflow>/build/events.jsonl` (`build_started`, `stage`, `phase`, `node`,
`task_issued`, `task_closed`, `build_finished`) and then reduced into that state, so the journal and the board cannot
disagree. `get_build_events(since=<seq>)` reads the journal incrementally.

## Reuse, versions and changes

A node version records `input_fingerprint`, a hash of the node's spec in `workflow.json`, the source digests of its
parents, and a scheme marker. On the next `begin_build`:

- a node whose fingerprint is unchanged is `reused`; no task is issued;
- a changed spec or a changed parent asks for the node again (`spec_changed` / `upstream_changed`), with the published
  files in `context.current`;
- `target=<node name or node_id>` forces one node (`targeted`), then its descendants follow by the rule above;
- `target="workflow"` asks for the requirement and graph again; `stages` selects them explicitly;
- nodes published by an earlier Utter build (no scheme marker) are reused as they are, never rewritten implicitly.

A build that stops early (abort, failure, process exit) keeps every node it published, so the next `begin_build` asks
only for what is missing. Build state is in memory; a restarted process reports `interrupted` and recovers by
`begin_build`.

## Storage layout

```text
<workspace>/workflows/<workflow_id>/
  plan/{workflow.json, requirement_analysis.md, brief.md}
  nodes/<node_id>/<version>/        every published node version: code, tests/, node_docs/, logs/, version.json
  workflows/<version>/              self-contained workflow snapshots: workflow.json, requirement, node files
  manifest.json                     node registry and workflow history (schema_version 1)
  agent.json                        ids, entrypoint, host/port and unresolved errors
  service/service_<main_id>/        importable package with main.py, workflow.json and the node modules
  logs/                             service.log, main_run.log
  build/                            events.jsonl and per-revision staging (removed after a completed build)
  runs/<run_id>/
    run.json                        journal written by the generated service
    trace.jsonl                     real per-step trace (input, dependencies, output, error, state access, timing)
    blobs/<sha256>                  content-addressed binary/large payloads referenced by the trace
  evals/suites/<suite_id>/<version>.json   immutable versioned EvalSuite (criteria + cases, search/gate split)
  evals/feedback/<feedback_id>.json        raw feedback plus optional TargetSet (requirements + local targets)
  evals/requests/<evaluation_id>.json      pending agent evaluation request (feedback, criteria, current/expected)
  evals/reports/<eval_id>.json             evaluator report (epoch, per-criterion scores, blocking_passed)
  attributions/<session_id>.json           backward attribution session state (tasks, contract, findings, budget)
  diagnostics/<diagnosis_id>.json          read-only Diagnosis (findings, unresolved requirements, depth, budget)
  candidates/<candidate_id>/
    candidate.json                  candidate metadata (kind, target, baseline_version, hard checks)
    files/<node>/                   candidate node code/test/markdown in the isolated overlay
    workflow.json                   candidate graph when kind is interface or structure
    evaluation.json                 isolated replay evaluation report
    gate.json                       VersionGate decision and comparison
  improvements/<session_id>.jsonl   append-only improvement-session event log
  promotions/<candidate_id>.json    promotion audit record
```

Evaluation, diagnosis and improvement assets are tracked in `agent.json` `asset_digests` and checked by
`verify_workflow` alongside plan, node, snapshot and service digests.

## Trace, backward attribution, evaluation and gated improvement

- **Trace and execution instances**: the generated service attaches `RunJournal.trace_sink` (a `TraceRecorder`) to
  the engine when `ag_ui_workflow` exports `TRACE_PROTOCOL_VERSION >= 1`. Each `StepTraceEvent` (with
  `attempt`/`loop_iteration`) is enriched with the exact workflow/node versions and appended to
  `runs/<run_id>/trace.jsonl`; long text/binary values live in `runs/<run_id>/blobs/<sha256>`. `RunTrace` indexes
  execution instances (`run_id:step_id:loop_iteration:attempt`) alongside the latest node view, so loops and retries
  stay distinguishable (`executions_of`, `execution_node`, `execution_id_for`, `step_id_of`). AG-UI SSE events are
  unchanged.
- **Feedback-to-target**: `record_feedback` stores free text under `evals/feedback/`. `begin_attribution` returns a
  `feedback_targets` contract when the feedback has no `TargetSet` yet: the agent converts feedback plus workflow
  metadata, final output and trace into `global_constraints` (`TargetRequirement`), `output_contract`,
  `localizable_requirements` (`LocalTarget`) and `uncertainties`. `submit_attribution` stores the returned
  `TargetSet` on the feedback record for reuse.
- **Contracts and data lineage**: `observe/` builds `NodeContract` (dependencies, inputs/output schema, derived/card
  keys, state reads/writes, dependency reads, source path), `EdgeContract` (required/provided/missing derived keys)
  and `GraphStructureContract` (roots, leaves, state edge violations, unused outputs). `DataLineage` maps field
  keys to the node executions that produce them, using static contracts and the recorded trace.
- **Backward attribution orchestrator**: `localize.AttributionOrchestrator` implements the recursive loop
  `subgraph → output execution(s) → node attribution → expected input → upstream mapping → upstream subgraph` with
  pluggable `AttributionStrategies`: `FeedbackToTarget`, `GlobalLocalization`, `NodeAttribution`,
  `BackwardInference`, `SubgraphSearch`, `UpstreamMapping`. Each strategy returns a result or `None` to suspend on a
  contract; `submit_attribution` resumes the same session (`attributions/<session_id>.json`). Deterministic defaults
  handle metadata/lineage localization, node failure/precondition checks, expected-input hints derived from the
  finding, multi-output decomposition and schema/lineage upstream mapping; ambiguous node responsibility is handed
  to the agent with a `node_attribution` contract (`NODE_FAULT`, `UPSTREAM_FAULT`, `INTERFACE_FAULT`, `SATISFIED`,
  `UNCERTAIN`).
- **Diagnosis result**: `Diagnosis` (read-only, saved under `diagnostics/`) carries `findings` (`scope`,
  `target_node`, `execution_node_id`, `fault_type`, `reason`, `confidence`, `evidence`, `expected_output`,
  `alternative_hypotheses`, `requirement_ids`), `unresolved_requirements`, `search_budget_used`,
  `attribution_depth`, `stop_reason`, `strategies` and `trace_ref`. The orchestrator enforces
  `max_depth`/`max_search_tasks`/`max_llm_calls`/`max_wall_time`/`min_confidence`/`max_revisits`, merges shared
  upstream `(execution_node_id, requirement_id)` tasks, and marks `TARGET_CONFLICT` instead of averaging conflicting
  targets. `get_attribution_state` exposes state and `next_action`; `stop_attribution` records a partial diagnosis.
- **Eval suites and evaluation contract**: `create_eval_suite` writes an immutable versioned suite under
  `evals/suites/`. `begin_evaluation` builds an `EvaluationRequest` from feedback, criteria, the current result,
  an optional true result (`expected`) and an optional baseline; an `Evaluator` may return
  `{results, baseline_results}` or `None` to hand an `evaluation` contract to the host agent, and
  `submit_evaluation` collects per-criterion scores with `epoch`, `overall_score` and `blocking_passed`.
- **Improvement session and VersionGate**: `begin_improvement` accepts a `diagnosis_id` (or `diagnosis`/`target`)
  and issues a `candidate` `ContractPacket`. `submit_candidate` writes candidate files into
  `candidates/<candidate_id>/`, validates them with `stage_node`/`check_node`/`GraphAuditor`, and replays only the
  changed downstream subgraph with `ag_ui_workflow` `seeded_outputs` (replaying the active baseline when the suite
  case trace is from another workflow version). Only a hard-valid candidate that does not fail or regress a
  blocking criterion and is strictly better in the same frozen epoch is promoted atomically by
  `WorkflowStore.promote_candidate`; rejected candidates keep their gate reason. `get_improvement_state` reduces
  `improvements/<session_id>.jsonl` to status, open task, pending evaluation and `next_action`;
  `stop_improvement` records a terminal stop.

## Service manager

`run_service` starts `main.py` with the interpreter from `select_python_command()` and the service folder's `.env`,
logs to `logs/service.log`, and waits until `GET /` answers. `run_step` and `reset_session` use the generated
service's `/api/run-step` and `/api/reset-session`; `list_runs`, `get_run` and `evidence` read `runs/`. `evidence`
returns the latest run journal and the service log tail for `begin_build(runtime_evidence=..., target=<node>)`.

### Host actions (`ACTION`)

The protocol core is the installed engine's `docs/ACTION_PROTOCOL.md`. A node
declares a literal `ACTION` dict (`schema_version`, `source`, `capability`,
`tool`, `arguments`, `response`, `policy`, `presentation`); Utter validates it at
build time and never enriches, executes, or writes bound arguments back into
`StepMeta`. `describe_workflow` reports per-step `action`, top-level
`host_actions`, `required_capabilities`, and `action_protocol_version`.

`run_step` returns `status` (`completed | input_required | failed`), `run_id`,
`awaiting`, `replayed`, `findings`, `final`, and — unless `include_events=false`
or `event_limit` trims them — `events`. When `awaiting.action` is present, call
the declared tool and submit the result with the same `action_id`.

| disposition | Condition | Host-visible result |
|---|---|---|
| `stored` | no `ACTION`, or terminal with a passing submission | step proceeds |
| `absorbed` | `ACTION` and `status ∈ {queued, running, unknown}` | still `input_required`; no attempt consumed |
| `rejected` | `action_id` mismatch or terminal shape failure | `findings`; still `input_required` |
| `exhausted` | `attempt > policy.max_attempts` | `failed` |
| `replayed` | duplicate `action_id` + payload digest | stored verdict, `replayed=true` |

`policy.redact` field values are replaced by their SHA-256 in `runs/<run_id>/run.json`.
