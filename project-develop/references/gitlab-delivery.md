# GitLab dependent MR delivery

Use this guide only after GitLab is established from repository/project evidence. It supports Self-Managed hosts; the presence of GitLab.com's current UI or CLI features does not prove that a private server supports them. Checked against official documentation on 2026-11-26.

## Choose a compatible method

Apply the per-operation IDEA-first capability selection in [Git delivery](git-delivery.md). Ordinary Git branches and matching IDEA MR tools, `glab mr` or an authorized GitLab API connector form the same dependency chain without requiring native stack UI. CLI commands below are fallback recipes, not a mandatory client. Read installed `glab` help before relying on flags; verify the selected host, project, base branch and available authentication only within the task's allowed scope. Do not read tokens or log credentials.

GitLab also documents experimental `glab stack`. Use it only when the user/project explicitly selects that experimental workflow and the installed CLI/server capabilities are confirmed. Do not automatically install or upgrade it. `glab stack sync` can push, create/update MRs, rebase and prune; even `--skip-push` still fetches and calls the API. It is not a purely local or read-only preview. With local-only/no-network scope, use local Git inspection or authorized local Git changes, not any `stack sync` variation.

Sources: [GitLab stacked MRs](https://docs.gitlab.com/user/project/merge_requests/reviews/stacked_merge_requests/), [glab stack](https://docs.gitlab.com/cli/stack/), [stack sync side effects](https://docs.gitlab.com/cli/stack/sync/).

## Prepare the local chain

Confirm the base from project instructions, selected upstream metadata or already authorized service reads; do not assume it is `main`. Example only:

```text
base                 <- codex/first       (MR 1)
codex/first          <- codex/second      (MR 2)
codex/second         <- codex/third       (MR 3)
```

Inspect ancestry and per-layer diffs, then record source/target branches and their actual tips. Create branches/commits only if authorized. Existing branch work is adopted rather than renamed or overwritten. For local-only planning, use existing snapshots and mark remote state unverified; no fetch, login or MR API calls are implied.

## Publish or update authorized MRs

1. Bind every operation to the selected full project URL/ID and host. For nested groups, encode API project paths and query values correctly. Do not fall back to `gitlab.com` for a private host.
2. When remote reads are authorized, list all matching MRs, including pagination, by source project/branch and state. Reuse the existing open IID. Multiple matches, a closed/merged source or an ambiguous timeout requires reconciliation, not duplicate creation or blind retry. A local snapshot can support a plan but does not prove current server state.
3. Push only the authorized branches. Create drafts unless the user requests ready-for-review state. The first target is the confirmed base; subsequent targets are predecessor branches. Update the existing MR's target/description when necessary rather than creating another MR for the same source.
4. Keep the dependency map, rule/ticket references, per-layer validation and predecessor/successor MR links in each description. Preserve unrelated description content. Read back IID, URL, source/target projects, source/target branches and draft/state; command success alone is not publication proof.

For a read-authorized lookup, use the verified target project URL, source branch and numeric source project ID. Collect all states and pages before choosing an operation:

```powershell
$matchingMrs = @(for ($page = 1; ; $page++) {
    $json = glab mr list --repo $ProjectUrl --source-branch $Source --all --page $page --per-page 100 --output json
    if ($LASTEXITCODE -ne 0) { throw "GitLab MR lookup failed on page $page" }
    if (-not $json -or (($json -join "`n").TrimStart())[0] -ne '[') { throw "Expected an MR list on page $page" }
    $items = ConvertFrom-Json -InputObject ($json -join "`n") -ErrorAction Stop
    $items | Where-Object { $_.source_project_id -eq $SourceProjectId -and $_.source_branch -ceq $Source }
    if ($items.Count -lt 100) { break }
})
$matchingMrs | Select-Object iid, state, source_branch, target_branch
```

Reuse the verified IID when exactly one open request matches. Reconcile multiple matches or any closed/merged history first. Only an empty, successfully retrieved result is a candidate for an authorized creation. For a creation, use the verified numeric source and target project IDs. Look up the new IID with the paginated lookup above before read-back.

```powershell
$headArgs = @()
$ExpectedDraft = $true
if ($SourceProjectId -ne $TargetProjectId) { $headArgs = @('--head', [string]$SourceProjectId) }
glab mr create --repo $ProjectUrl @headArgs --source-branch $Source --target-branch $Target --draft --title $Title --description-file $BodyFile --yes
if ($LASTEXITCODE -ne 0) { throw 'Creation outcome uncertain. Reconcile existing MRs before retrying.' }
```

For an authorized update of an existing open IID, set `$ExpectedDraft` to the Boolean draft state read from that IID before the update. The target/description update preserves it.

```powershell
glab mr update $Iid --repo $ProjectUrl --target-branch $Target --description-file $BodyFile --yes
if ($LASTEXITCODE -ne 0) { throw 'Update outcome uncertain. Read back the selected IID before retrying.' }
```

For either operation, verify the selected IID and both ends of the request:

```powershell
$json = glab mr view $Iid --repo $ProjectUrl --output json
if ($LASTEXITCODE -ne 0) { throw 'MR read-back failed' }
$mr = ConvertFrom-Json -InputObject ($json -join "`n") -ErrorAction Stop
if ($mr.iid -ne $Iid -or $mr.source_project_id -ne $SourceProjectId -or $mr.target_project_id -ne $TargetProjectId -or
    $mr.source_branch -cne $Source -or $mr.target_branch -cne $Target) { throw 'MR identity or branches differ from the requested change' }
