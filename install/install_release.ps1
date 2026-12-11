# Puts one built Artemis release in place: the wheel of artemis into Python 3.13, the skill and the role file associate-producer into one user's profile, the window app under the user's programs and, unless -NoTasks, the task \Orrerium\Associate producer that runs the service.
# Usage: install_release.ps1 -Config <settings file of the release pull>, which StudioPolicy's deploy\pull_release.ps1 runs as SYSTEM from the package's install folder; or install_release.ps1 -Wheels <folder> for the signed-in user
param(
    # The settings file deploy\register_task.ps1 wrote for this project: python, user, user_profile, documents and local_app_data.
    [string]$Config,
    # The Python 3.13 the package is installed into; StudioOperations' release has put studio-jobs there.
    [string]$Python,
    # The account the service runs as.
    [string]$User,
    # That account's profile folder and its local application data folder.
    [string]$UserProfile,
    [string]$LocalAppData,
    # The folder that holds the wheel of artemis; the package's own wheels folder when not given.
    [string]$Wheels,
    # Leaves the scheduled task alone, for tests\test_install_release.py.
    [switch]$NoTasks,
    # The zip of the window app; the package's own app\Artemis.zip when not given.
    [string]$AppZip
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$utf8 = New-Object Text.UTF8Encoding $false

function Write-Changed($path, $text) {
    # Writes a text file only when it is missing or holds other content, so a file that did not change keeps its date. Returns whether it wrote.
    if ((Test-Path -LiteralPath $path -PathType Leaf) -and ([IO.File]::ReadAllText($path) -ceq $text)) { return $false }
    [IO.File]::WriteAllText($path, $text, $utf8)
    return $true
}

function Assert-Exit($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed with exit $LASTEXITCODE" }
}

# Takes each value not given by name from the settings file, then from the account running this script.
if ($Config) {
    $settings = Get-Content -Raw -LiteralPath $Config | ConvertFrom-Json
    if (-not $Python) { $Python = $settings.python }
    if (-not $User) { $User = $settings.user }
    if (-not $UserProfile) { $UserProfile = $settings.user_profile }
    if (-not $LocalAppData) { $LocalAppData = $settings.local_app_data }
    foreach ($key in 'user', 'user_profile', 'local_app_data') {
        if (-not $settings.$key) { throw "$Config holds no $key. Register the project again with the deploy\register_task.ps1 of StudioPolicy 2.9.0 or later." }
    }
}
if (-not $Python) { $Python = (& py -3.13 -c 'import sys; print(sys.executable)').Trim(); Assert-Exit 'finding Python 3.13' }
if (-not $User) { $User = "$env:USERDOMAIN\$env:USERNAME" }
if (-not $UserProfile) { $UserProfile = $HOME }
if (-not $LocalAppData) { $LocalAppData = $env:LOCALAPPDATA }
if (-not $Wheels) { $Wheels = Join-Path $root 'wheels' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "$Python is not a Python program." }
# The local configuration is read from the user's folder, whichever account runs this.
$env:LOCALAPPDATA = $LocalAppData

# The version is the one the artemis wheel carries.
$own = @(Get-ChildItem -LiteralPath $Wheels -File -Filter '*.whl' | Where-Object { $_.Name -match '^artemis-(\d+\.\d+\.\d+)-' })
if ($own.Count -ne 1) { throw "$Wheels holds $($own.Count) wheels of artemis, not 1." }
$version = [regex]::Match($own[0].Name, '^artemis-(\d+\.\d+\.\d+)-').Groups[1].Value
Write-Host "Installing Artemis $version into $Python"
# Only Artemis's own wheel, with no index and no dependencies: studio-jobs, starlette and uvicorn come with StudioOperations' release.
& $Python -I -m pip install --disable-pip-version-check --quiet --no-index --no-deps --force-reinstall $own[0].FullName
Assert-Exit 'pip install'
# The local model of the knowledge index's search by meaning, from the wheels the release carries, with no index; a package already in place at a
# version fastembed accepts is kept (issue 75; JP, 2026-12-10, docs/DECISIONS.md:34).
& $Python -I -m pip install --disable-pip-version-check --quiet --no-index --find-links $Wheels fastembed==0.9.1
Assert-Exit 'pip install fastembed'

# The installed package must find studio-jobs, which it reads the studio's settings and the routine's helpers from.
$temp = Join-Path $LocalAppData 'Temp'
New-Item -ItemType Directory -Force -Path $temp | Out-Null
Push-Location $temp
try {
    $found = (& $Python -I -c 'import importlib.metadata, artemis.producer; print(importlib.metadata.version(''artemis''))').Trim()
    Assert-Exit 'importing artemis.producer'
    $local = (& $Python -I -c 'from studioissues import layout; print(open(layout.operations_file(''local''), encoding=''utf-8'').read())') -join "`n" | ConvertFrom-Json
    Assert-Exit 'reading the local configuration'
} finally {
    Pop-Location
}
if ($found -ne $version) { throw "The installed artemis is $found, not $version." }

# The skill, written where the assistant reads skills, named from the studio hooks' tool.json beside the sign-off file.
$hooks = Split-Path -Parent $local.signoff_file.Replace('/', '\')
$tool = Get-Content -Raw -LiteralPath (Join-Path $hooks 'tool.json') | ConvertFrom-Json
foreach ($skill in Get-ChildItem -LiteralPath (Join-Path $root 'skills') -Directory) {
    $text = [IO.File]::ReadAllText((Join-Path $skill.FullName 'SKILL.md'))
    $target = Join-Path $UserProfile "$($tool.user_dir)\skills\$($skill.Name)\SKILL.md"
    New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
    $wrote = Write-Changed $target $text
    if ([IO.File]::ReadAllText($target) -cne $text) { throw "$target does not hold the $($skill.Name) skill." }
    Write-Host "Skill $($skill.Name) $(if ($wrote) { 'written to' } else { 'unchanged at' }) $target"
}

# The agent's role file, kept in this repository and written where the assistant reads agent definitions, so the role Artemis answers under is the one this release carries (issue 76; The Twelve-Factor App, I Codebase).
foreach ($agent in Get-ChildItem -LiteralPath (Join-Path $root 'agents') -Filter '*.md' -File) {
    $text = [IO.File]::ReadAllText($agent.FullName)
    $target = Join-Path $UserProfile "$($tool.user_dir)\agents\$($agent.Name)"
    New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
    $wrote = Write-Changed $target $text
    if ([IO.File]::ReadAllText($target) -cne $text) { throw "$target does not hold the $($agent.BaseName) role file." }
    Write-Host "Role file $($agent.BaseName) $(if ($wrote) { 'written to' } else { 'unchanged at' }) $target"
}

# The window app. Each version is unpacked into a folder of its own and the folder `current` is pointed at it, as Squirrel installs keep 1 folder per version, so an open window never blocks an install: it goes on running its own version and the next start runs the new one.
if (-not $AppZip) { $AppZip = Join-Path $root 'app\Artemis.zip' }
if (-not (Test-Path -LiteralPath $AppZip -PathType Leaf)) { throw "The window app $AppZip is missing from the package." }
$appName = [IO.Path]::GetFileNameWithoutExtension($AppZip)
$apps = Join-Path $LocalAppData "Programs\$appName"
$target = Join-Path $apps $version
if (-not (Test-Path -LiteralPath "$target\$appName.exe" -PathType Leaf)) {
    $part = "$target.part"
    if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Recurse -Force }
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $apps | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($AppZip, $part)
    Move-Item -LiteralPath $part -Destination $target
}
if (-not (Test-Path -LiteralPath "$target\$appName.exe" -PathType Leaf)) { throw "$target\$appName.exe is missing after unpacking $AppZip." }
# `current` is a junction, which needs no administrator and which rmdir removes without touching the version it names.
$current = Join-Path $apps 'current'
if (Test-Path -LiteralPath $current) { & cmd.exe /c rmdir "$current"; Assert-Exit 'removing the earlier current folder' }
& cmd.exe /c mklink /J "$current" "$target" | Out-Null
Assert-Exit 'pointing the current folder at the new version'
if (-not (Test-Path -LiteralPath "$current\$appName.exe" -PathType Leaf)) { throw "$current does not lead to $appName.exe." }
# The Start menu entry starts the app through `current`, so it holds across releases; the program carries its own icon.
$menu = Join-Path $UserProfile 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs'
New-Item -ItemType Directory -Force -Path $menu | Out-Null
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $menu "$appName.lnk"))
$link.TargetPath = "$current\$appName.exe"
$link.Arguments = ''
$link.WorkingDirectory = $current
$link.IconLocation = "$current\$appName.exe,0"
$link.Description = 'The associate producer of the studio'
$link.Save()
if (-not (Test-Path -LiteralPath (Join-Path $menu "$appName.lnk") -PathType Leaf)) { throw "The Start menu entry $menu\$appName.lnk was not written." }
# An earlier version is removed once no window runs it; one whose program is open is left whole for the next install.
foreach ($old in Get-ChildItem -LiteralPath $apps -Directory | Where-Object { $_.Name -match '^\d+\.\d+\.\d+(\.part)?$' -and $_.Name -ne $version }) {
    $program = Join-Path $old.FullName "$appName.exe"
    try {
        if (Test-Path -LiteralPath $program -PathType Leaf) { [IO.File]::Open($program, 'Open', 'ReadWrite', 'None').Close() }
        Remove-Item -LiteralPath $old.FullName -Recurse -Force -ErrorAction Stop
        Write-Host "Window app $($old.Name) removed"
    } catch {
        Write-Host "Window app $($old.Name) is open and stays until the next install"
    }
}
Write-Host "Window app $appName $version installed to $target; the Start menu entry and $current lead to it"

