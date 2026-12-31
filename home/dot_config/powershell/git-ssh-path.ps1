# `ssh.exe` を Git for Windows 同梱の OpenSSH にする。
#
# Windows 標準の OpenSSH (9.5) は耐量子の鍵交換を持たないので、古典方式を拒むサーバに入れない。
# `Git\usr\bin` を PATH に足すと find.exe / sort.exe などが隠れるので、ssh.exe などの中継 (scoop の shim)
# だけを置いた専用ディレクトリを、PATH の先頭に足す。中継は run_after_346_git_ssh_shim.ps1 が作る。
# 戻すときは、ユーザー環境変数 DOTFILES_GIT_SSH=0 を設定して、アプリを起動し直す。
# see docs/spec/shell.md#powershellプロファイル
function Add-GitSshPathEntry {
  $directory = [System.IO.Path]::Combine($env:USERPROFILE, '.local', 'share', 'git-ssh-shim')
  # 親から引き継いだ分を先に外す (opt-out や Git の削除を、入れ子のシェルにも効かせる)
  $env:Path = (@($env:Path -split ';') -ne $directory) -join ';'
  if ($env:DOTFILES_GIT_SSH -eq '0') { return }
  $config = [System.IO.Path]::Combine($directory, 'ssh.shim')
  if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($directory, 'ssh.exe'))) { return }
  if (-not [System.IO.File]::Exists($config)) { return }
  # 中継先 (`path = "..."`) が消えていたら足さず、Windows 標準の ssh のままにする
  $parts = [System.IO.File]::ReadAllText($config).Split([char]34)
  if ($parts.Length -lt 2 -or -not [System.IO.File]::Exists($parts[1])) { return }
  $env:Path = "$directory;$env:Path"
}
