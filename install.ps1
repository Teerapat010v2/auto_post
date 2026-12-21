# ติดตั้ง GuruAuto AI Automation ลงเครื่อง (ดับเบิลคลิก install.cmd)
# โปรแกรมอยู่ใน %LOCALAPPDATA%\AIContent\app  ข้อมูล/รูป/การตั้งค่าอยู่ใน %LOCALAPPDATA%\AIContent\data  จึงอัปเดตหรือติดตั้งซ้ำได้โดยข้อมูลไม่หาย
$ErrorActionPreference = 'Continue'
$repo = if ($env:AIC_REPO) { $env:AIC_REPO } else { 'https://github.com/Teerapat010v2/auto_post.git' }
$base = Join-Path $env:LOCALAPPDATA 'AIContent'
$app = Join-Path $base 'app'

function Stop-Here($m) { Write-Host "`n$m" -ForegroundColor Red; if (-not $env:AIC_NOPAUSE) { Read-Host 'กด Enter เพื่อปิด' }; exit 1 }
function Find-Git {
    $c = Get-Command git -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in "$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe") { if (Test-Path $p) { return $p } }
}
$name = 'GuruAuto AI Automation'
function New-Link($dir, $title) {
    $exe = "$app\GuruAuto.exe"
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $dir "$title.lnk"))
    $s.TargetPath = $(if (Test-Path $exe) { $exe } else { "$app\start.cmd" }); $s.WorkingDirectory = $app; $s.WindowStyle = 7; $s.IconLocation = "$app\guruauto.ico"; $s.Description = $name; $s.Save()
}
function Remove-OldLink($dir, $title) {      # shortcuts from the old name "AI Content": ours only (they point at this start.cmd)
    $f = Join-Path $dir "$title.lnk"
    if ((Test-Path $f) -and (New-Object -ComObject WScript.Shell).CreateShortcut($f).TargetPath -eq "$app\start.cmd") { Remove-Item -LiteralPath $f }
}

Write-Host "== ติดตั้ง $name ==" -ForegroundColor Cyan
$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python -ErrorAction SilentlyContinue }
$ok = if ($py) { @(& $py.Source -c "import sys;print(int(sys.version_info>=(3,10)))" 2>$null)[-1] }      # last line: a launcher may print a first-run notice before it
if ($ok -ne '1') { Stop-Here 'ไม่พบ Python 3.10 ขึ้นไป ติดตั้งจาก https://www.python.org/downloads/ (ติ๊ก Add python.exe to PATH) แล้วดับเบิลคลิก install.cmd ใหม่' }

$git = Find-Git
if (-not $git -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host 'กำลังติดตั้ง Git (อาจมีหน้าต่างขออนุญาต กด Yes)...'
    winget install --id Git.Git -e --silent --accept-source-agreements --accept-package-agreements
    $git = Find-Git
}
if (-not $git) { Stop-Here 'ไม่พบ Git ติดตั้งจาก https://git-scm.com/download/win แล้วดับเบิลคลิก install.cmd ใหม่' }

New-Item -ItemType Directory -Force $base | Out-Null
if (Test-Path "$app\.git") {
    Write-Host 'พบโปรแกรมที่ติดตั้งไว้แล้ว กำลังอัปเดต (ข้อมูลของคุณไม่ถูกแตะ)...'
    & $git -C $app pull --ff-only
    if ($LASTEXITCODE) { Stop-Here 'อัปเดตไม่สำเร็จ (อาจแก้ไฟล์โปรแกรมไว้เอง หรือยังไม่ได้ล็อกอิน GitHub) ข้อมูลเดิมยังอยู่ครบ' }
} else {
    Write-Host 'กำลังดาวน์โหลดโปรแกรม (ถ้ามีหน้าต่างให้ล็อกอิน GitHub ให้ล็อกอิน)...'
    & $git clone $repo $app
    if ($LASTEXITCODE) { Stop-Here 'ดาวน์โหลดไม่สำเร็จ ตรวจอินเทอร์เน็ตและการล็อกอิน GitHub แล้วลองใหม่' }
}

$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'      # .NET Framework ships with Windows: no download needed
if (Test-Path $csc) {
    & $csc /nologo /target:winexe "/win32icon:$app\guruauto.ico" "/out:$app\GuruAuto.exe" "$app\launcher.cs" | Out-Null
    if ($LASTEXITCODE) { Write-Host 'สร้าง GuruAuto.exe ไม่สำเร็จ ใช้ไอคอนแบบลัดไปที่ start.cmd แทน' -ForegroundColor Yellow }
}
$desk = if ($env:AIC_LNKDIR) { $env:AIC_LNKDIR } else { [Environment]::GetFolderPath('Desktop') }
$progs = if ($env:AIC_LNKDIR) { $env:AIC_LNKDIR } else { [Environment]::GetFolderPath('Programs') }
$start = if ($env:AIC_LNKDIR) { $env:AIC_LNKDIR } else { [Environment]::GetFolderPath('Startup') }
foreach ($d in $desk, $progs) { Remove-OldLink $d 'AI Content' }
Remove-OldLink $start 'AI Content (auto)'
New-Link $desk $name
New-Link $progs $name      # Start menu: search "GuruAuto"
$auto = $env:AIC_AUTOSTART
if (-not $auto) { $auto = Read-Host 'ให้เปิดโปรแกรมอัตโนมัติเมื่อเปิดเครื่องไหม (ตั้งเวลาโพสต์ต้องเปิดโปรแกรมค้างไว้) [y/N]' }
if ($auto -match '^(y|1)') { New-Link $start "$name (auto)" }

Write-Host "`nติดตั้งเสร็จแล้ว" -ForegroundColor Green
Write-Host "  โปรแกรม: $app"
Write-Host "  ข้อมูลและการตั้งค่า (ไม่หายเมื่ออัปเดต): $base\data"
Write-Host "  เปิดใช้: ไอคอน 'GuruAuto AI Automation' (GuruAuto.exe) บนเดสก์ท็อป   อัปเดต: ตั้งค่า > อัปเดตโปรแกรม"
if (-not $env:AIC_NOLAUNCH) { Start-Process "$app\start.cmd" -WorkingDirectory $app }
