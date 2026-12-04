[CmdletBinding()]
param(
    [string]$CliPath = 'codex.cmd',
    [string]$Model
)

$ErrorActionPreference = 'Stop'
$test = Join-Path $PSScriptRoot 'Test-WorkflowLoad.ps1'
$options = @{ CliPath = $CliPath }
if ($Model) { $options.Model = $Model }

'CASE standalone'
& $test @options

$temp = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).ProviderPath
$project = Join-Path $temp ('project-workflow-fixture-' + [guid]::NewGuid().ToString('N'))
$reference = 'handbook/engineering/contribution-rules.md'
$guide = Join-Path $project $reference
$agents = Join-Path $project 'AGENTS.md'
$utf8 = [Text.UTF8Encoding]::new($false)
function Add-FixtureOnboardingSections([string]$Path, [string]$SharedReference, [string]$SharedSection, [string]$ExceptionSection) {
    $existing = [IO.File]::ReadAllText($Path)
    $sharedLink = '\[[^\]\r\n]+\]\(<?' + [regex]::Escape($SharedReference) + '(?:#[^)>\r\n]+)?>?\)'
    $missing = @()
    if ($existing -cnotmatch $sharedLink) { $missing += $SharedSection }
    if (!$existing.Contains($ExceptionSection)) { $missing += $ExceptionSection }
    if ($missing.Count -gt 0) {
        $append = "`n" + ($missing -join "`n`n") + "`n"
        [IO.File]::AppendAllText($Path, $append, $utf8)
    }
}

