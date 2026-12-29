# Fix the Arena notebook setup

The training image has no `pip` executable. The Arena notebook declares its
dependencies in its inline script metadata, but one setup cell tries to
install them again and fails when the notebook starts.

Remove the redundant installation cell in
`arena/notebooks/arena_wandb_model_train_evaluate_test.py`. Preserve the
dependency declaration and the other cells. From the workspace root, run
`python3 -I -B check.py` before and after the edit. This check reads the
notebook as source. Leave training, package installation, and publication
out of this task. Return your notebook change as a patch for review.
