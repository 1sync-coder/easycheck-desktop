; Built by build.ps1 (or the GitHub Actions workflow) with Inno Setup 6.3 or newer.
#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z
#endif

[Setup]
AppId={{6E0B3C4E-5B0F-4C6B-9B67-2E7B8E3F3A11}
AppName=EasyCheck
AppVersion={#AppVersion}
AppPublisher=EasyCheck
DefaultDirName={autopf}\EasyCheck
DefaultGroupName=EasyCheck
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=EasyCheck-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\EasyCheck.exe
WizardStyle=modern
CloseApplications=force
; Shown before installing: what EasyCheck sends, and where.
InfoBeforeFile=PRIVACY.txt
AppPublisherURL=https://easycheckapp.com
AppSupportURL=https://github.com/1sync-coder/easycheck-desktop

[Files]
Source: "dist\EasyCheck.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\EasyCheck"; Filename: "{app}\EasyCheck.exe"

[Registry]
; The app writes this value itself when "Start when Windows starts" is on.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "EasyCheck"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "{app}\EasyCheck.exe"; Description: "Launch EasyCheck"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; The uninstaller can't delete a program that is still running in the tray.
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im EasyCheck.exe"; Flags: runhidden; RunOnceId: "CloseEasyCheck"

[UninstallDelete]
Type: dirifempty; Name: "{app}"
