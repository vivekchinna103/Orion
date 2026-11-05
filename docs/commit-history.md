# Commit history investigation

The existing `code_changes_analyst` worker now has two GitHub API-only paths in addition to PR investigation:

1. A user-supplied commit SHA routes to `CommitChangesAnalyst`. The model can read commit details, paginated changed-file metadata, selected patches, and a selected file at that commit or its verified immediate parent. SHAs are bound to those present in the original question; the model cannot choose an arbitrary commit. Its findings must follow actual reads.
2. A request such as “Find the commit that first introduced `deprecated` anywhere” routes to a deterministic search. It inspects at most the 50 most recent commits reachable from the repository's default branch and stops after 10 seconds. It scans added patch lines without sending every diff to the model. Up to four commit requests run concurrently.

The search returns actual coverage: checked commit diffs, fully inspected diffs, matching commit URLs, unavailable patches, and which budget stopped the scan. It never calls a recent-window match the first occurrence across all repository history. If the entire default-branch history fits within the budget and every text patch was available, it may call the earliest verified addition *within that branch history*. Other branches remain outside scope.

GitHub commit file results are paginated in pages of 100, with a provider limit of 3,000 changed files for one commit. Binary or otherwise unavailable patches are marked incomplete. Commit messages are not used as proof of code changes.

Example requests to `POST /api/v1/agent/ask` (with `repository_url`):

- `Explain commit abcdef1234567 and compare it with its parent`
- `Find the commit that first introduced \`deprecated\` anywhere in this repository`

This stage does not clone repositories, compare arbitrary branches, or guarantee exhaustive cross-branch history search.

Before starting a PR or SHA specialist model, the worker asks GitHub once whether every selected identifier exists. A 404 produces a short correction request without running the specialist. A successful PR/commit detail response is passed into its read tool, so the model's first detail read reuses that response rather than repeating the API request. Other GitHub failures are not presented as invalid identifiers.
