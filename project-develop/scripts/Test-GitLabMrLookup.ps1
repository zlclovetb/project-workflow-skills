param([string]$Guide = (Join-Path $PSScriptRoot '../references/gitlab-delivery.md'))
$ErrorActionPreference = 'Stop'
$guideText = Get-Content -LiteralPath $Guide -Raw -Encoding utf8
$lookup = [regex]::Match($guideText, '(?ms)^\x60{3}powershell\r?\n(.*?)^\x60{3}').Groups[1].Value
$Source = 'codex/feature'
$SourceProjectId = 21
$ProjectUrl = 'https://fixture.invalid/team/project'

function glab {
    if ($args[0] -ne 'mr' -or $args[1] -ne 'list') { throw 'Unexpected GitLab write in the lookup example' }
    $page = if ($args -contains '--page') { [int]$args[1 + $args.IndexOf('--page')] } else { 1 }
    $script:LASTEXITCODE = 0
    if ($page -eq 2 -and $failSecondPage) { $script:LASTEXITCODE = 1; return }
    $rows = @()
    if ($page -eq 1) {
        $rows = @(1..100 | ForEach-Object { @{ iid = $_; state = 'opened'; source_branch = $Source; source_project_id = 19 } })
    } elseif ($page -eq 2 -and $args -contains '--all') {
        $rows = @(@{ iid = 101; state = 'merged'; source_branch = $Source; source_project_id = 21 })
    }
    ConvertTo-Json -InputObject $rows
}

$failSecondPage = $false
. ([scriptblock]::Create($lookup)) | Out-Null
if ($matchingMrs.Count -ne 1 -or $matchingMrs[0].iid -ne 101 -or $matchingMrs[0].state -ne 'merged') {
    throw 'Lookup missed the second-page merge or included a different source project'
}
$failSecondPage = $true
try {
    . ([scriptblock]::Create($lookup)) | Out-Null
    throw 'Lookup returned a result despite a failed page'
} catch {
    if ($_.Exception.Message -notmatch 'failed on page 2') { throw }
}
'GITLAB_PAGED_LOOKUP_OK'

$examples = [regex]::Matches($guideText, '(?ms)^\x60{3}powershell\r?\n(.*?)^\x60{3}') | ForEach-Object { $_.Groups[1].Value }
$create = @($examples | Where-Object { $_ -match '(?m)^glab mr create ' })
$readBack = @($examples | Where-Object { $_ -match 'glab mr view ' })
if ($create.Count -ne 1 -or $readBack.Count -ne 1) { throw 'Missing or ambiguous MR examples' }
$TargetProjectId = 30
$Target = 'main'
$Title = 'Fork test'
$BodyFile = 'fixture.md'
$Iid = 5
$readState = 'opened'
$readDraft = $true

function glab {
    $script:LASTEXITCODE = 0
    if ($args[0] -ne 'mr' -or $args -notcontains '--repo' -or $args[$args.IndexOf('--repo') + 1] -cne $ProjectUrl) {
        throw 'Wrong target project'
    }
    if ($args[1] -eq 'create') {
        # Both projects have the same branch name. Without --head GitLab selects the target project.
        $script:observedSource = $TargetProjectId
        if ($args -contains '--head') { $script:observedSource = [int]$args[$args.IndexOf('--head') + 1] }
        return
    }
    if ($args[1] -ne 'view' -or $args[2] -ne $Iid) { throw 'Expected an IID read-back' }
    @{ iid=$Iid; source_project_id=$observedSource; target_project_id=$TargetProjectId; source_branch=$Source; target_branch=$Target; state=$readState; draft=$readDraft } | ConvertTo-Json
}

foreach ($SourceProjectId in 21, $TargetProjectId) {
    . ([scriptblock]::Create($create[0]))
    if ($observedSource -ne $SourceProjectId) { throw 'Created MR from the wrong source project' }
    . ([scriptblock]::Create($readBack[0])) | Out-Null
}
$SourceProjectId = 21
try {
    . ([scriptblock]::Create($readBack[0])) | Out-Null
    throw 'Read-back accepted a same-name branch in the wrong project'
} catch {
    if ($_.Exception.Message -notmatch 'MR identity or branches differ') { throw }
}
'GITLAB_FORK_IDENTITY_OK'

$observedSource = $SourceProjectId
$ExpectedDraft = $true
foreach ($row in @(@('closed',$true), @('merged',$true), @('opened',$false), @('opened',$null))) {
    $readState, $readDraft = $row
    try {
        . ([scriptblock]::Create($readBack[0])) | Out-Null
        throw 'Read-back accepted an unexpected MR state'
    } catch {
        if ($_.Exception.Message -notmatch 'MR state or draft differs') { throw }
    }
}
$readState = 'opened'
$readDraft = $false
$ExpectedDraft = $false
. ([scriptblock]::Create($readBack[0])) | Out-Null
'GITLAB_MR_STATE_OK'
