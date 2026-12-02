; Inno Setup 6 script - build with:  ISCC.exe /DMyAppVersion=1.1.4 installer.iss   (build_exe.bat does it)
#define MyAppName "TurzxDash"
#ifndef MyAppVersion
  #define MyAppVersion "1.1.4"
#endif

[Setup]
AppId={{6E1F3B52-7D0C-4C61-9B7A-2F0D5D2A9C11}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=TurzxDash
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\TurzxDash.exe
SetupIconFile=assets\icon.ico
OutputDir=installer_out
OutputBaseFilename=TurzxDash-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Start TurzxDash with Windows (hidden in the system tray)"
Name: "pawnio"; Description: "Install the PawnIO sensor driver (needed for CPU temperature; needs internet)"; Flags: unchecked

[Files]
Source: "dist\TurzxDash\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\TurzxDash.exe"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\TurzxDash.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "TurzxDash"; \
  ValueData: """{app}\TurzxDash.exe"" --background"; Tasks: startup; Flags: uninsdeletevalue

[Run]
Filename: "{cmd}"; Parameters: "/c winget install PawnIO --accept-source-agreements --accept-package-agreements"; \
  Tasks: pawnio; Flags: runhidden waituntilterminated; StatusMsg: "Installing the PawnIO sensor driver..."
Filename: "{app}\TurzxDash.exe"; Description: "Launch TurzxDash"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /TN TurzxDash /F"; Flags: runhidden; RunOnceId: "DeleteStartupTask"
