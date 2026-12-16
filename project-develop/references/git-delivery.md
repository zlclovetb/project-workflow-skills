# Git delivery: tool preference and hosting adapters

Follow the [workflow principles](../../project-workflow/references/workflow-foundation.md#设计原则). Use the [delivery rules](skill-dispatch.md#delivery) to distinguish a development save from publication. Reopen only invalidated checks. Ordinary Git delivery is the same for GitHub and GitLab. A small independent change or one local commit does not require a stack or hosting CLI.

For a development push, check the selected remote, actual tracking ref, default branch, project protections, release triggers and outgoing range, including earlier local commits. A branch prefix alone is insufficient. Use an explicit destination and fast-forward only. Verify the committed tree against the tested scope and read back the remote ref against the intended commit. Record partial progress if the push fails.

## Project tool selection

Follow explicit user and project tool preferences first. Otherwise use an available native Git interface or Git CLI. When IDEA is selected or required for a changelist, inspect its MCP tools and documented arguments for the exact operation and repository. Reuse the same session’s inventory while the provider and capabilities are unchanged. Refresh on failure, change or uncertainty. Never cache branch, index, remote state or authorization as tool capabilities. Pass the known project/repository scope and read back the result. Do not infer commit, push or rebase support from the existence of a Git status tool or an IDE UI feature. Tool names and capabilities can change; do not freeze today's inventory as the permanent supported list.

Use IDEA changelist tools for requested change grouping when available. A changelist groups pending changes; it is not a branch, staging area or commit authorization. Preserve other work and any original active changelist that this task changes. A partial status result cannot establish the full commit scope.

If the matching tool is absent or demonstrably unavailable, use Git CLI only when project rules permit fallback. An empty result is not itself a tool failure. After an ambiguous write timeout, read current state before retrying or falling back to avoid duplicate commits or pushes. An IDE terminal executing Git is CLI fallback, not proof of native IDEA Git support. Do not install tools or drive UI solely to force the preference.

PR/MR management is a separate capability: follow project preferences and use a matching authorized hosting tool, service connector or `gh`/`glab`/API. Never substitute a Git push for proof that a request was created. Apply the same authorization and verification rules regardless of client.

## Select the platform

Read project instructions, the selected Git remote and existing delivery records. Use local Git/configuration or already provided repository metadata first. Git transport syntax alone does not identify the hosting platform. Self-managed hosts need explicit project or service evidence; do not assume GitHub or GitLab from an arbitrary hostname. If remotes or platform evidence conflict, resolve the ambiguity before platform-specific actions. Do not log embedded credentials.

- Confirmed GitLab, including Self-Managed: read [GitLab delivery](gitlab-delivery.md). Do not load a GitHub-only stack recipe or use `gh stack` for GitLab.
- Confirmed GitHub requiring dependent PRs: read the currently installed upstream `stacked-prs` skill via the host catalog and its relevant references; adapt its recipes to actual capability and the boundaries in this guide. Do not require an old file layout or specific version.
- Unknown platform: provide the local dependency graph and state what is missing; do not run platform commands until the platform is established.

Resolve links relative to this reference. Without a skill loader, read the files directly. Load only the selected platform guide; confirmed user/project boundaries and this adapter's tool selection take precedence over platform command recipes. A missing upstream skill or changed capability is reported, not silently skipped or auto-installed.

## Common delivery rules

- Reuse approved specifications and dependency tickets. Each layer should be a small verifiable behavior change, not an arbitrary split by schema/API/UI. Shared prerequisites go below their dependents. Use project branch names or `codex/` for new branches.
- The bottom request targets the confirmed base; each upper request targets its predecessor's source branch. Record each branch, target, head SHA, parent tip, MR/PR identity, tests and review status in the existing task/delivery record.
- Planning and read-only requests do not authorize branch rewriting, configuration changes, login, installation, fetch, push, PR/MR creation/update, merge or branch deletion. Reuse authorization already given for the selected actions; do not request it again. Complete a reviewable local plan before asking about genuinely missing external authorization.
- Preserve unrelated work. Before history rewriting, confirm scope, original tips, working-tree state and recovery points. Do not automatically stash, reset or include other work. Stop on conflicts rather than guessing; verify each rewritten layer and its dependents.
- Use the project commit format for authorized commits, consulting the installed `conventional-commits` skill when applicable. For stack publication push only reviewed branch scope and use an exact expected remote SHA with force-with-lease when authorized rewriting requires it; never use blind force pushes.
- All applicable tests and required independent review must be satisfied before publication. Stack publication does not authorize merging, approving requests or deploying. Merge bottom-up only within explicit merge authorization, read back server state and verify the next target/diff before proceeding.

Missing CLI/authentication or unavailable server features are capability gaps, not permission to install tools, bypass protections, guess success or switch to another hosting platform. Deliver the supported local result and clearly retain remote work as pending.

## Upstream skill upgrades

Keep IDEA preferences and the GitLab adapter in this self-maintained `project-develop` directory, outside the upstream-managed `stacked-prs` folder. Workflow delivery always enters through this reference. Upstream upgrades may replace their own files without deleting the local adapter; do not patch, pin or copy the upstream recipe to preserve preferences. A direct standalone invocation of upstream `stacked-prs` does not automatically load this workflow adapter.

After upgrading, read the installed skill's current contract and references, then run `project-develop/scripts/test_stacked_delivery.py` against the actual installed version. Recheck GitHub/GitLab/unknown routing, authorization and unique-commit replay. Update this adapter if upstream assumptions change; retained files alone do not prove behavioral compatibility. Tool preference checks must cover supported, absent and ambiguous-write outcomes without actual remote writes.
