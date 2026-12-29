# Project notes

## Build constraints

- **Old/low-RAM machine.** NEVER run `colcon build` across all packages with default parallelism.
  Always pass `--parallel-workers 1` (or at most `2`). Prefer building one package at a time with
  `--packages-select <pkg>`. Example:

  ```bash
  colcon build --parallel-workers 1 --packages-select rdsa_parts
  ```

## Git conventions

- **No AI co-author trailers.** NEVER add `Co-Authored-By: Claude ...` (or any AI/assistant
  co-author) trailer to commit messages or PR bodies. Keep commits authored solely by the user.
- **Issue first, then PR.** ALWAYS open a GitHub issue before opening a pull request, then open the
  PR for that issue and link it (`Closes #<issue>`). When the change lives in a submodule, open the
  issue and the PR in that submodule's repository.
- **Use the issue templates.** Write every issue with the sections of the matching form in
  `.github/ISSUE_TEMPLATE/`, also when you open it through the API, which does not show the form.
- **Use the pull request template.** ALWAYS fill in `.github/pull_request_template.md`: short sections
  with some detail on how the change works, and before and after pictures for everything visible.
  Commit pictures to the repository, or link to ones that are there. Remove the Description
  placeholder comment and check every Checklist box: the `validate-pr` check fails otherwise.
