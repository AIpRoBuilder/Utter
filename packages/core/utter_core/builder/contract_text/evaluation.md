# Evaluation contract

You are given the user's feedback, optional criteria, the current result, the
expected/true result (when provided), and for candidate comparisons the baseline
result. Score the `current_result` against each criterion (or against the feedback
and true result when no criteria are given) and return:

- `results`: a list of `{criterion_id, score, pass, evidence}` for `current_result`.
- `baseline_results`: the same shape for `baseline_result` when it is present.

`score` is a number from 0 to 1; `pass` is a boolean; `evidence` may be any short
JSON value explaining the judgment. Do not edit files.
