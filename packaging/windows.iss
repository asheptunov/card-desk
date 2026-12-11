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
Source: "MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedsWebView2
Source: "..\dist\Card Desk\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Card Desk"; Filename: "{app}\Card Desk.exe"
Name: "{group}\Card Desk WebGL"; Filename: "{app}\Card Desk.exe"; Parameters: "--webgl"
[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft Edge WebView2…"; Check: NeedsWebView2; Flags: waituntilterminated
Filename: "{app}\Card Desk.exe"; Parameters: "{code:RestartArguments}"; Flags: nowait; Check: RestartRequested
[Code]
function NeedsWebView2: Boolean;
var
  Key, Version: String;
begin
  Key := 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := not ((RegQueryStringValue(HKLM32, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')) or
                 (RegQueryStringValue(HKCU, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')));
end;

function RestartRequested: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function RestartArguments(Param: String): String;
begin
  Result := '';
  if ExpandConstant('{param:RENDERER|classic}') = 'webgl' then Result := '--webgl';
end;