if ($mr.state -cne 'opened' -or $ExpectedDraft -isnot [bool] -or $mr.draft -isnot [bool] -or
    $mr.draft -ne $ExpectedDraft) { throw 'MR state or draft differs from the expected open request' }
$mr | Select-Object iid, web_url, state, draft, source_project_id, target_project_id, source_branch, target_branch
```

Use a real UTF-8 description file, not shell-interpolated multiline text. If CLI flags differ, inspect help or use an available authorized connector/API; do not invent flags. GitLab REST alternatives are GET/POST `/projects/:id/merge_requests` and GET/PUT `/projects/:id/merge_requests/:iid`; explicitly select the host, URL-encode paths, send structured fields and inspect read-back. Never print credentials in commands or evidence.

Sources: [MR list](https://docs.gitlab.com/cli/mr/list/), [create](https://docs.gitlab.com/cli/mr/create/), [update](https://docs.gitlab.com/cli/mr/update/), [view](https://docs.gitlab.com/cli/mr/view/), [API host selection](https://docs.gitlab.com/cli/api/), [MR API](https://docs.gitlab.com/api/merge_requests/).

Run the [offline lookup, creation and read-back examples](../scripts/Test-GitLabMrLookup.ps1) in Windows PowerShell 5.1 and PowerShell 7 when changing them.

## Lower-layer changes and merges

Before changing history, record the old parent and child tips for each layer, plus the exact remote SHA used for any later authorized lease. After updating a lower branch, replay only each child's own commits onto its new parent, in dependency order. For a simple linear layer, after scope and working-tree checks:

```powershell
git rebase --onto $NewParentTip $OldParentTip $ChildBranch
$NewChildTip = git rev-parse $ChildBranch
git diff $NewParentTip $ChildBranch
git range-diff "$OldParentTip..$OldChildTip" "$NewParentTip..$NewChildTip"
```

Resolve/abort conflicts only within authorization. Recheck the whole affected chain and required tests/review before publication; do not blindly rebase from a rewritten branch name whose old tip is lost.

After a lower MR is merged, read back its actual merge/squash result and the next MR's target. GitLab may retarget when a source branch is deleted, but do not rely on UI/version behavior or delete a branch merely to trigger retargeting. Retarget the existing next IID explicitly when authorized and necessary.

For squash/rebase merges, the old lower commits may not be ancestors of the new base. Replaying the whole upper history can duplicate the lower change. Use the recorded old parent tip with `rebase --onto` so only the upper layer is replayed, verify that the new base is an ancestor and the request contains only its own diff, then update its target and authorized branch lease. Preserve old tips until the rewritten stack is verified. Do not auto-merge the remaining stack.

Sources: [squash history behavior](https://docs.gitlab.com/user/project/merge_requests/squash_and_merge/), [merge methods](https://docs.gitlab.com/user/project/merge_requests/methods/).
