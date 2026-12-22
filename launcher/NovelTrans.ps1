# NovelTrans - khởi động backend + frontend bằng một cú nhấp
# - Chạy backend (python main.py) và frontend (npm run dev) trong chính cửa sổ này, log ghi ra thư mục logs\
# - Chờ hai server sẵn sàng rồi mở trình duyệt
# - Đóng cửa sổ này (hoặc nhấn Ctrl+C) là tắt cả hai
# Nếu hai server đã chạy sẵn thì chỉ mở trình duyệt.

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Host.UI.RawUI.WindowTitle = 'NovelTrans'

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$FrontendDir = if ($env:NOVELTRANS_FE_DIR) { $env:NOVELTRANS_FE_DIR } else { Join-Path (Split-Path -Parent $Root) 'pdf converter FE' }
$LogDir = Join-Path $Root 'logs'
$AppUrl = 'http://localhost:3000'
$BackendPort = 8000
$FrontendPort = 3000

function Write-Step([string]$Text, [string]$Color = 'Gray') {
    Write-Host ("  " + $Text) -ForegroundColor $Color
}

function Test-Port([int]$Port) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Stop-Tree($Proc) {
    if ($Proc -and -not $Proc.HasExited) {
        & taskkill.exe /PID $Proc.Id /T /F 2>$null | Out-Null
    }
}

function Show-LogTail([string]$Path) {
    if (Test-Path $Path) {
        Write-Step "--- 15 dòng cuối của $Path ---" 'DarkYellow'
        Get-Content $Path -Tail 15 | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
    }
}

Write-Host ''
Write-Host '  NOVELTRANS  ' -BackgroundColor DarkBlue -ForegroundColor White -NoNewline
Write-Host '  Dịch tiểu thuyết bằng AI' -ForegroundColor Yellow
Write-Host ''

# Đã chạy sẵn: chỉ mở trình duyệt
if ((Test-Port $BackendPort) -and (Test-Port $FrontendPort)) {
    Write-Step 'Backend và frontend đang chạy sẵn, mở trình duyệt...' 'Green'
    Start-Process $AppUrl
    Start-Sleep -Seconds 2
    exit 0
}

foreach ($check in @(@{ Name = 'python'; Hint = 'Cài Python và thêm vào PATH.' }, @{ Name = 'npm.cmd'; Hint = 'Cài Node.js và thêm vào PATH.' })) {
    if (-not (Get-Command $check.Name -ErrorAction SilentlyContinue)) {
        Write-Step "Không tìm thấy $($check.Name). $($check.Hint)" 'Red'
        Read-Host '  Nhấn Enter để đóng'
        exit 1
    }
}
if (-not (Test-Path (Join-Path $FrontendDir 'package.json'))) {
    Write-Step "Không thấy thư mục frontend: $FrontendDir" 'Red'
    Write-Step 'Đặt biến môi trường NOVELTRANS_FE_DIR trỏ tới thư mục frontend nếu bạn đã chuyển nó đi chỗ khác.' 'Red'
    Read-Host '  Nhấn Enter để đóng'
    exit 1
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$beOut = Join-Path $LogDir "backend-$stamp.log"
$beErr = Join-Path $LogDir "backend-$stamp.err.log"
$feOut = Join-Path $LogDir "frontend-$stamp.log"
$feErr = Join-Path $LogDir "frontend-$stamp.err.log"

$backend = $null
$frontend = $null
try {
    if (Test-Port $BackendPort) {
        Write-Step "Cổng $BackendPort đã có backend chạy sẵn, dùng lại." 'DarkYellow'
    } else {
        Write-Step 'Đang khởi động backend (cổng 8000)...'
        $env:PYTHONIOENCODING = 'utf-8'
        # Tắt chế độ tự khởi động lại khi sửa code: trên Windows uvicorn khởi động lại bằng cách gửi Ctrl+C
        # cho cả cửa sổ dòng lệnh, sẽ tắt luôn frontend và chính script này.
        $env:DEBUG = 'False'
        $backend = Start-Process -FilePath 'python' -ArgumentList 'main.py' -WorkingDirectory $Root `
            -NoNewWindow -PassThru -RedirectStandardOutput $beOut -RedirectStandardError $beErr
    }

    if (Test-Port $FrontendPort) {
        Write-Step "Cổng $FrontendPort đã có frontend chạy sẵn, dùng lại." 'DarkYellow'
    } else {
        Write-Step 'Đang khởi động frontend (cổng 3000)...'
        $frontend = Start-Process -FilePath 'npm.cmd' -ArgumentList 'run', 'dev' -WorkingDirectory $FrontendDir `
            -NoNewWindow -PassThru -RedirectStandardOutput $feOut -RedirectStandardError $feErr
    }

    # Chờ cả hai cổng mở (tối đa 90 giây)
    $deadline = (Get-Date).AddSeconds(90)
    while (-not ((Test-Port $BackendPort) -and (Test-Port $FrontendPort))) {
        if ($backend -and $backend.HasExited) { throw 'Backend dừng ngay khi khởi động.' }
        if ($frontend -and $frontend.HasExited) { throw 'Frontend dừng ngay khi khởi động.' }
        if ((Get-Date) -gt $deadline) { throw 'Quá 90 giây mà server chưa sẵn sàng.' }
        Start-Sleep -Milliseconds 700
    }

    Write-Step 'Sẵn sàng! Đang mở trình duyệt...' 'Green'
    Start-Process $AppUrl
    Write-Host ''
    Write-Step "App: $AppUrl" 'Cyan'
    Write-Step "Log: $LogDir" 'DarkGray'
    Write-Host ''
    Write-Step 'Giữ cửa sổ này mở trong lúc dùng app (có thể thu nhỏ).' 'Yellow'
    Write-Step 'Đóng cửa sổ này hoặc nhấn Ctrl+C để tắt NovelTrans.' 'Yellow'
    Write-Host ''

    # Theo dõi: nếu một server tự dừng thì báo và tắt server còn lại
    while ($true) {
        if ($backend -and $backend.HasExited) { throw 'Backend đã dừng.' }
        if ($frontend -and $frontend.HasExited) { throw 'Frontend đã dừng.' }
        Start-Sleep -Seconds 2
    }
}
catch {
    Write-Host ''
    Write-Step "Lỗi: $($_.Exception.Message)" 'Red'
    if ($backend) { Show-LogTail $beErr }
    if ($frontend) { Show-LogTail $feErr }
    Read-Host '  Nhấn Enter để đóng'
}
finally {
    Write-Step 'Đang tắt NovelTrans...' 'DarkGray'
    Stop-Tree $frontend
    Stop-Tree $backend
}
