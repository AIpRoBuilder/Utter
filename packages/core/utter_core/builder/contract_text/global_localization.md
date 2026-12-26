# Global localization contract

Given a target set, workflow metadata and execution trace, choose the candidate
output execution(s) to start backward attribution from.

Submit:
- `candidate_output_instances`: list of execution node IDs from the trace.
- `candidate_scores`: list of `{execution_node_id, requirement_ids, score, reason}`.
- `unmapped_requirements`: requirement IDs that cannot be mapped to any output node.

Do not judge node responsibility here; only locate starting output executions.
When nothing maps, list the requirement as unmapped instead of guessing.
