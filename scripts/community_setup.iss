#ifdef FieldTest
  #define DisplayName "PCAR 社区测试版"
  #define ProgramFolder "PCAR Community Test"
#else
  #define DisplayName "PCAR 社区版"
  #define ProgramFolder "PCAR Community"
#endif

[Setup]
#ifdef Authenticode
SignTool=pcar_authenticode
SignedUninstaller=yes
SignedUninstallerDir={#SignedUninstallerCache}
#endif
#ifdef FieldTest
AppId={{BB15DDF3-7034-40E7-9725-2F1C97E1B988}
#else
AppId={{24615D1B-5CCF-4F72-AE9B-1FFB9D1D9677}
#endif
AppName={#DisplayName}
AppVersion={#FormalVersion}
VersionInfoVersion={#FormalFileVersion}
DefaultDirName={localappdata}\Programs\{#ProgramFolder}
DefaultGroupName={#DisplayName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
SetupArchitecture=x64
MinVersion=10.0.22000
OutputBaseFilename={#CandidateName}
Compression=lzma2/fast
SolidCompression=no
UninstallDisplayIcon={app}\PCAR.exe

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#DisplayName}"; Filename: "{app}\PCAR.exe"

Name: "{group}\使用说明"; Filename: "{app}\社区版.md"

[UninstallDelete]
Type: files; Name: "{app}\persona_runtime\community-edition"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "PCAR-Community-2"; Flags: uninsdeletevalue dontcreatekey; ValueType: none

[Run]
Filename: "{app}\PCAR.exe"; Description: "打开 {#DisplayName}"; Flags: nowait postinstall skipifsilent
