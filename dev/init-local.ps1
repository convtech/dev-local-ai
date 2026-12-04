# สร้างไฟล์ตั้งค่าเฉพาะเครื่องนี้ของ Asterisk (ไม่ commit):
#   dev/asterisk/sip_local_nat.conf    IP ของเครื่อง host + localnet (Docker NAT ต้องประกาศ ไม่งั้นโทรติดแต่ไม่มีเสียง)
#   dev/asterisk/sip_local_peers.conf  peer ทดสอบ 1001 พร้อมรหัสผ่านสุ่ม
#   .\dev\init-local.ps1              → ใช้ IP ของเครือข่ายที่ต่ออยู่ตอนนี้
#   .\dev\init-local.ps1 10.0.0.5     → กำหนด IP เอง
#   .\dev\init-local.ps1 -NewPassword → สุ่มรหัสผ่าน peer ใหม่ (ปกติไม่ทับของเดิม)
# เปลี่ยนเครือข่าย (IP เปลี่ยน) → รันซ้ำแล้ว docker compose -f dev/docker-compose.yml restart asterisk
param([string]$Ip, [switch]$NewPassword)

$ErrorActionPreference = 'Stop'
$asterisk = Join-Path $PSScriptRoot 'asterisk'
$sipPort = 5064  # ต้องตรงกับพอร์ตที่ map ใน docker-compose.yml

if (-not $Ip) {
    $Ip = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
        Select-Object -First 1).IPv4Address.IPAddress
    if (-not $Ip) { throw 'หา IP ของเครือข่ายที่ต่ออยู่ไม่เจอ — ระบุเองเช่น .\dev\init-local.ps1 192.168.0.10' }
}
$prefix = (Get-NetIPAddress -IPAddress $Ip -AddressFamily IPv4).PrefixLength
$mask = ([ipaddress]([uint32]::MaxValue - [math]::Pow(2, 32 - $prefix) + 1)).IPAddressToString
$netBytes = ([ipaddress]$Ip).GetAddressBytes()
$maskBytes = ([ipaddress]$mask).GetAddressBytes()
$net = (0..3 | ForEach-Object { $netBytes[$_] -band $maskBytes[$_] }) -join '.'

$utf8 = New-Object System.Text.UTF8Encoding $false
$nat = "; สร้างโดย dev/init-local.ps1 — ห้าม commit`nexternaddr=${Ip}:${sipPort}`nexterntcpport=${sipPort}`nlocalnet=$net/$mask`n"
[IO.File]::WriteAllText((Join-Path $asterisk 'sip_local_nat.conf'), $nat, $utf8)

$peers = Join-Path $asterisk 'sip_local_peers.conf'
if ($NewPassword -or -not (Test-Path $peers)) {
    $bytes = New-Object byte[] 12
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secret = [Convert]::ToBase64String($bytes).Replace('+', 'a').Replace('/', 'b').Replace('=', '')
    $content = "; สร้างโดย dev/init-local.ps1 — ห้าม commit`n[1001](phone)`nsecret=$secret`ncallerid=`"Test 1001`" <1001>`n"
    [IO.File]::WriteAllText($peers, $content, $utf8)
    Write-Host "สร้าง peer ทดสอบ 1001 แล้ว — รหัสผ่านอยู่ในไฟล์ dev\asterisk\sip_local_peers.conf"
} else {
    Write-Host 'peer ทดสอบ 1001 มีอยู่แล้ว (ไม่ทับรหัสผ่านเดิม ใช้ -NewPassword ถ้าต้องการสุ่มใหม่)'
}
Write-Host "host IP = $Ip  (localnet $net/$mask)  SIP = ${Ip}:${sipPort} (UDP)"
