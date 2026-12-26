# Candidate improvement contract

You are proposing one candidate change to an active workflow. Utter stores it in
`candidates/<candidate_id>/`; the active nodes and workflow snapshots stay unchanged
until the VersionGate proves the candidate is hard-valid and better in the frozen
evaluation epoch.

## Candidate kinds

- `node`: rewrite `code` (and `test`) of the target node under the same interface.
  Do not change `workflow.json`.
- `interface`: change a node contract (derived keys, `session_state` keys,
  `inputs_format`, `ACTION` response) and any downstream node needed to keep the
  graph consistent. Submit the complete candidate `graph` plus the changed node
  artifacts (`node_artifacts`).
- `structure`: change graph topology (add/remove nodes, rewire edges, adjust node
  specs). Submit the complete candidate `graph` plus every new or changed node's
  `code` and `test`.

## Rules

- Never edit frozen evaluation suites, gate/holdout cases, or existing published
  node versions.
- A node candidate keeps `STEP_ID`, `DEPENDENCIES` and its output contract unless
  the task explicitly asks for an interface change.
- Every changed node must pass `NodeAuditor` and its pytest module, and the graph
  must pass structural validation and `GraphJsonAuditor`.
- Submit inline text artifacts. Rejected candidates and their reasons are kept for
  future search so repeated attempts can avoid the same failure.
