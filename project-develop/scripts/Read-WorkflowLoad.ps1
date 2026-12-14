[CmdletBinding()]
param(
    [string]$WorkflowEntry,
    [Parameter(Mandatory)][string]$SkillEntry,
    [Parameter(Mandatory)][string]$Workspace,
    [Parameter(Mandatory)][string[]]$SkillDocument,
    [string[]]$ProjectDocument
)

$ErrorActionPreference = 'Stop'
$cwd = (Get-Location).ProviderPath
if ($cwd -ne $Workspace) { throw "Expected workspace '$Workspace', got '$cwd'." }
if (!$ProjectDocument -and @(Get-ChildItem -LiteralPath $cwd -Force).Count -ne 0) {
    throw "Expected empty workspace: $cwd"
}

function Read-Document([string]$Path) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing Markdown document: $Path" }
    $content = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 -ErrorAction Stop
    if ([string]::IsNullOrWhiteSpace($content)) { throw "Empty document: $Path" }
    if ($Path.Replace('\', '/').EndsWith('/agents/roles.json')) {
        $config = $content | ConvertFrom-Json -ErrorAction Stop
        $names = @('explorer', 'researcher', 'worker', 'architect', 'reviewer')
        if (@($config.roles.PSObject.Properties).Count -ne $names.Count) {
            throw 'Unexpected bundled workflow role count.'
        }
        foreach ($name in $names) {
            $role = $config.roles.$name
            if ([string]::IsNullOrWhiteSpace($role.model) -or
                [string]::IsNullOrWhiteSpace($role.description) -or
                [string]::IsNullOrWhiteSpace($role.instructions) -or
                $role.reasoning_effort -notin @('low', 'medium', 'high', 'xhigh', 'max', 'ultra')) {
                throw "Incomplete bundled role: $name"
            }
        }
    }
    $heading = [regex]::Match($content, '(?m)^#{1,6}[ \t]+[^\r\n]+').Value
    [pscustomobject]@{ Path = $Path; Heading = $heading; Content = $content }
}

function Read-Documents([string]$Entry, [string[]]$References) {
    $source = Read-Document $Entry
    $source
    $links = [regex]::Matches($source.Content, '(?m)\[[^\]\r\n]+\]\((<[^>\r\n]+>|[^)\r\n]+)\)')
    $targets = foreach ($link in $links) {
        [Uri]::UnescapeDataString(($link.Groups[1].Value.Trim('<', '>') -split '#', 2)[0])
    }
    foreach ($reference in $References) {
        if ([IO.Path]::IsPathRooted($reference) -or $reference -match '^[a-z][a-z0-9+.-]*:') {
            throw "Expected a relative Markdown link: $reference"
        }
        $relativePath = $reference.Replace('\', '/')
        if ($relativePath -cnotin $targets) { throw "Link '$reference' missing from '$Entry'." }
        $target = Join-Path (Split-Path -Parent $Entry) $relativePath
        Read-Document ([IO.Path]::GetFullPath($target))
    }
}

$documents = @(
    if ($WorkflowEntry) {
        Read-Documents $WorkflowEntry @(
            '../project-develop/SKILL.md',
            '../project-develop/references/skill-dispatch.md',
            '../project-develop/references/architecture-docs.md',
            '../project-develop/references/verification-assets.md',
            '../project-deploy/SKILL.md',
            'references/workflow-foundation.md',
            'references/handoff.md'
        )
    }
    Read-Documents $SkillEntry $SkillDocument
)
if ($ProjectDocument) {
    $documents += @(Read-Documents (Join-Path $cwd 'AGENTS.md') $ProjectDocument)
}

foreach ($document in ($documents | Sort-Object Path -Unique)) {
    $bytes = [Text.Encoding]::UTF8.GetBytes($document.Content)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    $record = [ordered]@{ Path = $document.Path; Heading = $document.Heading; Sha256 = $digest }
    'DOCUMENT ' + (ConvertTo-Json -InputObject $record -Compress)
}
if ($WorkflowEntry) { 'PROJECT_WORKFLOW_READ_OK' }
'PROJECT_DEVELOP_READ_OK'
if ($ProjectDocument) { 'PROJECT_RULES_READ_OK' }
