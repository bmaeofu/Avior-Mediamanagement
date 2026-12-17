Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
'=== SMBClient Operational events since 09:45 ==='
Get-WinEvent -FilterHashtable @{ LogName='Microsoft-Windows-SmbClient/Operational'; StartTime=(Get-Date '2026-12-17 09:45:00') } -ErrorAction SilentlyContinue |
  Sort-Object TimeCreated -Descending |
  Select-Object -First 40 TimeCreated, Id, LevelDisplayName, Message |
  Format-List
