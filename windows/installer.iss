; Inno Setup script for the GPMC companion installer (Windows).
; Built by windows/build.ps1:  ISCC /DAppVersion=x.y.z windows\installer.iss
; Per-user install (no admin prompt) into %LOCALAPPDATA%\Programs\GPMC.
; User data in %LOCALAPPDATA%\GPMC (accounts, photo queue) is kept on uninstall.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
; Only test builds change these, so a test install never touches a real one.
#ifndef AppIdGuid
  #define AppIdGuid "6F1C2B7E-4D5A-4E8B-9C3F-2A7D1E5B8C40"
#endif
#ifndef ShortName
  #define ShortName "GPMC"
#endif

[Setup]
AppId={{{#AppIdGuid}}
AppName=GPMC
AppVersion={#AppVersion}
AppVerName=GPMC {#AppVersion}
AppPublisher=RoboCrax
AppPublisherURL=https://googlephotos.robocrax.com/
AppSupportURL=https://github.com/robocrax/gpmc-daemon/issues
AppUpdatesURL=https://github.com/robocrax/gpmc-daemon/releases
DefaultDirName={localappdata}\Programs\GPMC
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=GPMC-Setup
SetupIconFile=build\gpmc.ico
UninstallDisplayIcon={app}\GPMC.exe
UninstallDisplayName={#ShortName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Tasks]
Name: "autostart"; Description: "Start GPMC when I sign in to Windows (recommended, so backups keep running)"
Name: "desktopicon"; Description: "Add a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\GPMC\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{#ShortName}"; Filename: "{app}\GPMC.exe"; Comment: "Back up your phone's photos to Google Photos"
Name: "{userdesktop}\{#ShortName}"; Filename: "{app}\GPMC.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#ShortName}"; ValueData: """{app}\GPMC.exe"" --background"; Tasks: autostart

[Run]
Filename: "{app}\GPMC.exe"; Description: "Open GPMC now"; Flags: nowait postinstall skipifsilent
; GPMC's self-updater runs this installer silently with /relaunch=1: start GPMC again afterwards.
Filename: "{app}\GPMC.exe"; Parameters: "--background"; Flags: nowait; Check: RelaunchAfterUpdate

[UninstallRun]
Filename: "{app}\GPMC.exe"; Parameters: "--quit"; Flags: runhidden waituntilterminated; RunOnceId: "QuitGPMC"

[Code]
function RelaunchAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:relaunch|0}') = '1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  { Upgrading: ask a running copy to exit so its files can be replaced. }
  if FileExists(ExpandConstant('{app}\GPMC.exe')) then
  begin
    Exec(ExpandConstant('{app}\GPMC.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Sleep(1000); { let Windows finish releasing the old process's files }
  end;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  { The tray menu can turn sign-in start on later, so always clear it. }
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#ShortName}');
end;
