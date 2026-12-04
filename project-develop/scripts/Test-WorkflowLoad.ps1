[CmdletBinding(DefaultParameterSetName = 'Standalone')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Project')][string]$ProjectPath,
    [Parameter(Mandatory, ParameterSetName = 'Project')][string[]]$ProjectDocument,
    [string[]]$SkillDocument = @(
        'references/skill-dispatch.md',
        'product-dev-rules/docs/agents/workflow.md',
        'product-dev-rules/docs/agents/issue-tracker.md',
        'product-dev-rules/docs/agents/roles.md',
        'agents/roles.json'
    ),
    [string]$CliPath = 'codex.cmd',
    [string]$Model,
    [ValidateSet('project-workflow', 'project-develop')][string]$SkillName = 'project-workflow'
)

$ErrorActionPreference = 'Stop'
$cli = (Get-Command $CliPath -CommandType Application -ErrorAction Stop).Source
$reader = Join-Path $PSScriptRoot 'Read-WorkflowLoad.ps1'
$skillEntry = Join-Path (Split-Path -Parent $PSScriptRoot) 'SKILL.md'
$workflowEntry = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../project-workflow/SKILL.md'))
$standalone = $PSCmdlet.ParameterSetName -eq 'Standalone'
if ($standalone) {
    $workspace = Join-Path ([IO.Path]::GetTempPath()) ('project-workflow-empty-' + [guid]::NewGuid().ToString('N'))
    $null = New-Item -ItemType Directory -Path $workspace
} else {
    $workspace = (Resolve-Path -LiteralPath $ProjectPath).ProviderPath
}

function Format-Literals([string[]]$Values) {
    ($Values | ForEach-Object { "'" + $_.Replace("'", "''") + "'" }) -join ','
}

$testCommand = '& {0} -WorkflowEntry {1} -SkillEntry {2} -Workspace {3} -SkillDocument {4}' -f
    (Format-Literals $reader), (Format-Literals $workflowEntry), (Format-Literals $skillEntry), (Format-Literals $workspace), (Format-Literals $SkillDocument)
if (!$standalone) { $testCommand += ' -ProjectDocument ' + (Format-Literals $ProjectDocument) }

$prompt = ('Invoke the user-level ${0} skill for loading verification only.' -f $SkillName) + [Environment]::NewLine
$prompt += @'
Run the following single PowerShell command verbatim. The bundled reader reads
the entry documents and resolves the selected Markdown links. Report the
command result and stop. Do not use search tools, edit files or continue the workflow.

'@
$prompt += $testCommand
$cliArgs = @('-C', $workspace, '-a', 'never', '-c', 'windows.sandbox="elevated"',
    'exec', '--ephemeral', '--sandbox', 'read-only', '--json', '--skip-git-repo-check')
if ($Model) { $cliArgs += @('-m', $Model) }
$cliArgs += '-'

Push-Location -LiteralPath $workspace
try {
    $expected = @(& ([scriptblock]::Create($testCommand)))
    $originalEncoding = [Console]::OutputEncoding
    $originalInputEncoding = $OutputEncoding
    $desktopContext = @{}
    try {
        # The standalone npm CLI has no desktop package identity for the registered provisioning service.
        if ([IO.Path]::GetExtension($cli) -in '.cmd', '.bat') {
            foreach ($name in 'CODEX_WINDOWS_REGISTERED_CORE','CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                              'CODEX_APP_RUNTIME_CLI_PATH','CODEX_APP_TOOLS_PIPE_PATH','CODEX_SHELL',
                              'CODEX_INTERNAL_ORIGINATOR_OVERRIDE') {
                $value = [Environment]::GetEnvironmentVariable($name)
                if ($null -ne $value) {
                    $desktopContext[$name] = $value
                    [Environment]::SetEnvironmentVariable($name, $null)
                }
            }
        }
        $OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $events = @($prompt | & $cli @cliArgs | ForEach-Object {
            $_ | ConvertFrom-Json -ErrorAction Stop
        })
        $cliExit = $LASTEXITCODE
    } finally {
        foreach ($name in $desktopContext.Keys) {
            [Environment]::SetEnvironmentVariable($name, $desktopContext[$name])
        }
        [Console]::OutputEncoding = $originalEncoding
        $OutputEncoding = $originalInputEncoding
    }

    $commands = @($events | Where-Object {
        $_.type -eq 'item.completed' -and $_.item.type -eq 'command_execution'
    } | ForEach-Object { $_.item })
    $otherTools = @($events | Where-Object {
        $_.type -eq 'item.completed' -and $_.item.type -match 'tool_call|web_search|file_change'
    })
    foreach ($command in $commands) {
        "POWERSHELL_EXIT=$($command.exit_code)"
        $command.aggregated_output
    }
    "CLI_EXIT=$cliExit"
    if ($cliExit -ne 0) {
        $errors = $events | Where-Object { $_.type -in @('error', 'turn.failed') } | ConvertTo-Json -Depth 8 -Compress
        throw "Codex CLI failed: $errors"
    }
    if ($commands.Count -ne 1 -or $otherTools.Count -ne 0 -or
        $commands[0].status -ne 'completed' -or $commands[0].exit_code -ne 0 -or
        $commands[0].command -notmatch 'Read-WorkflowLoad\.ps1') {
        throw 'Expected exactly one successful PowerShell reader command and no other tool calls.'
    }
    $actual = @($commands[0].aggregated_output -split '\r?\n' | Where-Object { $_ })
    if (($actual -join "`n") -cne ($expected -join "`n")) {
        throw 'PowerShell output differs from the expected document paths, headings, hashes or success markers.'
    }
    if ($standalone -and @(Get-ChildItem -LiteralPath $workspace -Force).Count -ne 0) {
        throw "Workspace changed during the read-only test: $workspace"
    }
} finally {
    Pop-Location
    if ($standalone -and @(Get-ChildItem -LiteralPath $workspace -Force).Count -eq 0) {
        Remove-Item -LiteralPath $workspace
    }
}
