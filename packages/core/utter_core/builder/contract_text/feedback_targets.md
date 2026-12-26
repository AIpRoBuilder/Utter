# Feedback targets contract

Convert one user feedback record into machine-checkable goals. Read the user's
original feedback, the final output, workflow metadata and execution trace.

Submit:
- `global_constraints`: list of `{requirement_id, description, severity, confidence,
  validator, original_text}`. Keep stable `requirement_id` values (R1, R2, ...) and
  preserve the user's original wording in `original_text`.
- `output_contract`: expected final output fields/validators when relevant.
- `localizable_requirements`: list of `{target_id, requirement_ids, description,
  expected_output, output_constraints, required_capabilities, confidence, assumptions}`
  that can be mapped to nodes or subgraphs. Use `output_constraints` for fields,
  formats or capabilities to check.
- `uncertainties`: anything that cannot be checked automatically or needs human
  judgment.

Do not locate a specific node or edit files in this stage. Mark non-automatic
requirements with `validator: "human_or_llm_judgment"`.
