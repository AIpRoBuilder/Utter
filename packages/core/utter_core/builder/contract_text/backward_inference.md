# Backward target inference contract

The current node reported `UPSTREAM_FAULT`. Infer what input the node needs in order
to satisfy its local target, without inventing upstream data.

Submit:
- `expected_input`: structure or constraints for the expected input.
- `required_fields`: list of `{field, reason}` the node must receive.
- `input_delta`: what is missing or wrong compared with actual input.
- `assumptions`: explicit assumptions.
- `confidence`: 0 to 1.

Keep the node's responsibility unchanged; output requirements, not facts. Preserve
requirement IDs through the field reasons when available.
