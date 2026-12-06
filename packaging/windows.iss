#ifndef AppVersion
  #error Pass /DAppVersion=X.Y.Z
#endif
[Setup]
AppId=org.carddesk.CardDesk
AppName=Card Desk
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Card Desk
DefaultGroupName=Card Desk
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=CardDesk-Windows-x64
Compression=lzma2
SolidCompression=yes
CloseApplications=no
UninstallDisplayIcon={app}\Card Desk.exe
[Files]
Source: "..\dist\Card Desk\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Card Desk"; Filename: "{app}\Card Desk.exe"
[Run]
Filename: "{app}\Card Desk.exe"; Flags: nowait; Check: RestartRequested
[Code]
function RestartRequested: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