if ($NoTasks) { Write-Host 'The scheduled task is left as it is'; exit 0 }

# Registers the task that runs the service from the user's sign-in on, then starts the service again so it runs the version just installed. The service of StudioOperations 1.26.0 and earlier, `studio_jobs.producer`, is stopped as well, and the new one moves its data folder at its first start.
$pyw = (Get-Command pyw.exe -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $pyw -Argument '-3.13 -m artemis service' -WorkingDirectory $temp
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
# Task Scheduler restarts a task only when it fails to start, not when its program ends later (issue 63), so the sign-in trigger also repeats every 5 minutes with no end: with -MultipleInstances IgnoreNew a running service is left alone and a stopped one starts again (Microsoft Learn, Task Scheduler, "Repetition" and "MultipleInstancesPolicy").
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$trigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition
Register-ScheduledTask -TaskPath '\Orrerium\' -TaskName 'Associate producer' -Action $action -Trigger $trigger -Principal $principal -Settings $taskSettings -Description 'Runs Artemis, the associate producer service: serves its page on this PC and runs the supervisor''s passes.' -Force | Out-Null
if (-not (Get-ScheduledTask -TaskPath '\Orrerium\' -TaskName 'Associate producer' -ErrorAction SilentlyContinue)) { throw 'The scheduled task \Orrerium\Associate producer was not registered.' }
Stop-ScheduledTask -TaskPath '\Orrerium\' -TaskName 'Associate producer' -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -like '*studio_jobs.producer service*' -or $_.CommandLine -like '*-m artemis service*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false }
# The task starts only while its user is signed in; with no one signed in it starts at the next sign-in.
try { Start-ScheduledTask -TaskPath '\Orrerium\' -TaskName 'Associate producer' -ErrorAction Stop } catch { Write-Host "The service starts at the next sign-in: $($_.Exception.Message)" }
Write-Host 'Scheduled task \Orrerium\Associate producer registered and started: py -3.13 -m artemis service from sign-in on'
exit 0