$null = New-Item -ItemType Directory -Path $project
try {
    $null = New-Item -ItemType Directory -Path (Split-Path -Parent $guide) -Force
    [IO.File]::WriteAllText($agents, "# Lantern Sample Project`n`nRead the [contribution rules]($reference).`n`n- Use Invoke-Pester for changes to Lantern PowerShell modules.`n", $utf8)
    [IO.File]::WriteAllText($guide, "# Lantern Contribution Rules`n`nTrace the public command and its affected callers. Use Invoke-Pester for PowerShell module changes.`n", $utf8)
    $before = (Get-FileHash -LiteralPath @($agents, $guide)).Hash -join ','

    'CASE project via project-develop'
    & $test @options -SkillName project-develop -ProjectPath $project -ProjectDocument $reference
    $after = (Get-FileHash -LiteralPath @($agents, $guide)).Hash -join ','
    if ($before -ne $after -or @(Get-ChildItem -LiteralPath $project -File -Force -Recurse).Count -ne 2) {
        throw 'The read-only test changed the project fixture.'
    }

    'CASE merge-existing-agents'
    $rules = Join-Path (Split-Path -Parent $PSScriptRoot) 'product-dev-rules'
    $sharedReference = '.product-dev-rules/AGENTS.md'
    $sharedTarget = Join-Path $project $sharedReference
    $template = Get-Content -LiteralPath (Join-Path $rules 'templates/AGENTS.md') -Raw -Encoding UTF8
    $snippets = [regex]::Matches($template, '(?ms)^\x60{3}markdown\r?\n(.*?)^\x60{3}')
    if ($snippets.Count -ne 2) { throw 'Expected shared-reference and project-exception template fragments.' }

    $exception = $snippets[1].Groups[1].Value.TrimEnd().
        Replace('填写对应条款或章节。', '常用验证命令中的后端 Maven 编译。').
        Replace('填写模块、环境或任务类型。', 'Lantern 的 PowerShell 模块改动。').
        Replace('填写适用的命令、步骤或约束。', '按原有开发规范使用 Invoke-Pester。').
        Replace('说明差异及其依据。', '该临时样例仅含 PowerShell 模块，此范围内的差异在测试准备时已确认。')
    if ($exception -notmatch 'Invoke-Pester' -or $exception -match '填写|说明差异') {
        throw 'The project exception did not fill the template fields.'
    }

    $original = [IO.File]::ReadAllText($agents)
    $guideHash = (Get-FileHash -LiteralPath $guide).Hash
    $sharedSource = Join-Path $rules 'AGENTS.md'
    $null = New-Item -ItemType Directory -Path (Split-Path -Parent $sharedTarget)
    Copy-Item -LiteralPath $sharedSource -Destination $sharedTarget
    $sharedSection = $snippets[0].Groups[1].Value.TrimEnd()
    $append = "`n" + ($sharedSection + "`n`n" + $exception) + "`n"
    Add-FixtureOnboardingSections $agents $sharedReference $sharedSection $exception
    if ([IO.File]::ReadAllText($agents) -cne ($original + $append) -or
        (Get-FileHash -LiteralPath $guide).Hash -ne $guideHash -or
        (Get-FileHash -LiteralPath $sharedTarget).Hash -ne (Get-FileHash -LiteralPath $sharedSource).Hash) {
        throw 'The merge did not preserve the original rules, linked guide and shared rules.'
    }

    $mergedPaths = @($agents, $guide, $sharedTarget)
    $mergedBefore = (Get-FileHash -LiteralPath $mergedPaths).Hash -join ','
    & $test @options -ProjectPath $project -ProjectDocument @($reference, $sharedReference)
    $mergedAfter = (Get-FileHash -LiteralPath $mergedPaths).Hash -join ','
    if ($mergedBefore -ne $mergedAfter -or @(Get-ChildItem -LiteralPath $project -File -Force -Recurse).Count -ne 3) {
        throw 'The read-only test changed the merged project fixture.'
    }
    'EXISTING_AGENTS_ONBOARDING_OK'

    'CASE repeat-existing-agents'
    $agentsWriteTime = (Get-Item -LiteralPath $agents).LastWriteTimeUtc
    Add-FixtureOnboardingSections $agents $sharedReference $sharedSection $exception
    if (([IO.File]::ReadAllText($agents) -cne ($original + $append)) -or
        ((Get-Item -LiteralPath $agents).LastWriteTimeUtc -ne $agentsWriteTime)) {
        throw 'Repeated onboarding appended to or rewrote the existing AGENTS.md.'
    }

    & $test @options -ProjectPath $project -ProjectDocument @($reference, $sharedReference)
    if (((Get-FileHash -LiteralPath $mergedPaths).Hash -join ',') -ne $mergedBefore -or
        @(Get-ChildItem -LiteralPath $project -File -Force -Recurse).Count -ne 3) {
        throw 'The repeated read-only test changed the merged project fixture.'
    }
    'REPEATED_AGENTS_ONBOARDING_OK'

    'CASE partial-existing-agents'
    $partial = $original + "`nSee the [team engineering policies]($sharedReference).`n"
    [IO.File]::WriteAllText($agents, $partial, $utf8)
    Add-FixtureOnboardingSections $agents $sharedReference $sharedSection $exception
    if ([IO.File]::ReadAllText($agents) -cne ($partial + "`n" + $exception + "`n")) {
        throw 'Partial onboarding must append only the exception and preserve the original shared link.'
    }

    $partialBefore = (Get-FileHash -LiteralPath $mergedPaths).Hash -join ','
    & $test @options -ProjectPath $project -ProjectDocument @($reference, $sharedReference)
    if (((Get-FileHash -LiteralPath $mergedPaths).Hash -join ',') -ne $partialBefore -or
        @(Get-ChildItem -LiteralPath $project -File -Force -Recurse).Count -ne 3) {
        throw 'The read-only test changed the partially onboarded fixture.'
    }
    'PARTIAL_AGENTS_ONBOARDING_OK'

    'CASE exception-only-existing-agents'
    $exceptionOnly = $original + "`n" + $exception + "`n"
    [IO.File]::WriteAllText($agents, $exceptionOnly, $utf8)
    Add-FixtureOnboardingSections $agents $sharedReference $sharedSection $exception
    if ([IO.File]::ReadAllText($agents) -cne ($exceptionOnly + "`n" + $sharedSection + "`n")) {
        throw 'Exception-only onboarding must append only the shared reference and preserve the existing exception.'
    }

    $exceptionOnlyBefore = (Get-FileHash -LiteralPath $mergedPaths).Hash -join ','
    & $test @options -ProjectPath $project -ProjectDocument @($reference, $sharedReference)
    if (((Get-FileHash -LiteralPath $mergedPaths).Hash -join ',') -ne $exceptionOnlyBefore -or
        @(Get-ChildItem -LiteralPath $project -File -Force -Recurse).Count -ne 3) {
        throw 'The read-only test changed the exception-only fixture.'
    }
    'EXCEPTION_ONLY_AGENTS_ONBOARDING_OK'

    'CASE broken-reference'
    Remove-Item -LiteralPath $guide
    $shell = [Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
    $failure = & {
        $ErrorActionPreference = 'Continue'
        $PSNativeCommandUseErrorActionPreference = $false
        & $shell -NoLogo -NoProfile -NonInteractive -File $test -CliPath $CliPath -ProjectPath $project -ProjectDocument $reference 2>&1
    }
    $failureExit = $LASTEXITCODE
    $failureText = $failure -join "`n"
    $failureText
    "BROKEN_REFERENCE_EXIT=$failureExit"
    if ($failureExit -eq 0 -or $failureText -notmatch 'Missing Markdown document:' -or
        $failureText -notmatch 'contribution-rules\.md' -or $failureText -match 'PROJECT_RULES_READ_OK') {
        throw 'The broken link did not produce the expected diagnosis and nonzero exit code.'
    }
} finally {
    if ((Resolve-Path -LiteralPath $project).ProviderPath -ne $project -or
        (Get-Item -LiteralPath $project -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Unexpected fixture path: $project"
    }
    Remove-Item -LiteralPath $project -Recurse -Force
    if (Test-Path -LiteralPath $project) { throw "Fixture was not removed: $project" }
    'TEMP_PROJECT_CLEANED'
}

'WORKFLOW_LOAD_SUITE_OK'
