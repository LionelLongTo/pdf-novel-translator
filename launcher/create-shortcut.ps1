# Tạo shortcut "NovelTrans" ngoài Desktop (và trong menu Start) chạy launcher\NovelTrans.ps1, có icon riêng.
# Chạy lại file này nếu bạn chuyển thư mục dự án đi chỗ khác.
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Script = Join-Path $Root 'launcher\NovelTrans.ps1'
$Icon = Join-Path $Root 'launcher\noveltrans.ico'
$shell = New-Object -ComObject WScript.Shell

$places = @(
    [Environment]::GetFolderPath('Desktop'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) '')
)
foreach ($dir in $places) {
    $link = $shell.CreateShortcut((Join-Path $dir 'NovelTrans.lnk'))
    # Gọi thẳng PowerShell (không qua .bat) để Ctrl+C / đóng cửa sổ không hỏi "Terminate batch job"
    $link.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $link.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Script`""
    $link.WorkingDirectory = $Root
    $link.IconLocation = "$Icon,0"
    $link.WindowStyle = 7   # cửa sổ dòng lệnh thu nhỏ xuống thanh tác vụ
    $link.Description = 'NovelTrans - Dịch tiểu thuyết bằng AI'
    $link.Save()
    Write-Host "Đã tạo: $(Join-Path $dir 'NovelTrans.lnk')"
}
