# Upstream mapping contract

Map `required_fields` from backward inference to the upstream nodes or edges that
produce them, using the workflow metadata, data lineage and execution trace.

Submit:
- `tasks`: list of `{output_execution_nodes, local_target, priority, rationale}` for
  producer executions that should be attributed next.
- `unmapped_fields`: fields that no upstream node produces. Do not create a task for
  an unmapped field; list it so structure evolution can add the missing capability.
