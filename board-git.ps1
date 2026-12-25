<#
.SYNOPSIS
Takes commits from the machine with the board and hands commits in, for all repositories at once. See "Several repositories" in README.md.
.DESCRIPTION
Settings are in schat-remote.json beside this file (or SCHAT_REMOTE): "to", "key", "knownHosts" and "ssh" as for schat-remote.mjs, and
"repositories", the folder here of each name on the board: { "OpenDevelop": "C:/work/OpenDevelop" }. Optional is "keep", the files with
settings of this machine that stay changed: { "OpenDevelop": [ "global.json" ] }. Changes no file in a working folder, except with 'use',
and no setting of Git. Works in Windows PowerShell 5.1 and in pwsh.

  board-git.ps1 fetch                        all repositories, into the remote branches board/*
  board-git.ps1 state                        what each folder is at, compared with the board's branch of the same work
  board-git.ps1 use OpenDevelop 1a2b3c4      check that commit out, and the submodules at the commits it names
  board-git.ps1 use OpenDevelop snapshot/440 the uncommitted files that task 440 asks to check, in the submodules as well
  board-git.ps1 push 372 sharpdbg,OpenDevelop   hand in HEAD of these as the branch 372; the same name ties them together
#>
param(
	[Parameter(Mandatory)] [ValidateSet('fetch', 'state', 'use', 'push')] [string] $Action,
	[string] $What,
	[string[]] $More
)
$ErrorActionPreference = 'Stop'
$file = if ($env:SCHAT_REMOTE) { $env:SCHAT_REMOTE } else { Join-Path $PSScriptRoot 'schat-remote.json' }
$settings = Get-Content -Raw -Encoding UTF8 $file | ConvertFrom-Json
$folders = [ordered]@{}
foreach ($entry in $settings.repositories.PSObject.Properties) { $folders[$entry.Name] = $entry.Value }
if ($folders.Count -eq 0) { throw "$file names no repositories." }
$ssh = "'$($settings.ssh)' -T -i '$($settings.key)' -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=schat-board" +
	" -o UserKnownHostsFile='$($settings.knownHosts)' -o ConnectTimeout=10"

function Invoke-Git([string] $Name, [string[]] $Arguments) {
	# Git writes progress to standard error, which Windows PowerShell takes for a failure
	$ErrorActionPreference = 'Continue'
	$output = & git -C $folders[$Name] -c "core.sshCommand=$ssh" -c 'ssh.variant=ssh' @Arguments 2>&1 | ForEach-Object { "$_" }
	if ($LASTEXITCODE -ne 0) { throw "${Name}: git $($Arguments[0]) failed: $($output -join "`n")" }
	$output
}
function Get-Url([string] $Name) { "ssh://$($settings.to)/$Name" }
function Update-FromBoard([string] $Name) {
	Invoke-Git $Name @('fetch', '--quiet', '--prune', '--no-tags', '--no-recurse-submodules', (Get-Url $Name), '+refs/heads/*:refs/remotes/board/*',
		'+refs/snapshots/*:refs/remotes/board/snapshot/*') | Out-Null
}
function Assert-Clean([string] $Name, [string[]] $Keep) {
	$changed = @(Invoke-Git $Name @('-c', 'core.quotePath=false', 'diff', '--name-only', '--ignore-submodules=all', 'HEAD') | Where-Object { $Keep -cnotcontains $_ })
	if ($changed) { throw "$Name has changes that are not committed: $($changed -join ', ')." }
}
function Assert-Known([string] $Name) { if (-not $folders.Contains($Name)) { throw "'$Name' is not in $file. It names: $($folders.Keys -join ', ')." } }

switch ($Action) {
	'fetch' {
		$failed = @()
		foreach ($name in $folders.Keys) {
			try { Update-FromBoard $name; "$name fetched" } catch { $failed += $name; "$_" }
		}
		if ($failed) { throw "Not fetched: $($failed -join ', ')." }
	}
	'state' {
		foreach ($name in $folders.Keys) {
			$head = Invoke-Git $name @('log', '-1', '--format=%h %s')
			$changed = @(Invoke-Git $name @('status', '--porcelain', '--untracked-files=no')).Count
			$branches = @(Invoke-Git $name @('for-each-ref', '--format=%(refname:short)', 'refs/remotes/board'))
			$main = 'opendevelop', 'openavalon', 'master', 'main' | Where-Object { $branches -contains "board/$_" } | Select-Object -First 1
			$distance = if ($main) {
				$behind, $ahead = (Invoke-Git $name @('rev-list', '--left-right', '--count', "board/$main...HEAD")) -split '\s+'
				"$ahead ahead of and $behind behind board/$main"
			} else { 'never fetched from the board' }
			"$name  $head  ($distance$(if ($changed) { ", $changed changed files" }))"
		}
	}
	'use' {
		$name = $What; $commit = "$($More | Select-Object -First 1)"
		if (-not $commit) { throw 'Give a repository and a commit.' }
		Assert-Known $name
		$keep = @($settings.keep.$name | Where-Object { $_ })
		Assert-Clean $name $keep
		Update-FromBoard $name
		$snapshot = if ($commit -match '^snapshot/\d+$') { "refs/remotes/board/$commit" }
		$root = (Resolve-Path $folders[$name]).Path
		$submodules = @($folders.Keys | Where-Object { $_ -ne $name -and (Test-Path $folders[$_]) -and (Resolve-Path $folders[$_]).Path.StartsWith($root + [IO.Path]::DirectorySeparatorChar) })
		foreach ($submodule in $submodules) {
			Assert-Clean $submodule
			Update-FromBoard $submodule # so that a commit that is not public yet is there
		}
		# Put back as a change, not as whole files: the commit can have a newer pin in the same file
		$kept = $keep -and @(Invoke-Git $name (@('diff', '--name-only', 'HEAD', '--') + $keep)).Count
		if ($kept) { Invoke-Git $name (@('stash', 'push', '--quiet', '-m', 'board-git: settings of this machine', '--') + $keep) | Out-Null }
		try {
			Invoke-Git $name @('checkout', '--quiet', '--detach', $(if ($snapshot) { $snapshot } else { $commit })) | Out-Null
			Invoke-Git $name @('submodule', '--quiet', 'update', '--init') | Out-Null
			if ($snapshot) {
				foreach ($submodule in $submodules) {
					if (Invoke-Git $submodule @('for-each-ref', $snapshot)) { Invoke-Git $submodule @('checkout', '--quiet', '--detach', $snapshot) | Out-Null }
				}
			}
		} finally {
			if ($kept) {
				try { Invoke-Git $name @('stash', 'pop', '--quiet') | Out-Null }
				catch { throw "$name is at the commit, but the settings of this machine do not fit into it. They are in 'git stash list'; put them in by hand. $_" }
			}
		}
		"$name is at $(Invoke-Git $name @('log', '-1', '--format=%h %s'))"
	}
	'push' {
		if ($What -notmatch '^[\w][\w./-]*$') { throw 'Give the name of the branch, such as the number of the task.' }
		$names = @($More | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
		if (-not $names) { throw 'Name the repositories to hand in.' }
		$names | ForEach-Object { Assert-Known $_ }
		foreach ($name in $names) {
			Invoke-Git $name @('push', '--quiet', (Get-Url $name), "HEAD:refs/heads/$What") | Out-Null
			"$name $(Invoke-Git $name @('log', '-1', '--format=%h %s')) is handed in as $What"
		}
	}
}
