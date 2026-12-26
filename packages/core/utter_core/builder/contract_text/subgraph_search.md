# Subgraph search contract

The current subgraph has more than one output execution node. Decompose the
current target into smaller attribution tasks without deciding responsibility.

Submit `tasks`: a list of `{output_execution_nodes, local_target, priority, rationale}`.
Split outputs whose responsibilities differ; keep a joint task when several outputs
must satisfy one target together. Tasks may share upstream ancestors.
