# Node attribution contract

Judge the current node execution against its local target. Do not blame the node only
because `actual_output != expected_output`; check whether its actual input is
sufficient and whether the node is responsible for producing it.

Submit:
- `status`: one of `NODE_FAULT` (input is sufficient but this node failed its duty),
  `UPSTREAM_FAULT` (input is missing or insufficient and must come from upstream),
  `INTERFACE_FAULT` (upstream produced the data but the edge did not pass it),
  `SATISFIED` (this target is already satisfied), `UNCERTAIN` (evidence is insufficient).
- `fault_type`, `reason`, `confidence`, `evidence`.
- `missing_requirements`: requirement IDs or input fields missing from actual input.
- `expected_input_hint`: `{parent?: str, fields?: [str]}` for upstream propagation.
- `target_edge`: `{from, to, fields}` for interface faults.
- `alternative_hypotheses`: candidate explanations for `UNCERTAIN`.

Only answer for the supplied node execution and target; do not edit workflow files.
