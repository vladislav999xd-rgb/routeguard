[CmdletBinding()]
param(
    [string]$SshUser = 'a1239227',
    [string]$SshHost = 'irbitdp.ru',
    [int]$Port = 22,
    [string]$KeyPath = (Join-Path $env:USERPROFILE '.ssh\routeguard_sprinthost_ed25519')
)
$ErrorActionPreference = 'Stop'
if ($SshUser -notmatch '^[a-zA-Z0-9._-]+$' -or $SshHost -notmatch '^[a-zA-Z0-9.-]+$') { throw 'Invalid SSH destination.' }
if (-not (Test-Path -LiteralPath $KeyPath -PathType Leaf)) { throw 'SSH key is missing.' }
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
& (Join-Path $PSScriptRoot 'build_release.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Release build failed.' }
$archive = Join-Path $root 'release\medmarshrut-production.zip'
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
$connection = "${SshUser}@${SshHost}"
$sshArgs = @('-i', $KeyPath, '-p', $Port, '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes')
& ssh.exe @sshArgs $connection 'umask 077; mkdir -p "$HOME/domains/irbitdp.ru/routeguard_releases/incoming"'
if ($LASTEXITCODE -ne 0) { throw 'Could not create private staging directory.' }
$remotePath = "domains/irbitdp.ru/routeguard_releases/incoming/$hash.zip"
& scp.exe -i $KeyPath -P $Port -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o BatchMode=yes $archive "${connection}:$remotePath"
if ($LASTEXITCODE -ne 0) { throw 'Private release upload failed.' }
$verify = 'cd "$HOME/domains/irbitdp.ru/routeguard_releases/incoming" && chmod 600 "' + $hash + '.zip" && echo "' + $hash + '  ' + $hash + '.zip" | sha256sum -c - && unzip -tq "' + $hash + '.zip" >/dev/null'
& ssh.exe @sshArgs $connection $verify
if ($LASTEXITCODE -ne 0) { throw 'Private release verification failed.' }
Write-Host "Private release staged and verified: $hash"
Write-Host 'The live site and database were not changed. Cutover requires a separate approved action.'
